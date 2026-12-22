"""RPC handlers for the built-in browser panel (module-level dispatcher).

Kept outside ``RpcServer`` and ``RpcHost`` (like ``ops_git.py`` / ``ops_history.py``)
so both stay cleanly within architecture shape budgets. Every input op enqueues
onto ``BrowserHost``'s bounded async queue and answers immediately without
awaiting CDP I/O, so a hung page or open JS dialog can never block
``RpcHost.run()``'s stdin loop.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from weakref import WeakKeyDictionary

from zenagent.app.runtime import browser_wiring
from zenagent.cli.rpc.ops_ext import dispatch_server_ext
from zenagent.cli.rpc.ops_history import dispatch_history_op

#: Server-side diagnostics; raw exception detail never crosses the wire.
logger = logging.getLogger(__name__)

__all__ = [
    "BROWSER_OPS",
    "attach_browser_emitter",
    "broadcast_browser_pref_reconfigure",
    "broadcast_pref_recompose",
    "close_host_browsers",
    "dispatch_browser_op",
    "dispatch_server_ext_op",
    "register_host_slots",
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
_SERVER_HOSTS: WeakKeyDictionary[Any, Any] = WeakKeyDictionary()


def register_host_slots(host: Any) -> None:
    """Remember ``host`` for all currently resident slot servers."""
    for slot in host.slots.values():
        _SERVER_HOSTS[slot.server] = host


async def broadcast_browser_pref_reconfigure(server: Any) -> bool:
    """Reconfigure every sibling slot in ``server``'s host (else ``server`` alone).

    Returns ``True`` when at least one slot deferred apply until idle.
    """
    host = _SERVER_HOSTS.get(server)
    targets = (
        [slot.server for slot in list(host.slots.values())]
        if host is not None
        else [server]
    )
    any_pending = False
    for target in targets:
        apply_now = getattr(target, "_apply_or_defer", None)
        if apply_now is not None and not await apply_now():
            any_pending = True
    return any_pending


async def broadcast_pref_recompose(server: Any) -> bool:
    """Rebuild the tool list on every sibling slot after a tool-gating pref.

    Same host-wide walk as :func:`broadcast_browser_pref_reconfigure`, but the
    apply is ``runtime._recompose()``: an idle slot rebuilds immediately, a
    slot mid-turn schedules the rebuild for when the run ends (the model has
    already been told its tool set; swapping mid-run would contradict it).
    Returns ``True`` when at least one slot deferred apply until idle.
    """
    host = _SERVER_HOSTS.get(server)
    targets = (
        [slot.server for slot in list(host.slots.values())]
        if host is not None
        else [server]
    )
    any_pending = False
    for target in targets:
        if await _recompose_or_defer(target) is False:
            any_pending = True
    return any_pending


async def _recompose_or_defer(server: Any) -> bool:
    """``runtime._recompose()`` now, or schedule it for idle; False = deferred."""
    runtime = getattr(server, "runtime", None)
    if runtime is None:
        return True
    agent = getattr(runtime, "agent", None)
    if agent is not None and getattr(agent, "is_streaming", False):
        tasks = server.__dict__.setdefault("_pref_recompose_tasks", set())
        task = asyncio.create_task(_recompose_when_idle(server))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return False
    runtime._recompose()
    return True


async def _recompose_when_idle(server: Any) -> None:
    if getattr(server, "_closed", False):
        return
    try:
        runtime = getattr(server, "runtime", None)
        if runtime is None:
            return
        agent = getattr(runtime, "agent", None)
        while agent is not None and agent.is_streaming:
            await asyncio.sleep(0.5)
        if getattr(server, "_closed", False):
            return
        runtime._recompose()
    except Exception as exc:
        logger.warning(
            "pref deferred recompose failed: %s",
            exc,
            exc_info=True,
        )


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


async def dispatch_server_ext_op(
    server: Any, kind: str, request: dict, request_id: Any
) -> bool:
    """Dispatch history (``metrics``/``rewind``/``restore``), ``ext``, and ``browser_*`` ops."""
    if kind == "ext":
        return await dispatch_server_ext(server, request, request_id)
    if kind == "providers":
        from zenagent.cli.rpc.ops_providers import dispatch_providers_op

        await dispatch_providers_op(
            server, request, request_id, host=_SERVER_HOSTS.get(server)
        )
        return True
    if kind == "ssh":
        from zenagent.cli.rpc.ops_ssh import dispatch_ssh_op

        await dispatch_ssh_op(server, request, request_id)
        return True
    if kind in ("metrics", "rewind", "restore"):
        return await dispatch_history_op(server, kind, request, request_id)
    return dispatch_browser_op(server, kind, request, request_id)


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
