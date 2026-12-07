"""Per-session built-in browser host: lifecycle, screencast, takeover, input queue."""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from zenagent.browser.cdp import CdpClient, CdpError
from zenagent.browser.executable import find_browser_executable
from zenagent.browser.input_map import cdp_key_event, cdp_mouse_event, cdp_text_event
from zenagent.browser.launcher import (
    DEFAULT_VIEWPORT,
    BrowserLaunchError,
    ChromeProcess,
    PortInUseError,
    pick_free_port,
)
from zenagent.browser.profile import ProfileLease, acquire_profile

__all__ = [
    "BrowserHost",
    "BrowserStateSnapshot",
    "parse_current_tab_url",
]

EventEmit = Callable[[dict[str, Any]], None]
RestartMcpFn = Callable[[int], Awaitable[bool]]
FallbackMcpFn = Callable[[], Awaitable[bool]]

_OPEN_TABS_CURRENT_RE = re.compile(
    r"^\s*-\s*\d+:\s*\(current\)\s*\[[^\]]*\]\(([^)]+)\)",
    re.MULTILINE,
)

_DEFAULT_FPS = 10.0
_DEFAULT_JPEG_QUALITY = 60
_DEFAULT_WATCH_LEASE_S = 120.0
_DEFAULT_IDLE_TIMEOUT_S = 900.0
_MAX_INPUT_QUEUE = 128


def parse_current_tab_url(tool_result_text: str) -> str | None:
    """Extract the ``(current)`` tab URL from Playwright MCP's ``Open tabs`` block."""
    if "Open tabs" not in tool_result_text or "(current)" not in tool_result_text:
        return None
    match = _OPEN_TABS_CURRENT_RE.search(tool_result_text)
    if match is None:
        return None
    url = match.group(1).strip()
    return url or None


@dataclass
class _TargetInfo:
    target_id: str
    url: str = ""
    title: str = ""


@dataclass
class BrowserStateSnapshot:
    """Public state payload for ``event.type == "browser", kind == "state"``."""

    phase: str = "off"  # off | starting | live | unavailable
    reason: str | None = None
    url: str | None = None
    title: str | None = None
    takeover: bool = False
    waiting_calls: int = 0
    dialog: dict[str, str] | None = None
    viewport: dict[str, int] | None = None
    temp_profile: bool = False

    def to_wire(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "phase": self.phase,
            "takeover": self.takeover,
            "waiting_calls": self.waiting_calls,
        }
        if self.reason is not None:
            payload["reason"] = self.reason
        if self.url is not None:
            payload["url"] = self.url
        if self.title is not None:
            payload["title"] = self.title
        if self.dialog is not None:
            payload["dialog"] = dict(self.dialog)
        if self.viewport is not None:
            payload["viewport"] = dict(self.viewport)
        if self.temp_profile:
            payload["temp_profile"] = True
        return payload


class BrowserHost:
    """Owns one session's headless Chrome, CDP observer, screencast & takeover."""

    def __init__(
        self,
        *,
        project_root: Path | str | None,
        claimed_server: str | None,
        port: int | None = None,
        executable: Path | None = None,
        unavailable_reason: str | None = None,
        emit: EventEmit | None = None,
        restart_mcp: RestartMcpFn | None = None,
        fallback_mcp: FallbackMcpFn | None = None,
        viewport: tuple[int, int] = DEFAULT_VIEWPORT,
        fps: float = _DEFAULT_FPS,
        watch_lease_s: float = _DEFAULT_WATCH_LEASE_S,
        idle_timeout_s: float = _DEFAULT_IDLE_TIMEOUT_S,
        port_retry_delay_s: float = 1.0,
        port_retry_attempts: int = 3,
        port_rotate_rounds: int = 2,
    ) -> None:
        self._project_root = project_root
        self.claimed_server = claimed_server
        self.port = port if port is not None else pick_free_port()
        self._executable = executable
        self._emit = emit
        self._restart_mcp = restart_mcp
        self._fallback_mcp = fallback_mcp
        self._viewport = viewport
        self._fps = max(1.0, fps)
        self._watch_lease_s = watch_lease_s
        self._idle_timeout_s = idle_timeout_s
        self._port_retry_delay_s = port_retry_delay_s
        self._port_retry_attempts = port_retry_attempts
        self._port_rotate_rounds = port_rotate_rounds

        self._ready_lock = asyncio.Lock()
        self._takeover_released = asyncio.Event()
        self._takeover_released.set()
        self._fallen_back = unavailable_reason is not None
        self._closed = False

        self._state = BrowserStateSnapshot(
            phase="unavailable" if unavailable_reason else "off",
            reason=unavailable_reason,
            viewport={"width": viewport[0], "height": viewport[1]},
        )
        self._profile: ProfileLease | None = None
        self._chrome: ChromeProcess | None = None
        self._cdp: CdpClient | None = None
        self._targets: dict[str, _TargetInfo] = {}
        self._followed_target_id: str | None = None
        self._followed_session_id: str | None = None
        self._screencast_active = False

        self._watch_deadline: float = 0.0
        self._last_activity: float = time.monotonic()
        self._frame_seq = 0
        self._latest_frame: dict[str, Any] | None = None
        self._pacer_task: asyncio.Task[None] | None = None
        self._idle_task: asyncio.Task[None] | None = None
        self._input_queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue(
            maxsize=_MAX_INPUT_QUEUE
        )
        self._input_task: asyncio.Task[None] | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    # -- public state & wiring ----------------------------------------------

    def set_emitter(self, emit: EventEmit | None) -> None:
        self._emit = emit

    def state_wire(self) -> dict[str, Any]:
        return self._state.to_wire()

    @property
    def is_live(self) -> bool:
        return (
            self._chrome is not None
            and self._chrome.alive
            and self._cdp is not None
            and not self._cdp.closed
        )

    @property
    def is_watched(self) -> bool:
        return self._watch_deadline > time.monotonic()

    @property
    def takeover(self) -> bool:
        return self._state.takeover

    def _emit_event(self, kind: str, payload: dict[str, Any]) -> None:
        if self._emit is None or self._closed:
            return
        self._emit({"type": "browser", "kind": kind, **payload})

    def _emit_state(self) -> None:
        self._emit_event("state", self._state.to_wire())

    def _spawn_bg(self, coro: Coroutine[Any, Any, Any]) -> None:
        task: asyncio.Task[Any] = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    # -- MCP hooks ----------------------------------------------------------

    async def before_call(self, server: str, _tool: str, abort: Any = None) -> None:
        """Ensure browser is ready and wait out human takeover before an MCP call."""
        if self._closed or self._fallen_back or server != self.claimed_server:
            return
        self._last_activity = time.monotonic()
        ready = await self.ensure_ready()
        if not ready or self._fallen_back:
            return
        await self._wait_takeover_release(abort)
        self._last_activity = time.monotonic()

    def after_call(self, server: str, _tool: str, result_text: str) -> None:
        """Follow tab switches reported in Playwright MCP's ``Open tabs`` block."""
        if self._closed or self._fallen_back or server != self.claimed_server:
            return
        self._last_activity = time.monotonic()
        url = parse_current_tab_url(result_text)
        if not url or not self.is_live:
            return
        for tid, info in self._targets.items():
            if info.url == url and tid != self._followed_target_id:
                self._spawn_bg(self._follow_target(tid))
                return

    async def _wait_takeover_release(self, abort: Any) -> None:
        if not self._state.takeover:
            return
        self._state.waiting_calls += 1
        self._emit_state()
        try:
            while self._state.takeover and not self._closed:
                if abort is not None and abort.aborted:
                    raise asyncio.CancelledError("aborted while waiting for takeover")
                release_task = asyncio.create_task(self._takeover_released.wait())
                tasks: set[asyncio.Task[Any]] = {release_task}
                abort_task: asyncio.Task[Any] | None = None
                if abort is not None:
                    abort_task = asyncio.create_task(abort.wait())
                    tasks.add(abort_task)
                try:
                    done, _ = await asyncio.wait(
                        tasks, return_when=asyncio.FIRST_COMPLETED
                    )
                    if abort_task is not None and abort_task in done:
                        raise asyncio.CancelledError("aborted while waiting for takeover")
                finally:
                    for task in tasks:
                        if not task.done():
                            task.cancel()
                            with contextlib.suppress(asyncio.CancelledError, Exception):
                                await task
        finally:
            self._state.waiting_calls = max(0, self._state.waiting_calls - 1)
            self._emit_state()

    # -- startup & recovery -------------------------------------------------

    async def ensure_ready(self) -> bool:
        """Lazily start Chrome (with port recovery and auto-fallback on total failure)."""
        async with self._ready_lock:
            if self._closed or self._fallen_back:
                return False
            if self.is_live:
                return True
            await self._teardown_browser()
            exe = self._executable or find_browser_executable()
            if exe is None:
                await self._trigger_fallback("没找到 Chrome")
                return False
            self._state.phase = "starting"
            self._state.reason = None
            self._emit_state()

            error_reason = await self._launch_with_recovery(exe)
            if error_reason is not None:
                await self._trigger_fallback(error_reason)
                return False
            self._state.phase = "live"
            self._state.reason = None
            self._state.temp_profile = bool(self._profile and self._profile.temp_profile)
            self._emit_state()
            self._ensure_background_workers()
            return True

    async def _launch_with_recovery(self, executable: Path) -> str | None:
        last_error = "内置浏览器启动失败"
        for rotate_round in range(self._port_rotate_rounds + 1):
            for attempt in range(self._port_retry_attempts):
                try:
                    await self._start_once(executable, self.port)
                    return None
                except PortInUseError as exc:
                    last_error = str(exc)
                    if attempt + 1 < self._port_retry_attempts:
                        await asyncio.sleep(self._port_retry_delay_s)
                except (BrowserLaunchError, CdpError, OSError) as exc:
                    last_error = str(exc)
                    break
            if rotate_round >= self._port_rotate_rounds or self._restart_mcp is None:
                break
            new_port = pick_free_port()
            restarted = await self._restart_mcp(new_port)
            if not restarted:
                break
            self.port = new_port
        return last_error

    async def _start_once(self, executable: Path, port: int) -> None:
        lease = acquire_profile(self._project_root)
        chrome: ChromeProcess | None = None
        cdp: CdpClient | None = None
        try:
            chrome = await ChromeProcess.spawn(
                executable,
                port=port,
                user_data_dir=lease.user_data_dir,
                viewport=self._viewport,
            )
            cdp = await CdpClient.connect(chrome.ws_url)
            self._profile = lease
            self._chrome = chrome
            self._cdp = cdp
            cdp.on_event(self._on_cdp_event)
            await cdp.send("Target.setDiscoverTargets", {"discover": True})
            result = await cdp.send("Target.getTargets")
            infos = result.get("targetInfos") or []
            for raw in infos:
                if isinstance(raw, dict):
                    self._record_target(raw)
            if self._targets:
                first_id = next(iter(self._targets))
                await self._follow_target(first_id)
        except BaseException:
            if cdp is not None:
                await cdp.close()
            if chrome is not None:
                await chrome.stop()
            lease.release()
            self._cdp = None
            self._chrome = None
            self._profile = None
            raise

    async def _trigger_fallback(self, reason: str) -> None:
        await self._teardown_browser()
        self._fallen_back = True
        self._state.phase = "unavailable"
        self._state.reason = reason
        self._state.url = None
        self._state.title = None
        self._state.dialog = None
        self._set_takeover_state(False)
        self._emit_state()
        if self._fallback_mcp is not None:
            ok = await self._fallback_mcp()
            if not ok:
                raise RuntimeError(f"内置浏览器不可用：{reason}")

    # -- target observation & screencast ------------------------------------

    def _record_target(self, info: Mapping[str, Any]) -> _TargetInfo | None:
        if info.get("type") != "page":
            return None
        tid = str(info.get("targetId") or "")
        if not tid:
            return None
        entry = self._targets.get(tid)
        if entry is None:
            entry = _TargetInfo(target_id=tid)
            self._targets[tid] = entry
        if isinstance(info.get("url"), str):
            entry.url = info["url"]
        if isinstance(info.get("title"), str):
            entry.title = info["title"]
        return entry

    def _on_cdp_event(
        self, method: str, params: dict[str, Any], session_id: str | None
    ) -> None:
        if method == "Target.targetCreated":
            info = params.get("targetInfo")
            if isinstance(info, dict):
                entry = self._record_target(info)
                if entry is not None:
                    self._spawn_bg(self._follow_target(entry.target_id))
            return
        if method == "Target.targetInfoChanged":
            info = params.get("targetInfo")
            if isinstance(info, dict):
                entry = self._record_target(info)
                if entry is not None and entry.target_id == self._followed_target_id:
                    self._sync_target_meta(entry)
            return
        if method == "Target.targetDestroyed":
            tid = str(params.get("targetId") or "")
            self._targets.pop(tid, None)
            if tid == self._followed_target_id:
                next_tid = next(iter(self._targets), None)
                self._spawn_bg(self._follow_target(next_tid))
            return
        if session_id != self._followed_session_id:
            return
        if method == "Page.screencastFrame":
            self._handle_screencast_frame(params, session_id)
        elif method == "Page.frameNavigated":
            frame = params.get("frame")
            if isinstance(frame, dict) and not frame.get("parentId"):
                url = frame.get("url")
                if isinstance(url, str):
                    self._state.url = url
                    if self._followed_target_id in self._targets:
                        self._targets[self._followed_target_id].url = url
                    self._emit_state()
        elif method == "Page.javascriptDialogOpening":
            self._state.dialog = {
                "kind": str(params.get("type") or "alert"),
                "message": str(params.get("message") or ""),
            }
            self._emit_state()
        elif method == "Page.javascriptDialogClosed" and self._state.dialog is not None:
            self._state.dialog = None
            self._emit_state()

    def _sync_target_meta(self, entry: _TargetInfo) -> None:
        changed = self._state.url != entry.url or self._state.title != entry.title
        self._state.url = entry.url or None
        self._state.title = entry.title or None
        if changed:
            self._emit_state()

    async def _follow_target(self, target_id: str | None) -> None:
        cdp = self._cdp
        if cdp is None or cdp.closed:
            return
        if target_id == self._followed_target_id and self._followed_session_id:
            return
        old_sid = self._followed_session_id
        if old_sid is not None:
            if self._screencast_active:
                self._screencast_active = False
                await cdp.send_nowait("Page.stopScreencast", session_id=old_sid)
            with contextlib.suppress(CdpError):
                await cdp.send("Target.detachFromTarget", {"sessionId": old_sid})
        self._followed_target_id = None
        self._followed_session_id = None
        self._state.dialog = None
        if target_id is None or target_id not in self._targets:
            self._state.url = None
            self._state.title = None
            self._emit_state()
            return
        try:
            attached = await cdp.send(
                "Target.attachToTarget", {"targetId": target_id, "flatten": True}
            )
            sid = str(attached.get("sessionId") or "")
            if not sid:
                return
            self._followed_target_id = target_id
            self._followed_session_id = sid
            await cdp.send("Page.enable", session_id=sid)
            entry = self._targets.get(target_id)
            if entry is not None:
                self._state.url = entry.url or None
                self._state.title = entry.title or None
            self._emit_state()
            if self.is_watched:
                await self._start_screencast()
        except CdpError:
            pass

    def _handle_screencast_frame(
        self, params: Mapping[str, Any], session_id: str | None
    ) -> None:
        cdp = self._cdp
        ack_id = params.get("sessionId")
        if cdp is not None and isinstance(ack_id, int):
            self._spawn_bg(
                cdp.send_nowait(
                    "Page.screencastFrameAck",
                    {"sessionId": ack_id},
                    session_id=session_id,
                )
            )
        if not self.is_watched:
            return
        data = params.get("data")
        if not isinstance(data, str) or not data:
            return
        raw_meta = params.get("metadata")
        meta = raw_meta if isinstance(raw_meta, dict) else {}
        width = int(meta.get("deviceWidth") or self._viewport[0])
        height = int(meta.get("deviceHeight") or self._viewport[1])
        self._latest_frame = {"width": width, "height": height, "data": data}

    async def _start_screencast(self) -> None:
        cdp = self._cdp
        sid = self._followed_session_id
        if cdp is None or cdp.closed or sid is None or self._screencast_active:
            return
        self._screencast_active = True
        try:
            await cdp.send(
                "Page.startScreencast",
                {
                    "format": "jpeg",
                    "quality": _DEFAULT_JPEG_QUALITY,
                    "maxWidth": self._viewport[0],
                    "maxHeight": self._viewport[1],
                },
                session_id=sid,
            )
        except CdpError:
            self._screencast_active = False

    async def _stop_screencast(self) -> None:
        if not self._screencast_active:
            return
        self._screencast_active = False
        self._latest_frame = None
        cdp = self._cdp
        sid = self._followed_session_id
        if cdp is not None and not cdp.closed and sid is not None:
            await cdp.send_nowait("Page.stopScreencast", session_id=sid)

    # -- watch / takeover / non-blocking input ------------------------------

    def watch(self) -> dict[str, Any]:
        """Start or renew frame streaming lease and return current state."""
        self._watch_deadline = time.monotonic() + self._watch_lease_s
        self._last_activity = time.monotonic()
        if self.is_live:
            self._ensure_background_workers()
            self._spawn_bg(self._start_screencast())
        return self.state_wire()

    def unwatch(self) -> None:
        """Stop streaming and release any active takeover."""
        self._watch_deadline = 0.0
        self._latest_frame = None
        if self._state.takeover:
            self._set_takeover_state(False)
            self._emit_state()
        self._spawn_bg(self._stop_screencast())

    def set_takeover(self, on: bool) -> dict[str, Any]:
        """Enable or disable human takeover."""
        next_val = bool(on) and self.is_live
        if next_val != self._state.takeover:
            self._set_takeover_state(next_val)
            self._emit_state()
        if next_val:
            self._last_activity = time.monotonic()
        return self.state_wire()

    def _set_takeover_state(self, on: bool) -> None:
        self._state.takeover = on
        if on:
            self._takeover_released.clear()
        else:
            self._takeover_released.set()

    def enqueue_pointer_events(self, events: Sequence[Mapping[str, Any]]) -> None:
        """Non-blocking enqueue of pointer events (only forwarded during takeover)."""
        if not self._state.takeover or self._state.dialog is not None or not self.is_live:
            return
        self._last_activity = time.monotonic()
        for raw in events:
            cmd = cdp_mouse_event(raw)
            if cmd is not None:
                self._enqueue_cdp(cmd, coalesce_move=(raw.get("kind") == "move"))

    def enqueue_key(
        self,
        *,
        event_type: str,
        key: str,
        code: str = "",
        modifiers: object = 0,
    ) -> None:
        if not self._state.takeover or self._state.dialog is not None or not self.is_live:
            return
        self._last_activity = time.monotonic()
        cmd = cdp_key_event(
            event_type=event_type, key=key, code=code, modifiers=modifiers
        )
        if cmd is not None:
            self._enqueue_cdp(cmd, coalesce_move=False)

    def enqueue_text(self, text: str) -> None:
        if not self._state.takeover or self._state.dialog is not None or not self.is_live:
            return
        self._last_activity = time.monotonic()
        cmd = cdp_text_event(text)
        if cmd is not None:
            self._enqueue_cdp(cmd, coalesce_move=False)

    def handle_dialog(self, *, accept: bool, text: str | None = None) -> None:
        """Answer an open JS ``alert``/``confirm``/``prompt`` dialog non-blockingly."""
        if not self.is_live or self._state.dialog is None:
            return
        params: dict[str, Any] = {"accept": bool(accept)}
        if text is not None:
            params["promptText"] = text
        self._state.dialog = None
        self._emit_state()
        cdp = self._cdp
        sid = self._followed_session_id
        if cdp is not None and sid is not None:
            self._spawn_bg(
                cdp.send_nowait("Page.handleJavaScriptDialog", params, session_id=sid)
            )

    def _enqueue_cdp(
        self, command: tuple[str, dict[str, Any]], *, coalesce_move: bool
    ) -> None:
        if self._input_queue.full():
            if coalesce_move:
                return
            with contextlib.suppress(asyncio.QueueEmpty):
                self._input_queue.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            self._input_queue.put_nowait(command)

    def _ensure_background_workers(self) -> None:
        if self._pacer_task is None or self._pacer_task.done():
            self._pacer_task = asyncio.create_task(self._frame_pacer_loop())
        if self._input_task is None or self._input_task.done():
            self._input_task = asyncio.create_task(self._input_worker_loop())
        if self._idle_task is None or self._idle_task.done():
            self._idle_task = asyncio.create_task(self._idle_watcher_loop())

    async def _frame_pacer_loop(self) -> None:
        interval = 1.0 / self._fps
        while not self._closed:
            await asyncio.sleep(interval)
            if not self.is_watched:
                if self._screencast_active:
                    await self._stop_screencast()
                if self._state.takeover:
                    self._set_takeover_state(False)
                    self._emit_state()
                continue
            frame = self._latest_frame
            if frame is None:
                continue
            self._latest_frame = None
            self._frame_seq += 1
            self._emit_event(
                "frame",
                {
                    "seq": self._frame_seq,
                    "width": frame["width"],
                    "height": frame["height"],
                    "data": frame["data"],
                },
            )

    async def _input_worker_loop(self) -> None:
        while not self._closed:
            method, params = await self._input_queue.get()
            # Coalesce back-to-back mouseMoved entries in queue.
            while (
                method == "Input.dispatchMouseEvent"
                and params.get("type") == "mouseMoved"
                and not self._input_queue.empty()
            ):
                nxt_m, nxt_p = self._input_queue.get_nowait()
                if (
                    nxt_m == "Input.dispatchMouseEvent"
                    and nxt_p.get("type") == "mouseMoved"
                ):
                    params = nxt_p
                    continue
                await self._dispatch_input_cdp(method, params)
                method, params = nxt_m, nxt_p
                break
            await self._dispatch_input_cdp(method, params)

    async def _dispatch_input_cdp(self, method: str, params: dict[str, Any]) -> None:
        cdp = self._cdp
        sid = self._followed_session_id
        if cdp is None or cdp.closed or sid is None:
            return
        with contextlib.suppress(CdpError):
            await cdp.send(method, params, session_id=sid, timeout_s=2.0)

    async def _idle_watcher_loop(self) -> None:
        check_interval = min(30.0, max(0.05, self._idle_timeout_s / 4.0))
        while not self._closed:
            await asyncio.sleep(check_interval)
            if not self.is_live or self.is_watched or self._state.takeover:
                continue
            if time.monotonic() - self._last_activity >= self._idle_timeout_s:
                async with self._ready_lock:
                    if (
                        self.is_live
                        and not self.is_watched
                        and not self._state.takeover
                    ):
                        await self._teardown_browser()
                        self._state.phase = "off"
                        self._state.url = None
                        self._state.title = None
                        self._state.dialog = None
                        self._state.temp_profile = False
                        self._emit_state()

    # -- session switch & teardown ------------------------------------------

    async def on_session_switch(self) -> None:
        """Clear watch/takeover and shut down Chrome on in-place session switch."""
        self._watch_deadline = 0.0
        self._latest_frame = None
        self._set_takeover_state(False)
        async with self._ready_lock:
            await self._teardown_browser()
            if not self._fallen_back:
                self._state.phase = "off"
                self._state.reason = None
            self._state.url = None
            self._state.title = None
            self._state.dialog = None
            self._state.temp_profile = False
            self._emit_state()

    async def _teardown_browser(self, *, grace_s: float = 0.5) -> None:
        self._screencast_active = False
        self._followed_target_id = None
        self._followed_session_id = None
        self._targets.clear()
        self._latest_frame = None
        cdp, self._cdp = self._cdp, None
        if cdp is not None:
            await cdp.close()
        chrome, self._chrome = self._chrome, None
        if chrome is not None:
            await chrome.stop(grace_s=grace_s)
        profile, self._profile = self._profile, None
        if profile is not None:
            profile.release()

    async def close(self, *, grace_s: float = 0.5) -> None:
        if self._closed:
            return
        self._closed = True
        self._watch_deadline = 0.0
        self._set_takeover_state(False)
        tasks = [
            t
            for t in (self._pacer_task, self._input_task, self._idle_task, *self._bg_tasks)
            if t is not None and not t.done()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._pacer_task = None
        self._input_task = None
        self._idle_task = None
        self._bg_tasks.clear()
        await self._teardown_browser(grace_s=grace_s)
