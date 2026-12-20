"""Host-level ``bot`` RPC ops: local Bot Gateway status, sessions, approvals.

Implements design spec §4.2. Read-only inspection works even without an active
``InProcessBotHost``; lifecycle, CRUD, room, trigger, and importer ops delegate
to the embedded host attached via ``zenagent.cli.rpc.bot_host.bot_host_for``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from zenagent.bot.approvals import DEFAULT_CONTROL_SOCKET, LocalControlPlaneClient
from zenagent.bot.store import BotStore
from zenagent.cli.rpc.bot_host import bot_host_for

__all__ = ["DEFAULT_BOT_DATA_DIR", "bot_dispatch"]

DEFAULT_BOT_DATA_DIR = Path("~/.zenagent/bot")

#: Map the desktop's short decision vocabulary to the ticket state transition.
_DECISION_MAP: dict[str, str] = {
    "allow": "approved",
    "always": "approved_session",
    "deny": "denied",
}


def _default_db_path() -> Path:
    return (DEFAULT_BOT_DATA_DIR / "gateway.db").expanduser()


def _default_socket_path() -> Path:
    return DEFAULT_CONTROL_SOCKET.expanduser()


@dataclass(frozen=True)
class _BotOpContext:
    request: dict[str, Any]
    op: str
    bot_host: Any
    explicit_db: Any
    explicit_socket: Any
    db_path: Path
    socket_path: Path

    def require_bot_host(self) -> Any:
        if self.bot_host is None:
            raise _BotBridgeError(
                "bot_host_unavailable",
                f"op {self.op!r} requires an active InProcessBotHost",
            )
        return self.bot_host


_OpHandler = Callable[[_BotOpContext], Awaitable[dict[str, Any]]]


async def bot_dispatch(host: Any, request: dict[str, Any], request_id: Any) -> None:
    """Answer one ``kind == "bot"`` request; the host supplies ``_send``.

    A free function rather than a mixin so ``RpcHost``'s class complexity does
    not grow with the bot bridge's branches.
    """
    op = str(request.get("op") or "")
    bot_host = bot_host_for(host)
    try:
        payload = await _bot_payload(request, op, bot_host=bot_host)
    except _BotBridgeError as exc:
        host._send(
            {
                "type": "result",
                "id": request_id,
                "ok": False,
                "error": {"code": exc.code, "message": exc.message, "op": op},
            }
        )
        return
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        host._send(
            {
                "type": "result",
                "id": request_id,
                "ok": False,
                "error": {"code": "bot_bridge_failed", "message": str(exc), "op": op},
            }
        )
        return
    host._send({"type": "result", "id": request_id, "ok": True, **payload})


# -- per-op handlers --------------------------------------------------------


async def _op_status(ctx: _BotOpContext) -> dict[str, Any]:
    if ctx.bot_host is not None and not ctx.explicit_socket:
        return ctx.bot_host.status_dict()
    return await asyncio.to_thread(_bot_status, ctx.socket_path)


async def _op_engine_start(ctx: _BotOpContext) -> dict[str, Any]:
    return await ctx.require_bot_host().start()


async def _op_engine_stop(ctx: _BotOpContext) -> dict[str, Any]:
    grace = ctx.request.get("grace_sec")
    grace_sec = float(grace) if isinstance(grace, (int, float)) else 10.0
    return await ctx.require_bot_host().stop(grace_sec=grace_sec)


async def _op_bots_list(ctx: _BotOpContext) -> dict[str, Any]:
    return await asyncio.to_thread(ctx.require_bot_host().bots_list)


async def _op_bots_save(ctx: _BotOpContext) -> dict[str, Any]:
    spec_dict = ctx.request.get("spec")
    if not isinstance(spec_dict, dict):
        raise _BotBridgeError("invalid_spec", "spec object is required")
    bh = ctx.require_bot_host()
    spec, path = await asyncio.to_thread(bh.bots_save_file, spec_dict)
    return bh.reload_and_emit_save(spec, path)


async def _op_bots_delete(ctx: _BotOpContext) -> dict[str, Any]:
    bot_id = str(ctx.request.get("bot_id") or "").strip()
    bh = ctx.require_bot_host()
    clean, deleted = await asyncio.to_thread(bh.bots_delete_file, bot_id)
    return bh.reload_and_emit_delete(clean, deleted)


async def _op_bots_toggle(ctx: _BotOpContext) -> dict[str, Any]:
    bot_id = str(ctx.request.get("bot_id") or "").strip()
    enabled = ctx.request.get("enabled")
    if not isinstance(enabled, bool):
        raise _BotBridgeError("invalid_enabled", "enabled boolean is required")
    bh = ctx.require_bot_host()
    updated, path = await asyncio.to_thread(bh.bots_toggle_file, bot_id, enabled)
    return bh.reload_and_emit_toggle(updated, path)


async def _op_secrets_set(ctx: _BotOpContext) -> dict[str, Any]:
    key = str(ctx.request.get("key") or "")
    value = ctx.request.get("value")
    if not isinstance(value, str):
        raise _BotBridgeError("invalid_secret", "value string is required")
    ref = await asyncio.to_thread(ctx.require_bot_host().set_secret, key, value)
    return {"ref": ref}


async def _op_import_scan_directory(ctx: _BotOpContext) -> dict[str, Any]:
    directory = str(ctx.request.get("directory") or "").strip()
    if not directory:
        raise _BotBridgeError("missing_directory", "directory is required")
    use_llm = bool(ctx.request.get("use_llm", True))
    timeout_raw = ctx.request.get("timeout_sec")
    timeout_sec = float(timeout_raw) if isinstance(timeout_raw, (int, float)) else 15.0
    return await ctx.require_bot_host().import_scan_directory(
        directory, use_llm=use_llm, timeout_sec=timeout_sec
    )


async def _op_import_apply(ctx: _BotOpContext) -> dict[str, Any]:
    drafts = ctx.request.get("drafts")
    if not isinstance(drafts, list):
        raise _BotBridgeError("invalid_drafts", "drafts list is required")
    model = str(ctx.request.get("model") or "")
    bh = ctx.require_bot_host()
    written = await asyncio.to_thread(bh.import_apply_files, drafts, model=model)
    return bh.reload_and_emit_import(written)


async def _op_room_send(ctx: _BotOpContext) -> dict[str, Any]:
    text = str(ctx.request.get("text") or "")
    raw_mentions = ctx.request.get("mentions")
    mentions = [str(m) for m in raw_mentions] if isinstance(raw_mentions, list) else ()
    raw_images = ctx.request.get("images")
    images = [str(img) for img in raw_images if isinstance(img, str) and img.strip()] if isinstance(raw_images, list) else ()
    default_bot_id = ctx.request.get("default_bot_id")
    sender_uid = str(ctx.request.get("sender_uid") or "desktop-user")
    sender_name = str(ctx.request.get("sender_name") or "You")
    trace_id = str(ctx.request.get("trace_id") or "")
    return await ctx.require_bot_host().room_send(
        text,
        mentions=mentions,
        default_bot_id=str(default_bot_id) if default_bot_id else None,
        sender_uid=sender_uid,
        sender_name=sender_name,
        trace_id=trace_id,
        images=images,
    )


async def _op_room_history(ctx: _BotOpContext) -> dict[str, Any]:
    limit_raw = ctx.request.get("limit")
    limit = int(limit_raw) if isinstance(limit_raw, int) and limit_raw > 0 else 50
    before_raw = ctx.request.get("before_id")
    before_id = int(before_raw) if isinstance(before_raw, int) else None
    return await asyncio.to_thread(
        ctx.require_bot_host().room_history,
        limit=limit,
        before_id=before_id,
    )


async def _op_triggers_list(ctx: _BotOpContext) -> dict[str, Any]:
    return await asyncio.to_thread(ctx.require_bot_host().triggers_list)


async def _op_triggers_run_now(ctx: _BotOpContext) -> dict[str, Any]:
    bot_id = str(ctx.request.get("bot_id") or "").strip()
    trigger_id = str(ctx.request.get("trigger_id") or "").strip()
    if not bot_id or not trigger_id:
        raise _BotBridgeError("missing_trigger", "bot_id and trigger_id are required")
    return await ctx.require_bot_host().triggers_run_now(bot_id, trigger_id)


async def _op_sessions_list(ctx: _BotOpContext) -> dict[str, Any]:
    return await asyncio.to_thread(_bot_sessions_list, ctx.db_path)


async def _op_sessions_read(ctx: _BotOpContext) -> dict[str, Any]:
    session_key = str(ctx.request.get("session_key") or "").strip()
    return await asyncio.to_thread(
        _bot_sessions_read, ctx.db_path, session_key, ctx.request.get("limit")
    )


async def _op_approvals_list(ctx: _BotOpContext) -> dict[str, Any]:
    state = str(ctx.request.get("state") or "pending")
    if ctx.bot_host is not None and not ctx.explicit_socket and not ctx.explicit_db:
        inproc_res = ctx.bot_host.approvals_list_in_process(state)
        if inproc_res is not None:
            return inproc_res
    return await asyncio.to_thread(_bot_approvals_list, ctx.socket_path, ctx.db_path, state)


async def _op_approvals_decide(ctx: _BotOpContext) -> dict[str, Any]:
    ticket_id = str(ctx.request.get("ticket_id") or "").strip()
    decision = str(ctx.request.get("decision") or "allow").strip()
    actor_id = str(ctx.request.get("actor_id") or "desktop-user").strip() or "desktop-user"
    if not ticket_id:
        raise _BotBridgeError("missing_ticket_id", "ticket_id is required")
    if decision not in _DECISION_MAP:
        raise _BotBridgeError(
            "invalid_decision", f"decision must be allow|always|deny, got {decision!r}"
        )
    if ctx.bot_host is not None and not ctx.explicit_socket:
        inproc_res = await ctx.bot_host.approvals_decide_in_process(
            ticket_id, decision, actor_id
        )
        if inproc_res is not None:
            return inproc_res
    return await _bot_approvals_decide(ctx.socket_path, ticket_id, decision, actor_id)


_OP_HANDLERS: dict[str, _OpHandler] = {
    "status": _op_status,
    "engine.start": _op_engine_start,
    "engine.stop": _op_engine_stop,
    "bots.list": _op_bots_list,
    "bots.save": _op_bots_save,
    "bots.delete": _op_bots_delete,
    "bots.toggle": _op_bots_toggle,
    "secrets.set": _op_secrets_set,
    "import.scan_directory": _op_import_scan_directory,
    "import.apply": _op_import_apply,
    "room.send": _op_room_send,
    "room.history": _op_room_history,
    "triggers.list": _op_triggers_list,
    "triggers.run_now": _op_triggers_run_now,
    "sessions.list": _op_sessions_list,
    "sessions.read": _op_sessions_read,
    "approvals.list": _op_approvals_list,
    "approvals.decide": _op_approvals_decide,
}


async def _bot_payload(
    request: dict[str, Any], op: str, *, bot_host: Any = None
) -> dict[str, Any]:
    handler = _OP_HANDLERS.get(op)
    if handler is None:
        raise _BotBridgeError("unknown_op", f"unknown bot op {op!r}")
    explicit_db = request.get("db")
    explicit_socket = request.get("socket")
    default_db = bot_host.db_path if bot_host is not None else _default_db_path()
    default_socket = bot_host.socket_path if bot_host is not None else _default_socket_path()
    ctx = _BotOpContext(
        request=request,
        op=op,
        bot_host=bot_host,
        explicit_db=explicit_db,
        explicit_socket=explicit_socket,
        db_path=Path(str(explicit_db or default_db)).expanduser(),
        socket_path=Path(str(explicit_socket or default_socket)).expanduser(),
    )
    return await handler(ctx)


def _bot_status(socket_path: Path) -> dict[str, Any]:
    client = LocalControlPlaneClient(socket_path=socket_path, timeout_sec=1.5)
    try:
        st = asyncio.run(client.status())
        return {"running": bool(st.get("running", True)), **st}
    except (OSError, TimeoutError, ValueError):
        return {"running": False, "source": "offline"}


def _open_store(db_path: Path) -> BotStore | None:
    if not db_path.is_file():
        return None
    return BotStore(db_path)


def _bot_sessions_list(db_path: Path) -> dict[str, Any]:
    store = _open_store(db_path)
    if store is None:
        return {"sessions": []}
    try:
        routes = store.list_session_routes(limit=100)
    finally:
        store.close()
    return {
        "sessions": [
            {
                "session_key": r.session_key,
                "tenant_id": r.tenant_id,
                "project_id": r.project_id,
                "bot_id": r.bot_id,
                "channel_id": r.channel_id,
                "chat_id": r.chat_id,
                "thread_id": r.thread_id,
                "session_path": r.session_path,
                "updated_at": r.updated_at.isoformat(),
            }
            for r in routes
        ]
    }


def _bot_sessions_read(db_path: Path, session_key: str, limit: Any) -> dict[str, Any]:
    if not session_key:
        raise _BotBridgeError("missing_session_key", "session_key is required")
    store = _open_store(db_path)
    if store is None:
        raise _BotBridgeError("session_not_found", f"no bot store at {db_path}")
    try:
        route = store.get_session_route(session_key)
    finally:
        store.close()
    if route is None:
        raise _BotBridgeError("session_not_found", f"unknown session {session_key!r}")
    path = Path(route.session_path).expanduser()
    if not path.is_file():
        return {
            "session_key": session_key,
            "bot_id": route.bot_id,
            "session_path": str(path),
            "read_only": True,
            "transcript": [],
            "total": 0,
        }
    from zenagent.cli.rpc.ops_session import disk_transcript

    page_size = int(limit) if isinstance(limit, int) and limit > 0 else None
    data = disk_transcript(path, limit=page_size, before=None)
    return {
        "session_key": session_key,
        "bot_id": route.bot_id,
        "channel_id": route.channel_id,
        "chat_id": route.chat_id,
        "session_path": str(path),
        "updated_at": route.updated_at.isoformat(),
        "read_only": True,
        **data,
    }


def _bot_approvals_list(socket_path: Path, db_path: Path, state: str) -> dict[str, Any]:
    allowed_states = (
        "pending",
        "approved",
        "approved_session",
        "denied",
        "expired",
        "orphaned",
    )
    state_arg = state if state in allowed_states else None
    client = LocalControlPlaneClient(socket_path=socket_path, timeout_sec=1.5)
    try:
        tickets = asyncio.run(client.list_tickets(state=state_arg, limit=100))  # type: ignore[arg-type]
        return {"tickets": tickets, "source": "control_plane"}
    except (OSError, TimeoutError, ValueError):
        pass
    store = _open_store(db_path)
    if store is None:
        return {"tickets": [], "source": "offline"}
    try:
        rows = store.list_tickets(
            state=state_arg, limit=100  # type: ignore[arg-type]
        )
    finally:
        store.close()
    return {
        "tickets": [
            {
                "ticket_id": t.ticket_id,
                "trace_id": t.trace_id,
                "session_key": t.session_key,
                "bot_id": t.bot_id,
                "request_id": t.request_id,
                "tool_name": t.tool_name,
                "args_preview": t.args_preview,
                "risk_level": t.risk_level,
                "card_message_id": t.card_message_id,
                "state": t.state,
                "expires_at": t.expires_at.isoformat(),
                "decided_by": t.decided_by,
                "decided_at": t.decided_at.isoformat() if t.decided_at else None,
                "created_at": t.created_at.isoformat(),
            }
            for t in rows
        ],
        "source": "sqlite",
    }


async def _bot_approvals_decide(
    socket_path: Path, ticket_id: str, decision: str, actor_id: str
) -> dict[str, Any]:
    if not ticket_id:
        raise _BotBridgeError("missing_ticket_id", "ticket_id is required")
    mapped = _DECISION_MAP.get(decision)
    if mapped is None:
        raise _BotBridgeError(
            "invalid_decision", f"decision must be allow|always|deny, got {decision!r}"
        )
    if not socket_path.exists():
        raise _BotBridgeError(
            "gateway_offline",
            f"zen bot up is not running (no control socket at {socket_path})",
        )
    client = LocalControlPlaneClient(socket_path=socket_path, timeout_sec=5.0)
    try:
        status, data = await client.approve(ticket_id, decision=mapped, actor_id=actor_id)  # type: ignore[arg-type]
    except (OSError, TimeoutError, ValueError) as exc:
        raise _BotBridgeError(
            "gateway_offline", f"zen bot up control plane unreachable: {exc}"
        ) from exc
    return {"status_code": status, "result": data, "ok": status == 200 and bool(data.get("ok"))}


class _BotBridgeError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
