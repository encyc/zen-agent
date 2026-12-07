"""Headless Chrome process lifecycle, port safety, and DevToolsActivePort verification."""

from __future__ import annotations

import asyncio
import contextlib
import signal
import socket
import sys
import time
from pathlib import Path

__all__ = [
    "BrowserLaunchError",
    "ChromeProcess",
    "PortInUseError",
    "is_port_free",
    "pick_free_port",
    "read_devtools_ws_url",
]

DEFAULT_VIEWPORT = (1280, 800)

_DEFAULT_USER_AGENT_BY_PLATFORM = {
    "darwin": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/136.0.0.0 Safari/537.36"
    ),
    "win32": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/136.0.0.0 Safari/537.36"
    ),
}
_DEFAULT_LINUX_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/136.0.0.0 Safari/537.36"
)


class BrowserLaunchError(RuntimeError):
    """Chrome failed to start or verify its DevTools port."""


class PortInUseError(BrowserLaunchError):
    """The reserved debugging port is occupied by another listener."""


def pick_free_port() -> int:
    """Reserve an ephemeral loopback TCP port and release it for Chrome."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def is_port_free(port: int) -> bool:
    """True when nothing listens on ``127.0.0.1:<port>`` and we can bind it."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.2)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            return False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as bind_sock:
            bind_sock.bind(("127.0.0.1", port))
            return True
    except OSError:
        return False


def _default_user_agent(platform_name: str | None = None) -> str:
    plat = platform_name or sys.platform
    return _DEFAULT_USER_AGENT_BY_PLATFORM.get(plat, _DEFAULT_LINUX_UA)


def build_chrome_args(
    executable: Path,
    *,
    port: int,
    user_data_dir: Path,
    viewport: tuple[int, int] = DEFAULT_VIEWPORT,
    platform_name: str | None = None,
) -> list[str]:
    """Build headless Chrome CLI args matching Playwright's visible browser surface."""
    plat = platform_name or sys.platform
    width, height = viewport
    args = [
        str(executable),
        "--headless",
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={user_data_dir}",
        f"--window-size={width},{height}",
        "--no-first-run",
        "--no-default-browser-check",
        f"--user-agent={_default_user_agent(plat)}",
        "--disable-blink-features=AutomationControlled",
    ]
    if plat == "darwin":
        args.append("--use-mock-keychain")
    return args


def read_devtools_ws_url(user_data_dir: Path, expected_port: int) -> str | None:
    """Parse ``DevToolsActivePort`` and verify it matches ``expected_port``."""
    port_file = user_data_dir / "DevToolsActivePort"
    try:
        lines = port_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    if len(lines) < 2:
        return None
    raw_port = lines[0].strip()
    ws_path = lines[1].strip()
    if not raw_port.isdigit() or not ws_path.startswith("/"):
        return None
    actual_port = int(raw_port)
    if actual_port != expected_port:
        raise BrowserLaunchError(
            f"DevToolsActivePort mismatch: expected {expected_port}, got {actual_port}"
        )
    return f"ws://127.0.0.1:{actual_port}{ws_path}"


class ChromeProcess:
    """One managed headless Chrome subprocess."""

    def __init__(
        self,
        process: asyncio.subprocess.Process,
        *,
        port: int,
        ws_url: str,
        user_data_dir: Path,
    ) -> None:
        self._process = process
        self.port = port
        self.ws_url = ws_url
        self.user_data_dir = user_data_dir

    @property
    def alive(self) -> bool:
        return self._process.returncode is None

    @property
    def pid(self) -> int | None:
        return self._process.pid

    @classmethod
    async def spawn(
        cls,
        executable: Path,
        *,
        port: int,
        user_data_dir: Path,
        viewport: tuple[int, int] = DEFAULT_VIEWPORT,
        startup_timeout_s: float = 10.0,
    ) -> ChromeProcess:
        if not is_port_free(port):
            raise PortInUseError(f"debug port {port} is already in use")
        port_file = user_data_dir / "DevToolsActivePort"
        with contextlib.suppress(OSError):
            port_file.unlink()

        cmd = build_chrome_args(
            executable,
            port=port,
            user_data_dir=user_data_dir,
            viewport=viewport,
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            raise BrowserLaunchError(f"failed to spawn browser: {exc}") from exc

        deadline = time.monotonic() + startup_timeout_s
        try:
            while time.monotonic() < deadline:
                if proc.returncode is not None:
                    err_tail = await _read_stderr_tail(proc)
                    raise BrowserLaunchError(
                        f"browser exited early (code {proc.returncode})"
                        + (f": {err_tail}" if err_tail else "")
                    )
                ws_url = read_devtools_ws_url(user_data_dir, port)
                if ws_url is not None:
                    return cls(
                        proc,
                        port=port,
                        ws_url=ws_url,
                        user_data_dir=user_data_dir,
                    )
                await asyncio.sleep(0.05)
            raise BrowserLaunchError("timed out waiting for DevToolsActivePort")
        except BaseException:
            await _terminate_process(proc, grace_s=0.5)
            raise

    async def stop(self, *, grace_s: float = 0.5) -> None:
        await _terminate_process(self._process, grace_s=grace_s)


async def _read_stderr_tail(proc: asyncio.subprocess.Process) -> str:
    if proc.stderr is None:
        return ""
    try:
        raw = await asyncio.wait_for(proc.stderr.read(2048), timeout=0.2)
    except (TimeoutError, OSError):
        return ""
    lines = [
        line.strip()
        for line in raw.decode("utf-8", "replace").splitlines()
        if line.strip()
    ]
    return lines[-1] if lines else ""


async def _terminate_process(
    proc: asyncio.subprocess.Process, *, grace_s: float
) -> None:
    if proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError, OSError):
        if sys.platform == "win32":
            proc.terminate()
        else:
            proc.send_signal(signal.SIGTERM)
    try:
        await asyncio.wait_for(proc.wait(), timeout=grace_s)
        return
    except TimeoutError:
        pass
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.kill()
    with contextlib.suppress(TimeoutError, OSError):
        await asyncio.wait_for(proc.wait(), timeout=0.5)
