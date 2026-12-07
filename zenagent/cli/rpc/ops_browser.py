"""RPC handlers for the built-in browser panel (module-level dispatcher).

Kept outside ``RpcServer`` and ``RpcHost`` (like ``ops_git.py`` / ``ops_history.py``)
so both stay cleanly within architecture shape budgets. Every input op enqueues
onto ``BrowserHost``'s bounded async queue and answers immediately without
awaiting CDP I/O, so a hung page or open JS dialog can never block
``RpcHost.run()``'s stdin loop.
"""

from __future__ import annotations

from typing import Any

from zenagent.app import browser_wiring
from zenagent.cli.rpc.ops_config import _handle_prefs
from zenagent.cli.rpc.ops_history import dispatch_history_op

__all__ = [
    "BROWSER_OPS",
    "attach_browser_emitter",
    "close_host_browsers",
    "dispatch_browser_op",
    "dispatch_host_pref",
    "dispatch_server_ext_op",
]

BROWSER_OPS = frozenset(
    {
        "browser_watch",
        "browser_unwatch",
        "browser_input",
        "browser_key",
        "browser_text",
        "browser_takeover",
        "browser_dialog",
    }
)

_OFF_STATE: dict[str, Any] = {
    "phase": "off",
    "takeover": False,
    "waiting_calls": 0,
}

_MAX_INPUT_BATCH = 256


def attach_browser_emitter(server: Any) -> None:
    """Install a session-tagged browser event emitter on ``server.runtime``."""
    runtime = getattr(server, "runtime", None)
    if runtime is None:
        return

    def _emit(event: dict[str, Any]) -> None:
        if getattr(server, "_closed", False):
            return
        server._send({"type": "event", "event": event})

    browser_wiring.set_browser_emitter(runtime, _emit)


async def close_host_browsers(host: Any) -> None:
    """Concurrently stop all resident slot browsers inside the 3s shutdown budget."""
    await browser_wiring.close_many(
        [slot.runtime for slot in host.slots.values()],
        grace_s=0.5,
    )


async def dispatch_host_pref(
    host: Any, kind: str, request: dict, request_id: Any, line: str
) -> bool | None:
    """Handle host-level pref ops (``builtin_browser`` broadcast and memory switch).

    Returns ``None`` when ``kind`` is not a host pref op; otherwise returns the
    ``_handle_line`` continuation boolean.
    """
    if kind == "set_pref" and request.get("name") == "builtin_browser":
        frame = _handle_prefs(request, request_id)
        if frame.get("type") == "result":
            any_pending = False
            for slot in list(host.slots.values()):
                applied = await slot.server._apply_or_defer()
                if not applied:
                    any_pending = True
            frame["apply_pending"] = any_pending
        host._send(frame)
        return True
    if kind in ("memory_state", "memory_set"):
        slot = host._slot_for(request)
        if slot is not None:
            return await slot.server._handle_line(line)
        host._memory_switch_op(request, request_id, kind)
        return True
    return None


async def dispatch_server_ext_op(
    server: Any, kind: object, request: dict, request_id: Any
) -> bool | None:
    """Dispatch history (``metrics``/``rewind``/``restore``) and ``browser_*`` ops."""
    if not isinstance(kind, str):
        return None
    if kind in ("metrics", "rewind", "restore"):
        return await dispatch_history_op(server, kind, request, request_id)
    if kind in (
        "browser_watch",
        "browser_unwatch",
        "browser_input",
        "browser_key",
        "browser_text",
        "browser_takeover",
        "browser_dialog",
    ):
        return dispatch_browser_op(server, kind, request, request_id)
    return None


def dispatch_browser_op(server: Any, kind: str, request: dict, request_id: Any) -> bool:
    """Handle one ``browser_*`` request synchronously without blocking stdin."""
    host = browser_wiring.get_browser(getattr(server, "runtime", None))
    if kind == "browser_watch":
        state = host.watch() if host is not None else dict(_OFF_STATE)
        server._send({"type": "result", "id": request_id, "ok": True, "state": state})
        return True
    if kind == "browser_unwatch":
        if host is not None:
            host.unwatch()
        server._send({"type": "result", "id": request_id, "ok": True})
        return True
    if kind == "browser_takeover":
        on = bool(request.get("on"))
        state = host.set_takeover(on) if host is not None else dict(_OFF_STATE)
        server._send({"type": "result", "id": request_id, "ok": True, "state": state})
        return True
    if kind == "browser_input":
        raw_events = request.get("events")
        if not isinstance(raw_events, list) or len(raw_events) > _MAX_INPUT_BATCH:
            server._send(
                {
                    "type": "error",
                    "id": request_id,
                    "message": "browser_input needs an events list",
                }
            )
            return True
        if host is not None:
            host.enqueue_pointer_events(
                [item for item in raw_events if isinstance(item, dict)]
            )
        server._send({"type": "result", "id": request_id, "ok": True})
        return True
    if kind == "browser_key":
        event_type = (
            request.get("event_type") or request.get("key_type") or request.get("action")
        )
        key = request.get("key")
        if event_type not in ("down", "up") or not isinstance(key, str) or not key:
            server._send(
                {
                    "type": "error",
                    "id": request_id,
                    "message": "browser_key needs event_type ('down'|'up') and key",
                }
            )
            return True
        if host is not None:
            host.enqueue_key(
                event_type=event_type,
                key=key,
                code=str(request.get("code") or ""),
                modifiers=request.get("modifiers", 0),
            )
        server._send({"type": "result", "id": request_id, "ok": True})
        return True
    if kind == "browser_text":
        text = request.get("text")
        if not isinstance(text, str):
            server._send(
                {
                    "type": "error",
                    "id": request_id,
                    "message": "browser_text needs text",
                }
            )
            return True
        if host is not None and text:
            host.enqueue_text(text)
        server._send({"type": "result", "id": request_id, "ok": True})
        return True
    if kind == "browser_dialog":
        accept = bool(request.get("accept"))
        raw_text = request.get("text")
        text_val = raw_text if isinstance(raw_text, str) else None
        if host is not None:
            host.handle_dialog(accept=accept, text=text_val)
        server._send({"type": "result", "id": request_id, "ok": True})
        return True
    server._send(
        {"type": "error", "id": request_id, "message": f"unknown browser op: {kind}"}
    )
    return True
