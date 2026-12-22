"""OpenSSH execution engine with ControlMaster reuse, timeouts, and abort."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import shlex
import shutil
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from zenagent.ssh.store import SshHost

__all__ = [
    "SshExecResult",
    "SshTestResult",
    "SshTransferResult",
    "build_scp_argv",
    "build_ssh_argv",
    "close_control_master",
    "control_socket_path",
    "run_ssh_exec",
    "run_ssh_transfer",
    "scp_binary",
    "ssh_binary",
    "test_ssh_host",
]

_CONTROL_DIR_MODE = 0o700
_MAX_SOCKET_PATH_BYTES = 90
_DEFAULT_EXEC_TIMEOUT_S = 60
_DEFAULT_TRANSFER_TIMEOUT_S = 120
_DEFAULT_MAX_OUTPUT_BYTES = 32_768
_MAX_TIMEOUT_S = 600
_TERMINATE_GRACE_S = 2.0
_CONTROL_PERSIST_S = 300


@dataclass(frozen=True)
class SshExecResult:
    host_id: str
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    truncated: bool = False
    timed_out: bool = False
    aborted: bool = False


@dataclass(frozen=True)
class SshTransferResult:
    host_id: str
    direction: Literal["upload", "download"]
    local_path: str
    remote_path: str
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int


@dataclass(frozen=True)
class SshTestResult:
    ok: bool
    latency_ms: int
    message: str
    error_kind: str | None = None


def ssh_binary() -> str | None:
    return shutil.which("ssh")


def scp_binary() -> str | None:
    return shutil.which("scp")


def _ssh_target(host: SshHost) -> str:
    if host.source == "ssh_config" and host.ssh_alias:
        return host.ssh_alias
    target = host.hostname or host.id
    if host.user:
        return f"{host.user}@{target}"
    return target


def _scp_target(host: SshHost) -> str:
    return _ssh_target(host)


def control_socket_path(host: SshHost) -> Path | None:
    """Return a short POSIX ControlPath owned by the current uid, or None on Windows."""
    if os.name != "posix" or not hasattr(os, "getuid"):
        return None
    uid = os.getuid()
    sock_dir = Path("/tmp") / f"za-ssh-{uid}"
    try:
        sock_dir.mkdir(parents=True, exist_ok=True)
        info = os.lstat(sock_dir)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid:
            return None
        os.chmod(sock_dir, _CONTROL_DIR_MODE)
    except OSError:
        return None
    digest = hashlib.sha256(f"{host.id}:{_ssh_target(host)}".encode()).hexdigest()[:16]
    candidate = sock_dir / f"c-{digest}"
    if len(str(candidate).encode("utf-8")) >= _MAX_SOCKET_PATH_BYTES:
        return None
    return candidate


def _common_options(host: SshHost, *, use_control_master: bool) -> list[str]:
    opts = [
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={host.connect_timeout_s}",
        "-o",
        f"StrictHostKeyChecking={host.strict_host_key}",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=3",
        "-o",
        "ClearAllForwardings=yes",
    ]
    if use_control_master:
        sock = control_socket_path(host)
        if sock is not None:
            opts.extend(
                [
                    "-o",
                    "ControlMaster=auto",
                    "-o",
                    f"ControlPersist={_CONTROL_PERSIST_S}",
                    "-o",
                    f"ControlPath={sock}",
                ]
            )
    return opts


def _connection_override_args(host: SshHost, *, scp: bool) -> list[str]:
    args: list[str] = []
    if host.source == "ssh_config":
        if host.hostname:
            args.extend(["-o", f"HostName={host.hostname}"])
        if host.user:
            args.extend(["-o", f"User={host.user}"])
    if host.port is not None:
        args.extend(["-P" if scp else "-p", str(host.port)])
    if host.identity_file:
        args.extend(["-i", os.path.expanduser(host.identity_file)])
    if host.proxy_jump:
        args.extend(["-o", f"ProxyJump={host.proxy_jump}"])
    return args


def _wrap_remote_command(command: str, cwd: str | None) -> str:
    if cwd:
        return f"cd {shlex.quote(cwd)} && {command}"
    return command


def build_ssh_argv(
    host: SshHost,
    remote_command: str,
    *,
    cwd: str | None = None,
    use_control_master: bool = True,
) -> list[str]:
    """Build an argv list for OpenSSH ``ssh`` (never passed through a local shell)."""
    binary = ssh_binary() or "ssh"
    effective_cwd = cwd if cwd is not None else host.default_cwd
    argv = [binary]
    argv.extend(_common_options(host, use_control_master=use_control_master))
    argv.extend(_connection_override_args(host, scp=False))
    argv.append("--")
    argv.append(_ssh_target(host))
    argv.append(_wrap_remote_command(remote_command, effective_cwd))
    return argv


def build_scp_argv(
    host: SshHost,
    *,
    direction: Literal["upload", "download"],
    local_path: str,
    remote_path: str,
    recursive: bool = False,
    use_control_master: bool = True,
) -> list[str]:
    """Build an argv list for OpenSSH ``scp`` in batch mode."""
    binary = scp_binary() or "scp"
    argv = [binary, "-B"]
    if recursive:
        argv.append("-r")
    argv.extend(_common_options(host, use_control_master=use_control_master))
    argv.extend(_connection_override_args(host, scp=True))
    remote_spec = f"{_scp_target(host)}:{remote_path}"
    argv.append("--")
    if direction == "upload":
        argv.extend([local_path, remote_spec])
    else:
        argv.extend([remote_spec, local_path])
    return argv


def _truncate_text(data: bytes, max_bytes: int) -> tuple[str, bool]:
    if max_bytes <= 0 or len(data) <= max_bytes:
        return data.decode("utf-8", errors="replace"), False
    text = data[:max_bytes].decode("utf-8", errors="replace")
    return f"{text}\n[... output truncated ({len(data)} bytes) ...]", True


def _clamp_timeout(timeout_s: int, default: int) -> int:
    if timeout_s <= 0:
        return default
    return min(timeout_s, _MAX_TIMEOUT_S)


async def _terminate_process(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), timeout=_TERMINATE_GRACE_S)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.wait()


async def _run_subprocess(
    argv: list[str],
    *,
    timeout_s: int,
    abort: asyncio.Event | None = None,
) -> tuple[int, bytes, bytes, int, bool, bool]:
    started = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    comm_task = asyncio.create_task(proc.communicate())
    abort_task: asyncio.Task[bool] | None = (
        asyncio.create_task(abort.wait()) if abort is not None else None
    )
    timed_out = False
    aborted = False
    stdout_bytes = b""
    stderr_bytes = b""
    try:
        if abort_task is None:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                comm_task, timeout=float(timeout_s)
            )
        else:
            done, pending = await asyncio.wait(
                {comm_task, abort_task},
                timeout=float(timeout_s),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if comm_task in done:
                stdout_bytes, stderr_bytes = comm_task.result()
            elif abort_task in done:
                aborted = True
                await _terminate_process(proc)
            else:
                timed_out = True
                await _terminate_process(proc)
            for task in pending:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
    except TimeoutError:
        timed_out = True
        await _terminate_process(proc)
        comm_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await comm_task
    finally:
        if abort_task is not None and not abort_task.done():
            abort_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await abort_task

    duration_ms = int((time.monotonic() - started) * 1000)
    exit_code = proc.returncode if proc.returncode is not None else -1
    return exit_code, stdout_bytes, stderr_bytes, duration_ms, timed_out, aborted


async def run_ssh_exec(
    host: SshHost,
    command: str,
    *,
    cwd: str | None = None,
    timeout_s: int = _DEFAULT_EXEC_TIMEOUT_S,
    max_output_bytes: int = _DEFAULT_MAX_OUTPUT_BYTES,
    abort: asyncio.Event | None = None,
) -> SshExecResult:
    """Execute one non-interactive command on ``host`` via system ``ssh``."""
    binary = ssh_binary()
    if binary is None:
        return SshExecResult(
            host_id=host.id,
            exit_code=127,
            stdout="",
            stderr="OpenSSH client 'ssh' not found on PATH.",
            duration_ms=0,
        )
    argv = build_ssh_argv(host, command, cwd=cwd)
    argv[0] = binary
    eff_timeout = _clamp_timeout(timeout_s, _DEFAULT_EXEC_TIMEOUT_S)
    code, out_b, err_b, duration_ms, timed_out, aborted = await _run_subprocess(
        argv, timeout_s=eff_timeout, abort=abort
    )
    stdout, out_trunc = _truncate_text(out_b, max_output_bytes)
    stderr, err_trunc = _truncate_text(err_b, max_output_bytes)
    if timed_out and not stderr:
        stderr = f"ssh command timed out after {eff_timeout}s"
    elif aborted and not stderr:
        stderr = "ssh command aborted"
    return SshExecResult(
        host_id=host.id,
        exit_code=code,
        stdout=stdout,
        stderr=stderr,
        duration_ms=duration_ms,
        truncated=out_trunc or err_trunc,
        timed_out=timed_out,
        aborted=aborted,
    )


async def run_ssh_transfer(
    host: SshHost,
    *,
    direction: Literal["upload", "download"],
    local_path: str,
    remote_path: str,
    recursive: bool = False,
    timeout_s: int = _DEFAULT_TRANSFER_TIMEOUT_S,
    abort: asyncio.Event | None = None,
) -> SshTransferResult:
    """Upload or download a file/directory via system ``scp -B``."""
    binary = scp_binary()
    if binary is None:
        return SshTransferResult(
            host_id=host.id,
            direction=direction,
            local_path=local_path,
            remote_path=remote_path,
            exit_code=127,
            stdout="",
            stderr="OpenSSH client 'scp' not found on PATH.",
            duration_ms=0,
        )
    argv = build_scp_argv(
        host,
        direction=direction,
        local_path=local_path,
        remote_path=remote_path,
        recursive=recursive,
    )
    argv[0] = binary
    eff_timeout = _clamp_timeout(timeout_s, _DEFAULT_TRANSFER_TIMEOUT_S)
    code, out_b, err_b, duration_ms, timed_out, aborted = await _run_subprocess(
        argv, timeout_s=eff_timeout, abort=abort
    )
    stdout, _ = _truncate_text(out_b, _DEFAULT_MAX_OUTPUT_BYTES)
    stderr, _ = _truncate_text(err_b, _DEFAULT_MAX_OUTPUT_BYTES)
    if timed_out and not stderr:
        stderr = f"scp transfer timed out after {eff_timeout}s"
    elif aborted and not stderr:
        stderr = "scp transfer aborted"
    return SshTransferResult(
        host_id=host.id,
        direction=direction,
        local_path=local_path,
        remote_path=remote_path,
        exit_code=code,
        stdout=stdout,
        stderr=stderr,
        duration_ms=duration_ms,
    )


def _classify_ssh_error(stderr: str) -> str:
    lowered = stderr.lower()
    if "permission denied" in lowered or "publickey" in lowered:
        return "auth_failed"
    if "host key verification failed" in lowered or "remote host identification" in lowered:
        return "host_key_failed"
    if "timed out" in lowered or "operation timed out" in lowered:
        return "timeout"
    if (
        "could not resolve" in lowered
        or "connection refused" in lowered
        or "no route to host" in lowered
        or "network is unreachable" in lowered
    ):
        return "unreachable"
    return "unknown"


async def test_ssh_host(host: SshHost) -> SshTestResult:
    """Probe connectivity to ``host`` and classify common OpenSSH errors."""
    if ssh_binary() is None:
        return SshTestResult(
            ok=False,
            latency_ms=0,
            message="OpenSSH client 'ssh' not found on PATH.",
            error_kind="missing_binary",
        )
    res = await run_ssh_exec(
        host,
        "true",
        cwd="",
        timeout_s=max(host.connect_timeout_s + 5, 10),
        max_output_bytes=4096,
    )
    if res.exit_code == 0 and not res.timed_out and not res.aborted:
        return SshTestResult(ok=True, latency_ms=res.duration_ms, message="ok")
    if res.timed_out:
        return SshTestResult(
            ok=False,
            latency_ms=res.duration_ms,
            message=res.stderr.strip() or "Connection timed out.",
            error_kind="timeout",
        )
    detail = (res.stderr or res.stdout).strip() or f"ssh exited with code {res.exit_code}"
    return SshTestResult(
        ok=False,
        latency_ms=res.duration_ms,
        message=detail,
        error_kind=_classify_ssh_error(detail),
    )


async def close_control_master(host: SshHost) -> None:
    """Best-effort shutdown of a multiplexed OpenSSH ControlMaster socket."""
    binary = ssh_binary()
    sock = control_socket_path(host)
    if binary is None or sock is None or not sock.exists():
        return
    argv = [binary, "-o", f"ControlPath={sock}", "-O", "exit", "--", _ssh_target(host)]
    with contextlib.suppress(OSError):
        await _run_subprocess(argv, timeout_s=5)
