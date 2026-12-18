"""NDJSON JSON-RPC connection used by the ACP agent.

One reader task owns stdin; every inbound request is dispatched in its own task
so a long ``session/prompt`` never blocks the ``session/cancel`` notification or
the response to an agent-initiated request such as ``session/request_permission``.
Outbound writes are serialized with a lock because they can come from the reader
task, a prompt task, or an event listener.
"""

from __future__ import annotations

import asyncio
import itertools
import threading
import traceback
from collections.abc import Awaitable, Callable
from typing import Any

from zenagent.acp.jsonrpc import (
    CONNECTION_CLOSED,
    INTERNAL_ERROR,
    METHOD_NOT_FOUND,
    RpcError,
    dump,
    err,
    notification,
    ok,
    parse,
    request_message,
)

ReadLine = Callable[[], Awaitable[str | None]]
WriteLine = Callable[[str], None]
RequestHandler = Callable[[str, dict], Awaitable[Any]]
NotificationHandler = Callable[[str, dict], Awaitable[None]]


class Connection:
    """A bidirectional JSON-RPC connection over newline-delimited JSON."""

    def __init__(
        self,
        read_line: ReadLine,
        write_line: WriteLine,
        *,
        on_request: RequestHandler,
        on_notification: NotificationHandler | None = None,
    ) -> None:
        self._read_line = read_line
        self._write_line = write_line
        self._on_request = on_request
        self._on_notification = on_notification
        self._write_lock = threading.Lock()
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._pending_scopes: dict[int, str | None] = {}
        self._tasks: set[asyncio.Task] = set()
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    async def run(self) -> None:
        """Read frames until EOF. Request tasks keep running until close()."""
        while not self._closed:
            line = await self._read_line()
            if line is None:
                return
            line = line.strip()
            if not line:
                continue
            try:
                message = parse(line)
            except RpcError as exc:
                self.respond_error(None, exc.code, exc.message)
                continue
            if "method" in message:
                if message.get("id") is None:
                    if self._on_notification is not None:
                        await self._on_notification(
                            message["method"], message.get("params", {})
                        )
                    continue
                task = asyncio.create_task(
                    self._dispatch(
                        message["id"], message["method"], message.get("params", {})
                    )
                )
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
                continue
            self._resolve(message)

    async def _dispatch(
        self, request_id: object, method: str, params: dict
    ) -> None:
        try:
            result = await self._on_request(method, params)
        except RpcError as exc:
            self.respond_error(request_id, exc.code, exc.message, exc.data)
        except Exception:  # noqa: BLE001 - one bad handler must not kill the wire
            traceback.print_exc()
            self.respond_error(request_id, INTERNAL_ERROR, "internal error")
        else:
            self.respond(request_id, result)

    def _resolve(self, message: dict) -> None:
        request_id = message.get("id")
        if not isinstance(request_id, int):
            return
        future = self._pending.get(request_id)
        if future is None or future.done():
            return
        if "error" in message:
            error = message["error"]
            future.set_exception(
                RpcError(
                    int(error.get("code", INTERNAL_ERROR)),
                    str(error.get("message", "error")),
                    error.get("data"),
                )
            )
        else:
            future.set_result(message.get("result"))

    async def request(
        self,
        method: str,
        params: dict | None = None,
        *,
        scope: str | None = None,
    ) -> Any:
        """Send an agent→client request and await its response.

        ``scope`` lets a session cancel its own pending permission/elicitation
        prompts without failing another session's prompts on the same wire.
        """
        if self._closed:
            raise RpcError(CONNECTION_CLOSED, "connection closed")
        request_id = next(self._ids)
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        self._pending_scopes[request_id] = scope
        try:
            self._send(request_message(request_id, method, params))
            return await future
        finally:
            self._pending.pop(request_id, None)
            self._pending_scopes.pop(request_id, None)

    def notify(self, method: str, params: dict | None = None) -> None:
        self._send(notification(method, params))

    def respond(self, request_id: object, result: object) -> None:
        self._send(ok(request_id, result))

    def respond_error(
        self,
        request_id: object,
        code: int,
        message: str,
        data: object = None,
    ) -> None:
        self._send(err(request_id, code, message, data))

    def _send(self, message: dict) -> None:
        if self._closed:
            return
        line = dump(message)
        with self._write_lock:
            self._write_line(line)

    def cancel_pending(
        self, message: str = "cancelled", *, scope: str | None = None
    ) -> None:
        """Fail agent→client requests still awaiting a response.

        ``session/cancel`` uses this so a permission dialog the client has not
        answered cannot keep the turn alive after the user stopped it. With
        ``scope`` only that session's requests are failed; without it every
        pending request is failed (the connection-close contract).
        """
        for request_id, future in list(self._pending.items()):
            if scope is not None and self._pending_scopes.get(request_id) != scope:
                continue
            if not future.done():
                future.set_exception(RpcError(CONNECTION_CLOSED, message))

    async def close(self) -> None:
        """Stop dispatching and fail every pending agent→client request."""
        if self._closed:
            return
        self._closed = True
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.cancel_pending("connection closed")


def method_not_found(method: str) -> RpcError:
    """The standard error for an unimplemented ACP method."""
    return RpcError(METHOD_NOT_FOUND, f"method not found: {method}")
