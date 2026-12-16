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
    try:
        payload = await _bot_payload(request, op)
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
    except (OSError, ValueError, KeyError, TypeError) as exc:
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


async def _bot_payload(request: dict[str, Any], op: str) -> dict[str, Any]:
    db_path = Path(str(request.get("db") or _default_db_path())).expanduser()
    socket_path = Path(str(request.get("socket") or _default_socket_path())).expanduser()

    if op == "status":
        return await asyncio.to_thread(_bot_status, socket_path)
    if op == "sessions.list":
        return await asyncio.to_thread(_bot_sessions_list, db_path)
    if op == "sessions.read":
        session_key = str(request.get("session_key") or "").strip()
        return await asyncio.to_thread(
            _bot_sessions_read, db_path, session_key, request.get("limit")
        )
    if op == "approvals.list":
        state = str(request.get("state") or "pending")
        return await asyncio.to_thread(_bot_approvals_list, socket_path, db_path, state)
    if op == "approvals.decide":
        ticket_id = str(request.get("ticket_id") or "").strip()
        decision = str(request.get("decision") or "allow").strip()
        actor_id = str(request.get("actor_id") or "desktop-user").strip() or "desktop-user"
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
