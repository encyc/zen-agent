"""Headless Chrome process lifecycle, port safety, and DevToolsActivePort verification."""

from __future__ import annotations

import asyncio
import contextlib
import re
import signal
import socket
import sys
import time
from collections import deque
from pathlib import Path

__all__ = [
    "BrowserLaunchError",
    "ChromeProcess",
    "PortInUseError",
    "is_port_free",
    "parse_devtools_stderr_line",
    "pick_free_port",
    "read_devtools_ws_url",
]

DEFAULT_VIEWPORT = (1280, 800)

_STDERR_DEVTOOLS_RE = re.compile(
    r"DevTools listening on ws://(?:127\.0\.0\.1|localhost|\[::1\]):(\d+)(/\S+)"
)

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


def parse_devtools_stderr_line(line: str, expected_port: int) -> str | None:
    """Parse ``DevTools listening on ws://...`` from Chrome stderr and verify port."""
    match = _STDERR_DEVTOOLS_RE.search(line)
    if match is None:
        return None
    actual_port = int(match.group(1))
    ws_path = match.group(2)
    if actual_port != expected_port:
        raise BrowserLaunchError(
            f"DevTools port mismatch: expected {expected_port}, got {actual_port}"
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
        stderr_task: asyncio.Task[None] | None = None,
    ) -> None:
        self._process = process
        self.port = port
        self.ws_url = ws_url
        self.user_data_dir = user_data_dir
        self._stderr_task = stderr_task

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

        stderr_tail: deque[str] = deque(maxlen=8)
        loop = asyncio.get_running_loop()
        ws_future: asyncio.Future[str] = loop.create_future()
        stderr_task = asyncio.create_task(
            _drain_stderr(proc.stderr, port, ws_future, stderr_tail)
        )

        deadline = time.monotonic() + startup_timeout_s
        try:
            while time.monotonic() < deadline:
                if ws_future.done():
                    ws_url = ws_future.result()
                    return cls(
                        proc,
                        port=port,
                        ws_url=ws_url,
                        user_data_dir=user_data_dir,
                        stderr_task=stderr_task,
                    )
                ws_url_file = read_devtools_ws_url(user_data_dir, port)
                if ws_url_file is not None:
                    return cls(
                        proc,
                        port=port,
                        ws_url=ws_url_file,
                        user_data_dir=user_data_dir,
                        stderr_task=stderr_task,
                    )
                if proc.returncode is not None:
                    with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                        await asyncio.wait_for(asyncio.shield(stderr_task), timeout=0.3)
                    tail = stderr_tail[-1] if stderr_tail else ""
                    raise BrowserLaunchError(
                        f"browser exited early (code {proc.returncode})"
                        + (f": {tail}" if tail else "")
                    )
                await asyncio.sleep(0.05)
            tail = stderr_tail[-1] if stderr_tail else ""
            raise BrowserLaunchError(
                "timed out waiting for Chrome DevTools endpoint"
                + (f": {tail}" if tail else "")
            )
        except BaseException:
            stderr_task.cancel()
            await _terminate_process(proc, grace_s=0.5)
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await stderr_task
            raise

    async def stop(self, *, grace_s: float = 0.5) -> None:
        await _terminate_process(self._process, grace_s=grace_s)
        if self._stderr_task is not None and not self._stderr_task.done():
            self._stderr_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._stderr_task


async def _drain_stderr(
    stream: asyncio.StreamReader | None,
    expected_port: int,
    ws_future: asyncio.Future[str],
    tail: deque[str],
) -> None:
    """Continuously drain Chrome stderr (prevents pipe backpressure) and sniff DevTools URL."""
    if stream is None:
        return
    while True:
        try:
            raw = await stream.readline()
        except (OSError, ValueError):
            return
        if not raw:
            return
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            continue
        tail.append(line)
        if not ws_future.done():
            try:
                found = parse_devtools_stderr_line(line, expected_port)
            except BrowserLaunchError as exc:
                ws_future.set_exception(exc)
                continue
            if found is not None:
                ws_future.set_result(found)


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
