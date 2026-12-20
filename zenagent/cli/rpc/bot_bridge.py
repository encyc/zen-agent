"""Host-level ``bot`` RPC ops: local Bot Gateway status, sessions, approvals.

Implements design spec §4.2. Every op is read-only except ``approvals.decide``
and none of them constructs a ``Runtime``: the data lives in the Bot Gateway's
SQLite store and its local control plane Unix socket.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from zenagent.bot.approvals import DEFAULT_CONTROL_SOCKET, LocalControlPlaneClient
from zenagent.bot.store import BotStore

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


async def bot_dispatch(host: Any, request: dict[str, Any], request_id: Any) -> None:
    """Answer one ``kind == "bot"`` request; the host supplies ``_send``.

    A free function rather than a mixin so ``RpcHost``'s class complexity does
    not grow with the bot bridge's branches.
    """
    op = str(request.get("op") or "")
    bot_host = getattr(host, "_bot_host", None)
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

# -- the work ---------------------------------------------------------------


def _require_bot_host(bot_host: Any, op: str) -> Any:
    if bot_host is None:
        raise _BotBridgeError(
            "bot_host_unavailable",
            f"op {op!r} requires an active InProcessBotHost",
        )
    return bot_host


async def _bot_payload(
    request: dict[str, Any], op: str, *, bot_host: Any = None
) -> dict[str, Any]:
    explicit_db = request.get("db")
    explicit_socket = request.get("socket")
    default_db = bot_host.db_path if bot_host is not None else _default_db_path()
    default_socket = bot_host.socket_path if bot_host is not None else _default_socket_path()
    db_path = Path(str(explicit_db or default_db)).expanduser()
    socket_path = Path(str(explicit_socket or default_socket)).expanduser()

    if op == "status":
        if bot_host is not None and not explicit_socket:
            return bot_host.status_dict()
        return await asyncio.to_thread(_bot_status, socket_path)
    if op == "engine.start":
        return await _require_bot_host(bot_host, op).start()
    if op == "engine.stop":
        grace = request.get("grace_sec")
        grace_sec = float(grace) if isinstance(grace, (int, float)) else 10.0
        return await _require_bot_host(bot_host, op).stop(grace_sec=grace_sec)
    if op == "bots.list":
        return await asyncio.to_thread(_require_bot_host(bot_host, op).bots_list)
    if op == "bots.save":
        spec_dict = request.get("spec")
        if not isinstance(spec_dict, dict):
            raise _BotBridgeError("invalid_spec", "spec object is required")
        return await asyncio.to_thread(_require_bot_host(bot_host, op).bots_save, spec_dict)
    if op == "bots.delete":
        bot_id = str(request.get("bot_id") or "").strip()
        return await asyncio.to_thread(_require_bot_host(bot_host, op).bots_delete, bot_id)
    if op == "bots.toggle":
        bot_id = str(request.get("bot_id") or "").strip()
        enabled = request.get("enabled")
        if not isinstance(enabled, bool):
            raise _BotBridgeError("invalid_enabled", "enabled boolean is required")
        return await asyncio.to_thread(
            _require_bot_host(bot_host, op).bots_toggle, bot_id, enabled
        )
    if op == "secrets.set":
        key = str(request.get("key") or "")
        value = request.get("value")
        if not isinstance(value, str):
            raise _BotBridgeError("invalid_secret", "value string is required")
        ref = await asyncio.to_thread(_require_bot_host(bot_host, op).set_secret, key, value)
        return {"ref": ref}
    if op == "import.scan_directory":
        directory = str(request.get("directory") or "").strip()
        if not directory:
            raise _BotBridgeError("missing_directory", "directory is required")
        use_llm = bool(request.get("use_llm", True))
        timeout_raw = request.get("timeout_sec")
        timeout_sec = float(timeout_raw) if isinstance(timeout_raw, (int, float)) else 15.0
        return await _require_bot_host(bot_host, op).import_scan_directory(
            directory, use_llm=use_llm, timeout_sec=timeout_sec
        )
    if op == "import.apply":
        drafts = request.get("drafts")
        if not isinstance(drafts, list):
            raise _BotBridgeError("invalid_drafts", "drafts list is required")
        model = str(request.get("model") or "")
        return await asyncio.to_thread(
            _require_bot_host(bot_host, op).import_apply, drafts, model=model
        )
    if op == "room.send":
        text = str(request.get("text") or "")
        raw_mentions = request.get("mentions")
        mentions = (
            [str(m) for m in raw_mentions]
            if isinstance(raw_mentions, list)
            else ()
        )
        default_bot_id = request.get("default_bot_id")
        sender_uid = str(request.get("sender_uid") or "desktop-user")
        sender_name = str(request.get("sender_name") or "You")
        trace_id = str(request.get("trace_id") or "")
        return await _require_bot_host(bot_host, op).room_send(
            text,
            mentions=mentions,
            default_bot_id=str(default_bot_id) if default_bot_id else None,
            sender_uid=sender_uid,
            sender_name=sender_name,
            trace_id=trace_id,
        )
    if op == "room.history":
        limit_raw = request.get("limit")
        limit = int(limit_raw) if isinstance(limit_raw, int) and limit_raw > 0 else 50
        before_raw = request.get("before_id")
        before_id = int(before_raw) if isinstance(before_raw, int) else None
        return await asyncio.to_thread(
            _require_bot_host(bot_host, op).room_history,
            limit=limit,
            before_id=before_id,
        )
    if op == "triggers.list":
        return await asyncio.to_thread(_require_bot_host(bot_host, op).triggers_list)
    if op == "triggers.run_now":
        bot_id = str(request.get("bot_id") or "").strip()
        trigger_id = str(request.get("trigger_id") or "").strip()
        if not bot_id or not trigger_id:
            raise _BotBridgeError("missing_trigger", "bot_id and trigger_id are required")
        return await _require_bot_host(bot_host, op).triggers_run_now(bot_id, trigger_id)
    if op == "sessions.list":
        return await asyncio.to_thread(_bot_sessions_list, db_path)
    if op == "sessions.read":
        session_key = str(request.get("session_key") or "").strip()
        return await asyncio.to_thread(
            _bot_sessions_read, db_path, session_key, request.get("limit")
        )
    if op == "approvals.list":
        state = str(request.get("state") or "pending")
        if bot_host is not None and not explicit_socket and not explicit_db:
            inproc_res = bot_host.approvals_list_in_process(state)
            if inproc_res is not None:
                return inproc_res
        return await asyncio.to_thread(_bot_approvals_list, socket_path, db_path, state)
    if op == "approvals.decide":
        ticket_id = str(request.get("ticket_id") or "").strip()
        decision = str(request.get("decision") or "allow").strip()
        actor_id = str(request.get("actor_id") or "desktop-user").strip() or "desktop-user"
        if not ticket_id:
            raise _BotBridgeError("missing_ticket_id", "ticket_id is required")
        if decision not in _DECISION_MAP:
            raise _BotBridgeError(
                "invalid_decision", f"decision must be allow|always|deny, got {decision!r}"
            )
        if bot_host is not None and not explicit_socket:
            inproc_res = await bot_host.approvals_decide_in_process(
                ticket_id, decision, actor_id
            )
            if inproc_res is not None:
                return inproc_res
        return await _bot_approvals_decide(socket_path, ticket_id, decision, actor_id)
    raise _BotBridgeError("unknown_op", f"unknown bot op {op!r}")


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
