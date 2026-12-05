"""OS-level execution sandbox wrappers for shell commands (Phase 1A).

Zero third-party dependencies and zero imports from ``zenagent.app`` or
``zenagent.cli`` (this is a pure leaf module under ``zenagent.tools``).

Two native backends are provided:

* :class:`SeatbeltBackend` (macOS): wraps commands with ``/usr/bin/sandbox-exec``
  and a generated SBPL profile using last-match-wins ordering (allow workspace
  writes, then deny protected credential reads/writes, then carve out read-only
  authored ``~/.zenagent`` subdirs).
* :class:`BubblewrapBackend` (Linux): wraps commands with ``bwrap`` using a
  read-only root bind, explicit workspace binds, and ``--tmpfs`` / ``/dev/null``
  overlays over existing protected credential paths.

Explicit sandbox modes (``workspace-write`` and ``read-only``) fail closed with
:class:`SandboxError` when no OS backend is available on the host.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

__all__ = [
    "BubblewrapBackend",
    "SandboxBackend",
    "SandboxError",
    "SandboxMode",
    "SandboxPolicy",
    "SeatbeltBackend",
    "available_backend",
    "default_policy",
    "is_sandbox_denial",
    "resolve_active_policy",
    "resolve_sandbox_backend",
    "sandbox_temp_dir",
]

SandboxMode = Literal["off", "read-only", "workspace-write"]

#: Protected directories under ``$HOME`` (mirrors ``zenagent.app.safety``).
_PROTECTED_HOME_DIRS: tuple[str, ...] = (
    ".zenagent",
    ".ssh",
    ".aws",
    ".azure",
    ".kube",
    ".config/gcloud",
)

#: Authored subdirs inside ``~/.zenagent`` that remain read-only readable.
_READABLE_ZENAGENT_SUBDIRS: tuple[str, ...] = (
    "skills",
    "commands",
    "agents",
    "themes",
)

#: Protected individual credential files under ``$HOME``.
_PROTECTED_HOME_FILES: tuple[str, ...] = (
    ".docker/config.json",
    ".git-credentials",
    ".netrc",
    ".npmrc",
    ".pypirc",
)

_DENIAL_MARKERS: tuple[str, ...] = (
    "operation not permitted",
    "permission denied",
    "read-only file system",
)

_BWRAP_PROBED: dict[str, bool] = {}


class SandboxError(RuntimeError):
    """Sandbox configuration is invalid or the requested OS backend is unavailable."""


@dataclass(frozen=True)
class SandboxPolicy:
    """Filesystem and network containment policy for one spawned command."""

    mode: SandboxMode
    workspace: Path
    writable_roots: tuple[Path, ...] = ()
    denied_read_dirs: tuple[Path, ...] = ()
    denied_read_files: tuple[Path, ...] = ()
    readable_subdirs: tuple[Path, ...] = ()
    temp_dir: Path | None = None
    allow_network: bool = True


class SandboxBackend(Protocol):
    """Turns an ``(executable, argv)`` pair into a sandboxed command."""

    name: str

    def is_available(self) -> bool: ...

    def wrap(
        self,
        executable: str,
        argv: list[str],
        *,
        policy: SandboxPolicy,
    ) -> tuple[str, list[str]]: ...


def sandbox_temp_dir() -> Path:
    """Return a user-private temp directory dedicated to sandboxed child processes."""
    uid = getattr(os, "getuid", lambda: 0)()
    path = Path(tempfile.gettempdir()) / f"zenagent-sandbox-{uid}"
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path.resolve()


def _linked_git_writable_roots(workspace: Path) -> tuple[Path, ...]:
    """Resolve linked worktree git metadata dirs so ``git add/commit`` works."""
    dot_git = workspace / ".git"
    if not dot_git.is_file():
        return ()
    try:
        first_line = dot_git.read_text(encoding="utf-8", errors="replace").splitlines()[0]
    except (OSError, IndexError):
        return ()
    prefix = "gitdir:"
    if not first_line.lower().startswith(prefix):
        return ()
    raw = first_line[len(prefix) :].strip()
    if not raw:
        return ()
    gitdir = Path(raw)
    if not gitdir.is_absolute():
        gitdir = workspace / gitdir
    gitdir = gitdir.resolve()
    roots: list[Path] = [gitdir]
    commondir_file = gitdir / "commondir"
    if commondir_file.is_file():
        try:
            common_raw = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            common_raw = ""
        if common_raw:
            common = Path(common_raw)
            if not common.is_absolute():
                common = gitdir / common
            common_resolved = common.resolve()
            if common_resolved not in roots:
                roots.append(common_resolved)
    return tuple(roots)


def _dedupe_paths(paths: Iterable[Path]) -> tuple[Path, ...]:
    seen: set[Path] = set()
    ordered: list[Path] = []
    for path in paths:
        resolved = path.expanduser().resolve()
        if resolved not in seen:
            seen.add(resolved)
            ordered.append(resolved)
    return tuple(ordered)


def default_policy(
    workspace: Path,
    *,
    mode: SandboxMode = "workspace-write",
    allow_network: bool = True,
    extra_writable: Iterable[Path] = (),
) -> SandboxPolicy:
    """Build a :class:`SandboxPolicy` anchored at ``workspace``."""
    ws = workspace.expanduser().resolve()
    home = Path.home().expanduser().resolve()
    tmp = sandbox_temp_dir()
    writable: list[Path] = []
    if mode == "workspace-write":
        writable.append(ws)
        writable.extend(_linked_git_writable_roots(ws))
        writable.extend(extra_writable)
    writable.append(tmp)

    denied_dirs = _dedupe_paths(home / rel for rel in _PROTECTED_HOME_DIRS)
    denied_files = _dedupe_paths(home / rel for rel in _PROTECTED_HOME_FILES)
    zen_home = home / ".zenagent"
    readable = _dedupe_paths(zen_home / sub for sub in _READABLE_ZENAGENT_SUBDIRS)

    return SandboxPolicy(
        mode=mode,
        workspace=ws,
        writable_roots=_dedupe_paths(writable),
        denied_read_dirs=denied_dirs,
        denied_read_files=denied_files,
        readable_subdirs=readable,
        temp_dir=tmp,
        allow_network=allow_network,
    )


def _sbpl_quote(path: Path) -> str:
    text = str(path.expanduser().resolve())
    if any(ch in text for ch in ("\x00", "\n", "\r")):
        raise SandboxError(f"path contains unsupported control character: {text!r}")
    return text.replace("\\", "\\\\").replace('"', '\\"')


class SeatbeltBackend:
    """macOS ``/usr/bin/sandbox-exec`` wrapper."""

    name = "seatbelt"

    def __init__(self, executable: str = "/usr/bin/sandbox-exec") -> None:
        self._executable = executable

    def is_available(self) -> bool:
        return sys.platform == "darwin" and os.path.isfile(self._executable) and os.access(
            self._executable, os.X_OK
        )

    def build_profile(self, policy: SandboxPolicy) -> str:
        lines: list[str] = [
            "(version 1)",
            "(allow default)",
            "(deny file-write*)",
            (
                '(allow file-write* (literal "/dev/null") (literal "/dev/zero")'
                ' (literal "/dev/tty") (literal "/dev/dtracehelper"))'
            ),
        ]
        for root in policy.writable_roots:
            lines.append(f'(allow file-write* (subpath "{_sbpl_quote(root)}"))')

        # Denies MUST appear after allows because Seatbelt is last-match wins.
        for d in policy.denied_read_dirs:
            quoted = _sbpl_quote(d)
            lines.append(f'(deny file-write* (subpath "{quoted}"))')
            lines.append(f'(deny file-read-data (subpath "{quoted}"))')
        for f in policy.denied_read_files:
            quoted = _sbpl_quote(f)
            lines.append(f'(deny file-write* (literal "{quoted}"))')
            lines.append(f'(deny file-read-data (literal "{quoted}"))')

        # Re-open read-only access for authored ~/.zenagent subdirs (writes stay denied).
        for sub in policy.readable_subdirs:
            lines.append(f'(allow file-read-data (subpath "{_sbpl_quote(sub)}"))')

        if not policy.allow_network:
            lines.append("(deny network-outbound (remote ip))")

        return "\n".join(lines) + "\n"

    def wrap(
        self,
        executable: str,
        argv: list[str],
        *,
        policy: SandboxPolicy,
    ) -> tuple[str, list[str]]:
        profile = self.build_profile(policy)
        return self._executable, ["-p", profile, "--", executable, *argv]


class BubblewrapBackend:
    """Linux ``bwrap`` (bubblewrap) wrapper."""

    name = "bwrap"

    def __init__(self, executable: str | None = None) -> None:
        self._executable = executable

    def _bin(self) -> str | None:
        if self._executable is not None:
            return self._executable
        return shutil.which("bwrap")

    def is_available(self) -> bool:
        if not sys.platform.startswith("linux"):
            return False
        exe = self._bin()
        if not exe:
            return False
        cached = _BWRAP_PROBED.get(exe)
        if cached is not None:
            return cached
        try:
            proc = subprocess.run(
                [exe, "--ro-bind", "/", "/", "--", "/bin/true"],
                capture_output=True,
                timeout=5.0,
                check=False,
            )
            ok = proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        _BWRAP_PROBED[exe] = ok
        return ok

    def wrap(
        self,
        executable: str,
        argv: list[str],
        *,
        policy: SandboxPolicy,
    ) -> tuple[str, list[str]]:
        exe = self._bin()
        if not exe:
            raise SandboxError("bwrap executable not found")
        args: list[str] = [
            "--die-with-parent",
            "--ro-bind",
            "/",
            "/",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
        ]
        for root in policy.writable_roots:
            if root.exists():
                resolved = str(root.resolve())
                args.extend(["--bind", resolved, resolved])

        # Mask existing credential directories/files after workspace binds.
        for d in policy.denied_read_dirs:
            if d.is_dir():
                resolved = str(d.resolve())
                args.extend(["--tmpfs", resolved])
        for f in policy.denied_read_files:
            if f.is_file():
                resolved = str(f.resolve())
                args.extend(["--ro-bind", "/dev/null", resolved])
        for sub in policy.readable_subdirs:
            if sub.is_dir():
                resolved = str(sub.resolve())
                args.extend(["--ro-bind", resolved, resolved])

        if not policy.allow_network:
            args.append("--unshare-net")

        args.extend(["--", executable, *argv])
        return exe, args


def available_backend() -> SandboxBackend | None:
    """Return the first functional OS sandbox backend for this host, or None."""
    for candidate in (SeatbeltBackend(), BubblewrapBackend()):
        if candidate.is_available():
            return candidate
    return None


def resolve_sandbox_backend(policy: SandboxPolicy) -> SandboxBackend:
    """Resolve an OS backend for an active policy, failing closed if absent."""
    backend = available_backend()
    if backend is None:
        raise SandboxError(
            f"sandbox mode {policy.mode!r} requested, but no OS sandbox backend "
            f"is available on platform {sys.platform!r} "
            "(install bubblewrap on Linux or set ZENAGENT_SANDBOX=off)"
        )
    return backend


def resolve_active_policy(
    workspace: Path,
    *,
    mode: SandboxMode | None = None,
    allow_network: bool = True,
) -> SandboxPolicy:
    """Resolve the effective :class:`SandboxPolicy` from explicit arg or env."""
    if mode is not None:
        return default_policy(workspace, mode=mode, allow_network=allow_network)
    raw = os.environ.get("ZENAGENT_SANDBOX", "").strip().lower()
    if raw in ("", "off", "0", "false", "none"):
        return default_policy(workspace, mode="off", allow_network=allow_network)
    if raw == "auto":
        effective: SandboxMode = (
            "workspace-write" if available_backend() is not None else "off"
        )
        return default_policy(workspace, mode=effective, allow_network=allow_network)
    if raw in ("workspace-write", "read-only"):
        return default_policy(
            workspace,
            mode=raw,  # type: ignore[arg-type]
            allow_network=allow_network,
        )
    raise SandboxError(
        f"unknown ZENAGENT_SANDBOX value {raw!r}: "
        "expected off, auto, workspace-write, or read-only"
    )


def is_sandbox_denial(exit_code: int | None, output: str) -> bool:
    """Heuristic check for OS sandbox denials on non-zero command exits."""
    if exit_code is None or exit_code == 0:
        return False
    lowered = output.lower()
    return any(marker in lowered for marker in _DENIAL_MARKERS)
