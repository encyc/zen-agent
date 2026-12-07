"""Async Chrome DevTools Protocol client over ``CdpWebSocket``."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable
from typing import Any

from zenagent.browser.ws import CdpWebSocket, WebSocketError

__all__ = ["CdpClient", "CdpError"]

EventCallback = Callable[[str, dict[str, Any], str | None], Any]


class CdpError(RuntimeError):
    """Error returned by Chrome DevTools Protocol or lost CDP transport."""


class CdpClient:
    """Multiplexed JSON-RPC CDP client supporting browser & flat target sessions."""

    def __init__(self, ws: CdpWebSocket) -> None:
        self._ws = ws
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._listeners: list[EventCallback] = []
        self._closed = False
        self._reader_task = asyncio.create_task(self._read_loop())

    @classmethod
    async def connect(cls, ws_url: str, *, timeout_s: float = 5.0) -> CdpClient:
        ws = await CdpWebSocket.connect(ws_url, timeout_s=timeout_s)
        return cls(ws)

    @property
    def closed(self) -> bool:
        return self._closed or self._ws.closed

    def on_event(self, callback: EventCallback) -> Callable[[], None]:
        self._listeners.append(callback)

        def _remove() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(callback)

        return _remove

    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout_s: float = 5.0,
    ) -> dict[str, Any]:
        if self.closed:
            raise CdpError("CDP connection is closed")
        self._next_id += 1
        req_id = self._next_id
        payload: dict[str, Any] = {"id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        if session_id is not None:
            payload["sessionId"] = session_id
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[req_id] = future
        try:
            await self._ws.send_text(json.dumps(payload, separators=(",", ":")))
        except WebSocketError as exc:
            self._pending.pop(req_id, None)
            raise CdpError(f"CDP send failed: {exc}") from exc
        try:
            return await asyncio.wait_for(future, timeout=timeout_s)
        except TimeoutError as exc:
            self._pending.pop(req_id, None)
            raise CdpError(f"CDP timeout for {method}") from exc

    async def send_nowait(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
    ) -> None:
        """Fire a CDP command without waiting for its reply (e.g. screencast ack)."""
        if self.closed:
            return
        self._next_id += 1
        payload: dict[str, Any] = {"id": self._next_id, "method": method}
        if params is not None:
            payload["params"] = params
        if session_id is not None:
            payload["sessionId"] = session_id
        with contextlib.suppress(WebSocketError, OSError):
            await self._ws.send_text(json.dumps(payload, separators=(",", ":")))

    async def _read_loop(self) -> None:
        try:
            while not self._closed:
                raw = await self._ws.recv_text()
                if raw is None:
                    break
                self._dispatch_raw(raw)
        except asyncio.CancelledError:
            raise
        except OSError:
            return
        finally:
            self._closed = True
            self._fail_pending("CDP connection closed")

    def _dispatch_raw(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        msg_id = msg.get("id")
        if isinstance(msg_id, int):
            future = self._pending.pop(msg_id, None)
            if future is None or future.done():
                return
            if "error" in msg:
                err = msg["error"]
                detail = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                future.set_exception(CdpError(detail))
            else:
                result = msg.get("result")
                future.set_result(result if isinstance(result, dict) else {})
            return
        method = msg.get("method")
        if isinstance(method, str):
            params = msg.get("params")
            session_id = msg.get("sessionId")
            event_params = params if isinstance(params, dict) else {}
            sid = session_id if isinstance(session_id, str) else None
            for listener in list(self._listeners):
                with contextlib.suppress(Exception):
                    listener(method, event_params, sid)

    def _fail_pending(self, reason: str) -> None:
        pending = list(self._pending.values())
        self._pending.clear()
        for future in pending:
            if not future.done():
                future.set_exception(CdpError(reason))

    async def close(self) -> None:
        if self._closed and self._reader_task.done():
            return
        self._closed = True
        await self._ws.close()
        self._reader_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await self._reader_task
        self._fail_pending("CDP client closed")
