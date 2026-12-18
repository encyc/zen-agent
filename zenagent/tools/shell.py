"""Shell abstraction and shared process helpers for the bash tools.

``resolve_shell`` is the single place that turns one command line into an
``(executable, argv)`` pair, so the foreground bash tool and the background job
runner spawn exactly the same way (both use ``create_subprocess_exec``).

The module also owns the small pieces those two runners must share:

* the non-interactive environment defaults (``command_env``);
* ``cwd`` resolution for the optional argument (``resolve_cwd``);
* the bounded head+tail output buffer used by both runners;
* process-group spawning and killing, so a timeout takes the whole tree down.

Platform notes: POSIX starts every command in a new session (``setsid``) and
kills it with ``killpg``. Windows has no ``killpg``; the runner asks
``taskkill /T`` to take the tree down and falls back to ``Process.kill``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import signal
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from zenagent.tools.sandbox import (
    SandboxPolicy,
    resolve_active_policy,
    resolve_sandbox_backend,
)

__all__ = [
    "DRAIN_TIMEOUT_S",
    "MAX_OUTPUT_BYTES",
    "NON_INTERACTIVE_ENV",
    "READ_CHUNK",
    "OutputBuffer",
    "ShellError",
    "command_env",
    "decode_output",
    "is_sensitive_env_key",
    "kill_process_group",
    "resolve_cwd",
    "resolve_shell",
    "spawn_group_kwargs",
    "spawn_shell_process",
]

#: Total output kept before head/tail truncation kicks in.
MAX_OUTPUT_BYTES = 30_000
#: Split of the kept bytes between the head and the tail.
_HEAD_BYTES = MAX_OUTPUT_BYTES // 2
_TAIL_BYTES = MAX_OUTPUT_BYTES - _HEAD_BYTES
#: Read size from a pipe.
READ_CHUNK = 8192
#: Grace period for a read loop to drain after a kill.
DRAIN_TIMEOUT_S = 5.0

#: Flags that make a PowerShell invocation one-shot and non-interactive.
POWERSHELL_FLAGS = ["-NoLogo", "-NonInteractive", "-Command"]
#: cmd.exe's "run this one command line" flag.
CMD_FLAGS = ["/c"]
#: POSIX shell's "run this command string" flag.
POSIX_FLAGS = ["-c"]
#: The POSIX shell used when nothing is configured.
POSIX_EXECUTABLE = "/bin/sh"

#: Environment defaults that keep commands from waiting on a human/TTY.
#: The caller's real environment always wins (``setdefault``): these are only
#: filled in when the process does not already define them.
NON_INTERACTIVE_ENV: dict[str, str] = {
    "PAGER": "cat",
    "GIT_PAGER": "cat",
    "MANPAGER": "cat",
    "SYSTEMD_PAGER": "cat",
    "TERM": "dumb",
    "CI": "true",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_ASKPASS": "echo",
    "GCM_INTERACTIVE": "never",
    "PIP_NO_INPUT": "1",
    "DEBIAN_FRONTEND": "noninteractive",
    "npm_config_yes": "true",
}


class ShellError(ValueError):
    """The configured shell is unknown and cannot be resolved."""


def decode_output(data: bytes) -> str:
    """Decode process output leniently: agents must not crash on odd bytes."""
    return data.decode("utf-8", errors="replace")


class OutputBuffer:
    """Bounded head+tail buffer for process output.

    ``max_output_bytes`` comes from ``[limits.tools].shell_max_output_bytes``;
    the kept share splits the same way the default constants do (half head,
    half tail) so a smaller budget keeps both ends instead of only the head.
    """

    def __init__(self, max_output_bytes: int = MAX_OUTPUT_BYTES) -> None:
        self.max_output_bytes = max_output_bytes
        self._head_bytes = max(1, max_output_bytes // 2)
        self._tail_bytes = max(1, max_output_bytes - self._head_bytes)
        self.head = bytearray()
        self.tail = bytearray()
        self.total = 0

    def add(self, chunk: bytes) -> None:
        self.total += len(chunk)
        if len(self.head) < self._head_bytes:
            take = min(len(chunk), self._head_bytes - len(self.head))
            self.head.extend(chunk[:take])
            chunk = chunk[take:]
        if chunk:
            self.tail.extend(chunk)
            if len(self.tail) > self._tail_bytes:
                del self.tail[: len(self.tail) - self._tail_bytes]

    @property
    def truncated(self) -> bool:
        return self.total > self.max_output_bytes

    def text(self) -> str:
        if not self.truncated:
            return decode_output(bytes(self.head) + bytes(self.tail))
        dropped = self.total - len(self.head) - len(self.tail)
        return (
            decode_output(bytes(self.head))
            + f"\n... [truncated {dropped} bytes of output] ...\n"
            + decode_output(bytes(self.tail))
        )


#: Exact environment variable names stripped from child shell processes unless
#: explicitly opted back in via ``ZENAGENT_PASSTHROUGH_ENV`` or ``passthrough``.
_SENSITIVE_ENV_NAMES = frozenset({
    "API_KEY",
    "SECRET_KEY",
    "PRIVATE_KEY",
    "AUTH_TOKEN",
    "ACCESS_TOKEN",
    "SESSION_TOKEN",
    "APP_SECRET",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "OPENAI_API_KEY",
    "DEEPSEEK_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENROUTER_API_KEY",
    "KIMI_API_KEY",
    "MOONSHOT_API_KEY",
    "ZAI_API_KEY",
    "ZAI_CODING_CN_API_KEY",
    "OPENCODE_API_KEY",
    "TAVILY_API_KEY",
    "BRAVE_API_KEY",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AZURE_CLIENT_SECRET",
    "GCP_SERVICE_ACCOUNT_KEY",
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GITLAB_TOKEN",
    "NPM_TOKEN",
    "PYPI_TOKEN",
    "HF_TOKEN",
    "HUGGING_FACE_HUB_TOKEN",
})

#: Case-insensitive suffixes that mark credential/token variables.
_SENSITIVE_ENV_SUFFIXES = (
    "_API_KEY",
    "_API_KEYS",
    "_API_TOKEN",
    "_SECRET_KEY",
    "_ACCESS_KEY",
    "_PRIVATE_KEY",
    "_AUTH_TOKEN",
    "_ACCESS_TOKEN",
    "_SESSION_TOKEN",
    "_CLIENT_SECRET",
    "_APP_SECRET",
    "_TOKEN",
    "_PASSPHRASE",
)


def is_sensitive_env_key(name: str) -> bool:
    """Return True when ``name`` looks like a credential or API token key."""
    upper = name.upper()
    return upper in _SENSITIVE_ENV_NAMES or upper.endswith(_SENSITIVE_ENV_SUFFIXES)


def _passthrough_keys(extra: Iterable[str]) -> set[str]:
    allowed = {k.strip().upper() for k in extra if k and k.strip()}
    raw = os.environ.get("ZENAGENT_PASSTHROUGH_ENV", "")
    for item in raw.split(","):
        cleaned = item.strip()
        if cleaned:
            allowed.add(cleaned.upper())
    return allowed


def command_env(*, passthrough: Iterable[str] = ()) -> dict[str, str]:
    """Process environment with secrets scrubbed and non-interactive defaults."""
    allowed = _passthrough_keys(passthrough)
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() in allowed or not is_sensitive_env_key(key)
    }
    for key, value in NON_INTERACTIVE_ENV.items():
        env.setdefault(key, value)
    return env


def resolve_cwd(raw: object, base: Path | None = None) -> Path | str:
    """Resolve the optional ``cwd`` argument; returns an error string if bad."""
    root = Path(os.getcwd()) if base is None else base
    if raw is None or raw == "":
        return root
    try:
        path = Path(str(raw)).expanduser()
    except (TypeError, ValueError):
        return f"invalid cwd: {raw!r}"
    if not path.is_absolute():
        path = root / path
    if not path.is_dir():
        return f"cwd does not exist or is not a directory: {path}"
    return path


def _named_shell(name: str, command: str) -> tuple[str, list[str]] | None:
    """Resolve one of the recognised ``ZENAGENT_SHELL`` names, or None."""
    if name == "posix":
        return POSIX_EXECUTABLE, [*POSIX_FLAGS, command]
    if name == "pwsh":
        return (shutil.which("pwsh") or "pwsh"), [*POWERSHELL_FLAGS, command]
    if name == "powershell":
        return (
            shutil.which("powershell") or "powershell",
            [*POWERSHELL_FLAGS, command],
        )
    if name == "cmd":
        return "cmd.exe", [*CMD_FLAGS, command]
    return None


def resolve_shell(command: str) -> tuple[str, list[str]]:
    """Return ``(executable, argv)`` for one command line.

    ``ZENAGENT_SHELL`` selects the shell: ``posix`` (the default), ``pwsh``,
    ``powershell``, ``cmd``, or an absolute executable path (run like a POSIX
    shell, i.e. ``path -c command``). Without it, POSIX uses ``/bin/sh`` and
    Windows prefers pwsh, then Windows PowerShell, then ``cmd.exe``.

    Raises :class:`ShellError` for an unrecognised ``ZENAGENT_SHELL`` value.
    """
    configured = os.environ.get("ZENAGENT_SHELL", "").strip()
    if configured:
        named = _named_shell(configured.lower(), command)
        if named is not None:
            return named
        if os.path.isabs(configured):
            return configured, [*POSIX_FLAGS, command]
        raise ShellError(
            f"unknown ZENAGENT_SHELL value {configured!r}: expected posix, "
            "powershell, pwsh, cmd, or an absolute executable path"
        )
    if os.name == "nt":
        for candidate in ("pwsh", "powershell"):
            found = shutil.which(candidate)
            if found:
                return found, [*POWERSHELL_FLAGS, command]
        return "cmd.exe", [*CMD_FLAGS, command]
    return POSIX_EXECUTABLE, [*POSIX_FLAGS, command]


def spawn_group_kwargs() -> dict:
    """Platform kwargs that give the child a process group we can kill."""
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        return {"creationflags": flags} if flags else {}
    return {"start_new_session": True}


async def spawn_shell_process(
    command: str,
    *,
    cwd: Path,
    env: dict[str, str],
    sandbox: SandboxPolicy | None = None,
    stdout: Any = asyncio.subprocess.PIPE,
    stderr: Any = asyncio.subprocess.STDOUT,
) -> asyncio.subprocess.Process:
    """Spawn one shell command line in its own process group.

    When an active :class:`SandboxPolicy` is supplied (or resolved from
    ``ZENAGENT_SANDBOX``), wraps ``(executable, argv)`` through the host OS
    sandbox backend and directs ``TMPDIR``/``TEMP``/``TMP`` to the dedicated
    sandbox temp directory.

    Raises :class:`ShellError` for an unknown shell, :class:`SandboxError` when
    the requested sandbox is invalid or unavailable, and ``OSError`` when the
    executable cannot be started; callers turn these into tool errors.
    """
    executable, argv = resolve_shell(command)
    policy = resolve_active_policy(cwd) if sandbox is None else sandbox
    spawn_env = env
    if policy.mode != "off":
        backend = resolve_sandbox_backend(policy)
        executable, argv = backend.wrap(executable, argv, policy=policy)
        spawn_env = {**env, "LC_MESSAGES": "C"}
        if policy.temp_dir is not None:
            tmp_str = str(policy.temp_dir)
            spawn_env["TMPDIR"] = tmp_str
            spawn_env["TEMP"] = tmp_str
            spawn_env["TMP"] = tmp_str
    return await asyncio.create_subprocess_exec(
        executable,
        *argv,
        stdout=stdout,
        stderr=stderr,
        stdin=asyncio.subprocess.DEVNULL,
        cwd=str(cwd),
        env=spawn_env,
        **spawn_group_kwargs(),
    )


async def kill_process_group(proc: asyncio.subprocess.Process) -> None:
    """Kill the command *and its children*, then reap it (bounded wait)."""
    if proc.returncode is not None:
        return
    if os.name == "nt":
        # No killpg on Windows; taskkill /T is the portable tree kill.
        with contextlib.suppress(OSError):
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/F",
                "/T",
                "/PID",
                str(proc.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
    # The direct-child fallback also covers a taskkill that did not exist.
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    with contextlib.suppress(asyncio.TimeoutError, ProcessLookupError):
        await asyncio.wait_for(proc.wait(), timeout=DRAIN_TIMEOUT_S)
