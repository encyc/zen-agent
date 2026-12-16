"""Persistent HITL approval service and local-only control plane.

Implements design spec §§6.2 and 11.2:
- ``ApprovalService`` bridges ``BotStore`` persistent ``ApprovalTicket`` rows,
  in-memory ``ApprovalRouter`` futures, ``PermissionBroker.set_confirm``, and
  channel adapter interactive cards.
- ``LocalControlPlane`` exposes a local-only Unix Domain Socket (or loopback
  HTTP + Bearer token) control API for ``/status``, ``/tickets``, ``/approve``,
  and ``/logs``, waking in-memory futures immediately upon approval.
- Includes a 2-second SQLite polling fallback when the control plane is bypassed.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import secrets
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from zenagent.app.approval_router import ApprovalEntry, ApprovalRouter
from zenagent.bot.protocol import (
    CardButton,
    CardSection,
    ChannelAdapter,
    DeliveryTarget,
    InteractionCallback,
    OutboundEnvelope,
    RichCardIR,
)
from zenagent.bot.secrets import redact_value
from zenagent.bot.spec import BotSpec
from zenagent.bot.store import (
    ApprovalTicket,
    AuditLogEntry,
    BotStore,
    PermissionDecision,
    TicketDecision,
    TicketDecisionResult,
    TicketState,
    ticket_state_to_permission_decision,
)

logger = logging.getLogger(__name__)

DEFAULT_CONTROL_SOCKET = Path("~/.zenagent/bot/control.sock")
_ACTION_TO_DECISION: dict[str, TicketDecision] = {
    "approval.allow": "approved",
    "approval.always": "approved_session",
    "approval.deny": "denied",
}
_DECISION_LABELS: dict[str, str] = {
    "approved": "已批准",
    "approved_session": "本会话已允许",
    "denied": "已拒绝",
    "expired": "已超时拒绝",
    "orphaned": "进程已重启，请重新触发",
}


def _preview_args(arguments: Mapping[str, Any], *, max_chars: int = 240) -> str:
    try:
        sanitized = redact_value(dict(arguments), ())
        safe = json.dumps(sanitized, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        safe = str(arguments)
    if len(safe) > max_chars:
        return safe[: max_chars - 3] + "..."
    return safe


def _build_pending_card(ticket: ApprovalTicket) -> RichCardIR:
    payload_base = {"ticket_id": ticket.ticket_id, "nonce": ticket.nonce}
    return RichCardIR(
        title=f"工具执行审批 · {ticket.tool_name}",
        status_badge="pending",
        sections=[
            CardSection(
                kind="fields",
                fields=[
                    ("Ticket", ticket.ticket_id),
                    ("工具", ticket.tool_name),
                    ("风险等级", ticket.risk_level),
                    ("参数摘要", ticket.args_preview or "{}"),
                ],
            )
        ],
        actions=[
            CardButton(
                action_id="approval.allow",
                label="批准",
                style="primary",
                payload=dict(payload_base),
            ),
            CardButton(
                action_id="approval.always",
                label="本会话允许",
                style="default",
                payload=dict(payload_base),
            ),
            CardButton(
                action_id="approval.deny",
                label="拒绝",
                style="danger",
                payload=dict(payload_base),
            ),
        ],
        trace_id=ticket.trace_id,
    )


def _build_resolved_card(ticket: ApprovalTicket) -> RichCardIR:
    label = _DECISION_LABELS.get(ticket.state, ticket.state)
    actor_note = f"（操作人: {ticket.decided_by}）" if ticket.decided_by else ""
    return RichCardIR(
        title=f"工具执行审批 · {ticket.tool_name}",
        status_badge=ticket.state,
        sections=[
            CardSection(
                kind="fields",
                fields=[
                    ("Ticket", ticket.ticket_id),
                    ("工具", ticket.tool_name),
                    ("结果", f"{label}{actor_note}"),
                ],
            )
        ],
        actions=[],
        trace_id=ticket.trace_id,
    )


def _ticket_to_dict(ticket: ApprovalTicket) -> dict[str, Any]:
    return {
        "ticket_id": ticket.ticket_id,
        "trace_id": ticket.trace_id,
        "session_key": ticket.session_key,
        "bot_id": ticket.bot_id,
        "request_id": ticket.request_id,
        "tool_name": ticket.tool_name,
        "args_preview": ticket.args_preview,
        "risk_level": ticket.risk_level,
        "allowed_approvers": ticket.allowed_approvers,
        "channel_target": ticket.channel_target,
        "card_message_id": ticket.card_message_id,
        "state": ticket.state,
        "expires_at": ticket.expires_at.isoformat(),
        "decided_by": ticket.decided_by,
        "decided_at": ticket.decided_at.isoformat() if ticket.decided_at else None,
        "created_at": ticket.created_at.isoformat(),
    }


def _audit_to_dict(entry: AuditLogEntry) -> dict[str, Any]:
    return {
        "id": entry.id,
        "trace_id": entry.trace_id,
        "session_key": entry.session_key,
        "bot_id": entry.bot_id,
        "event_type": entry.event_type,
        "summary": entry.summary,
        "detail": entry.detail,
        "created_at": entry.created_at.isoformat(),
    }


# ----------------------------------------------------------- ApprovalService


class ApprovalService:
    """Bridge persistent SQLite ``ApprovalTicket`` state with in-memory ``ApprovalRouter``."""

    def __init__(
        self,
        store: BotStore,
        *,
        approval_router: ApprovalRouter | None = None,
        adapter_resolver: Callable[[str], ChannelAdapter | None] | None = None,
        role_resolver: Callable[[str, str], Sequence[str]] | None = None,
        poll_interval_sec: float = 2.0,
        default_timeout_sec: int = 600,
    ) -> None:
        self._store = store
        self._router = approval_router or ApprovalRouter()
        self._adapter_resolver = adapter_resolver
        self._role_resolver = role_resolver
        self._poll_interval_sec = max(0.05, poll_interval_sec)
        self._default_timeout_sec = max(1, default_timeout_sec)
        self._active_tickets: dict[str, str] = {}  # ticket_id -> request_id
        self._poller_task: asyncio.Task[None] | None = None

    @property
    def store(self) -> BotStore:
        return self._store

    @property
    def router(self) -> ApprovalRouter:
        return self._router

    def set_adapter_resolver(
        self, resolver: Callable[[str], ChannelAdapter | None] | None
    ) -> None:
        self._adapter_resolver = resolver

    def make_confirm_callback(
        self,
        *,
        bot_spec: BotSpec,
        session_key: str,
        trace_id: str,
        target: DeliveryTarget,
        on_waiting: Callable[[str], Awaitable[Any]] | None = None,
    ) -> Callable[[str, dict[str, Any], Any], Awaitable[PermissionDecision]]:
        """Build an async callback compatible with ``PermissionBroker.set_confirm``."""

        async def _confirm(
            tool_name: str, arguments: dict[str, Any], verdict: Any
        ) -> PermissionDecision:
            return await self.request_approval(
                bot_spec=bot_spec,
                session_key=session_key,
                trace_id=trace_id,
                target=target,
                tool_name=tool_name,
                arguments=arguments,
                verdict=verdict,
                on_waiting=on_waiting,
            )

        return _confirm

    async def request_approval(
        self,
        *,
        bot_spec: BotSpec,
        session_key: str,
        trace_id: str,
        target: DeliveryTarget,
        tool_name: str,
        arguments: Mapping[str, Any],
        verdict: Any = None,
        timeout_sec: float | None = None,
        on_waiting: Callable[[str], Awaitable[Any]] | None = None,
    ) -> PermissionDecision:
        """Create a persistent ticket, send IM approval card, and await decision."""
        effective_timeout = (
            timeout_sec
            if timeout_sec is not None
            else float(bot_spec.interaction.approval.timeout_sec or self._default_timeout_sec)
        )
        request_id = f"apr_{uuid.uuid4().hex[:16]}"
        allowed_approvers = {
            "users": list(bot_spec.interaction.approval.approver_users),
            "roles": list(bot_spec.interaction.approval.approver_roles),
        }
        risk_level = str(
            getattr(verdict, "risk", None) or getattr(verdict, "kind", None) or "confirm"
        )
        ticket = self._store.create_ticket(
            trace_id=trace_id,
            session_key=session_key,
            bot_id=bot_spec.metadata.id,
            request_id=request_id,
            tool_name=tool_name,
            args_preview=_preview_args(arguments),
            risk_level=risk_level,
            allowed_approvers=allowed_approvers,
            channel_target=target.to_dict(),
            ttl_sec=max(1, int(effective_timeout)),
        )
        loop = asyncio.get_running_loop()
        future: asyncio.Future[str] = loop.create_future()
        self._router.register(
            ApprovalEntry(
                request_id=request_id,
                project=bot_spec.metadata.project_id,
                agent_id=bot_spec.metadata.id,
                run_id=trace_id,
                future=future,
            )
        )
        self._active_tickets[ticket.ticket_id] = request_id
        self._store.append_audit_log(
            trace_id=trace_id,
            session_key=session_key,
            bot_id=bot_spec.metadata.id,
            event_type="approval.requested",
            summary=f"approval requested for {tool_name}",
            detail={"ticket_id": ticket.ticket_id, "risk_level": risk_level},
        )

        if on_waiting is not None:
            try:
                await on_waiting(tool_name)
            except Exception:
                logger.debug("on_waiting hook failed for %s", tool_name, exc_info=True)

        await self._send_ticket_card(ticket, target)

        try:
            decision_raw = await asyncio.wait_for(future, timeout=effective_timeout)
            return self._normalize_decision(decision_raw)
        except TimeoutError:
            await self._expire_single_ticket(ticket.ticket_id)
            return "deny"
        finally:
            self._active_tickets.pop(ticket.ticket_id, None)
            self._router.forget(request_id)

    async def handle_interaction(
        self,
        callback: InteractionCallback,
        *,
        actor_roles: Sequence[str] | None = None,
    ) -> TicketDecisionResult:
        """Process an IM approval button callback with strict nonce/ACL/CAS checks."""
        new_state = _ACTION_TO_DECISION.get(callback.action_type)
        if new_state is None:
            return TicketDecisionResult(ok=False, reason="invalid_state")

        ticket_id = callback.ticket_id or str(callback.payload.get("ticket_id", ""))
        nonce = callback.nonce or str(callback.payload.get("nonce", ""))
        roles = self._resolve_roles(callback.account_id, callback.actor.platform_uid, actor_roles)

        result = self._store.decide_ticket(
            ticket_id,
            nonce,
            callback.actor.platform_uid,
            roles,
            new_state,
        )
        if not result.ok:
            if result.ticket is not None:
                self._store.append_audit_log(
                    trace_id=result.ticket.trace_id,
                    session_key=result.ticket.session_key,
                    bot_id=result.ticket.bot_id,
                    event_type="approval.rejected",
                    summary=f"approval callback rejected: {result.reason}",
                    detail={
                        "ticket_id": ticket_id,
                        "actor": callback.actor.platform_uid,
                        "reason": result.reason,
                    },
                )
                if result.reason == "expired":
                    await self._update_resolved_card(result.ticket)
                    self._wake_ticket(result.ticket)
            return result

        assert result.ticket is not None
        await self._on_ticket_decided(result.ticket, source="im")
        return result

    async def resolve_from_control_plane(
        self,
        ticket_id: str,
        decision: TicketDecision,
        *,
        actor_id: str = "local-cli",
        actor_roles: Sequence[str] | None = None,
        bypass_nonce: bool = True,
        nonce: str = "",
        trust_local_admin: bool = True,
    ) -> TicketDecisionResult:
        """Resolve a ticket via the local control plane and immediately wake its Future."""
        existing = self._store.get_ticket(ticket_id)
        if existing is None:
            return TicketDecisionResult(ok=False, reason="not_found")
        effective_nonce = existing.nonce if bypass_nonce else nonce
        roles: list[str] = list(actor_roles) if actor_roles is not None else ["admin", "oncall"]
        if trust_local_admin and actor_roles is None:
            roles.extend(existing.allowed_approvers.get("roles", ()))
        result = self._store.decide_ticket(
            ticket_id,
            effective_nonce,
            actor_id,
            roles,
            decision,
        )
        if not result.ok:
            if result.reason == "expired" and result.ticket is not None:
                await self._update_resolved_card(result.ticket)
                self._wake_ticket(result.ticket)
            return result
        assert result.ticket is not None
        await self._on_ticket_decided(result.ticket, source="control_plane")
        return result

    async def recover_orphaned_tickets(self) -> list[ApprovalTicket]:
        """Mark leftover ``pending`` tickets as ``orphaned`` on startup and update cards."""
        orphaned = self._store.mark_pending_as_orphaned()
        for ticket in orphaned:
            self._store.append_audit_log(
                trace_id=ticket.trace_id,
                session_key=ticket.session_key,
                bot_id=ticket.bot_id,
                event_type="approval.orphaned",
                summary=f"ticket {ticket.ticket_id} marked orphaned after restart",
                detail={"ticket_id": ticket.ticket_id},
            )
            await self._update_resolved_card(ticket)
        return orphaned

    async def poll_once(self) -> int:
        """SQLite fallback poll: wake any active ticket already decided externally."""
        now = datetime.now(UTC)
        woken = 0
        for ticket_id in list(self._active_tickets):
            ticket = self._store.get_ticket(ticket_id)
            if ticket is None:
                continue
            if ticket.state != "pending":
                if self._wake_ticket(ticket):
                    woken += 1
                await self._update_resolved_card(ticket)
            elif ticket.expires_at <= now:
                await self._expire_single_ticket(ticket_id)
                woken += 1
        return woken

    def start_poller(self) -> None:
        """Start the low-frequency SQLite fallback polling task."""
        if self._poller_task is not None and not self._poller_task.done():
            return
        self._poller_task = asyncio.create_task(self._poll_loop(), name="bot-approval-poller")

    async def stop_poller(self) -> None:
        """Stop the SQLite fallback polling task and deny any remaining in-memory futures."""
        task = self._poller_task
        self._poller_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._router.clear()
        self._active_tickets.clear()

    async def _poll_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self._poll_interval_sec)
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("approval fallback poller iteration failed", exc_info=True)

    async def _on_ticket_decided(self, ticket: ApprovalTicket, *, source: str) -> None:
        self._store.append_audit_log(
            trace_id=ticket.trace_id,
            session_key=ticket.session_key,
            bot_id=ticket.bot_id,
            event_type="approval.decided",
            summary=f"ticket {ticket.ticket_id} -> {ticket.state} via {source}",
            detail={
                "ticket_id": ticket.ticket_id,
                "state": ticket.state,
                "decided_by": ticket.decided_by,
                "source": source,
            },
        )
        await self._update_resolved_card(ticket)
        self._wake_ticket(ticket)

    def _wake_ticket(self, ticket: ApprovalTicket) -> bool:
        request_id = self._active_tickets.get(ticket.ticket_id) or ticket.request_id
        decision = ticket_state_to_permission_decision(ticket.state)
        return self._router.resolve(request_id, decision)

    async def _expire_single_ticket(self, ticket_id: str) -> None:
        expired_list = self._store.expire_pending_tickets()
        target_ticket = next((t for t in expired_list if t.ticket_id == ticket_id), None)
        if target_ticket is None:
            # Force-expire when wall-clock timeout fired slightly ahead of expires_at
            far_future = datetime(2099, 1, 1, tzinfo=UTC)
            current = self._store.get_ticket(ticket_id)
            if current is not None and current.state == "pending":
                expired_list = self._store.expire_pending_tickets(now=far_future)
                target_ticket = next((t for t in expired_list if t.ticket_id == ticket_id), None)
        if target_ticket is not None:
            self._store.append_audit_log(
                trace_id=target_ticket.trace_id,
                session_key=target_ticket.session_key,
                bot_id=target_ticket.bot_id,
                event_type="approval.expired",
                summary=f"ticket {target_ticket.ticket_id} expired",
                detail={"ticket_id": target_ticket.ticket_id},
            )
            await self._update_resolved_card(target_ticket)
            self._wake_ticket(target_ticket)

    async def _send_ticket_card(self, ticket: ApprovalTicket, target: DeliveryTarget) -> None:
        adapter = self._resolve_adapter(target.channel_id)
        if adapter is None:
            return
        card = _build_pending_card(ticket)
        envelope = OutboundEnvelope(
            target=target,
            mode="send",
            text=card.to_markdown(),
            card=card,
            idempotency_key=f"approval:{ticket.ticket_id}:ask",
        )
        try:
            receipt = await adapter.send(envelope)
        except Exception:
            logger.warning("failed to send approval card for %s", ticket.ticket_id, exc_info=True)
            return
        if receipt.ok and receipt.message_id:
            self._store.set_ticket_card_message_id(ticket.ticket_id, receipt.message_id)

    async def _update_resolved_card(self, ticket: ApprovalTicket) -> None:
        if not ticket.card_message_id:
            return
        target_data = ticket.channel_target
        if not target_data or "channel_id" not in target_data:
            return
        target = DeliveryTarget.from_dict(target_data)
        adapter = self._resolve_adapter(target.channel_id)
        if adapter is None:
            return
        card = _build_resolved_card(ticket)
        envelope = OutboundEnvelope(
            target=target,
            mode="update",
            target_message_id=ticket.card_message_id,
            text=card.to_markdown(),
            card=card,
            idempotency_key=f"approval:{ticket.ticket_id}:{ticket.state}",
        )
        try:
            await adapter.send(envelope)
        except Exception:
            logger.warning(
                "failed to update approval card %s for %s",
                ticket.card_message_id,
                ticket.ticket_id,
                exc_info=True,
            )

    def _resolve_adapter(self, channel_id: str) -> ChannelAdapter | None:
        if self._adapter_resolver is None:
            return None
        return self._adapter_resolver(channel_id)

    def _resolve_roles(
        self,
        channel_id: str,
        platform_uid: str,
        explicit_roles: Sequence[str] | None,
    ) -> list[str]:
        if explicit_roles is not None:
            return [str(r) for r in explicit_roles]
        if self._role_resolver is not None:
            return [str(r) for r in self._role_resolver(channel_id, platform_uid)]
        return []

    @staticmethod
    def _normalize_decision(raw: str) -> PermissionDecision:
        if raw == "allow":
            return "allow"
        if raw == "always":
            return "always"
        return "deny"


# -------------------------------------------------------- LocalControlPlane


async def _read_http_request(
    reader: asyncio.StreamReader,
) -> tuple[str, str, dict[str, str], bytes] | None:
    raw_line = await reader.readline()
    if not raw_line:
        return None
    parts = raw_line.decode("latin-1").strip().split(" ", 2)
    if len(parts) < 2:
        return None
    method, target = parts[0].upper(), parts[1]
    headers: dict[str, str] = {}
    while True:
        line = await reader.readline()
        if not line or line in (b"\r\n", b"\n"):
            break
        decoded = line.decode("latin-1").strip()
        if ":" in decoded:
            k, v = decoded.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    length = int(headers.get("content-length", "0") or "0")
    body = await reader.readexactly(length) if length > 0 else b""
    return method, target, headers, body


def _format_http_response(status: int, reason: str, payload: Mapping[str, Any]) -> bytes:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    head = (
        f"HTTP/1.1 {status} {reason}\r\n"
        f"Content-Type: application/json; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("latin-1")
    return head + body


class LocalControlPlane:
    """Local-only HTTP-over-Unix-Socket (or loopback + Bearer token) control server."""

    def __init__(
        self,
        approval_service: ApprovalService,
        *,
        socket_path: Path | str | None = DEFAULT_CONTROL_SOCKET,
        tcp_host: str | None = None,
        tcp_port: int = 0,
        bearer_token: str | None = None,
        status_provider: Callable[[], Awaitable[dict[str, Any]] | dict[str, Any]] | None = None,
    ) -> None:
        self._approvals = approval_service
        self._socket_path = Path(socket_path).expanduser() if socket_path is not None else None
        self._tcp_host = tcp_host
        self._tcp_port = tcp_port
        self._bearer_token = (
            bearer_token
            if bearer_token is not None
            else (secrets.token_urlsafe(24) if tcp_host is not None else None)
        )
        self._status_provider = status_provider
        self._server: asyncio.AbstractServer | None = None
        self._bound_port: int | None = None

    @property
    def socket_path(self) -> Path | None:
        return self._socket_path

    @property
    def tcp_host(self) -> str | None:
        return self._tcp_host

    @property
    def tcp_port(self) -> int | None:
        return self._bound_port

    @property
    def bearer_token(self) -> str | None:
        return self._bearer_token

    async def start(self) -> None:
        """Start listening on the configured Unix socket or loopback TCP port."""
        if self._server is not None:
            return
        if self._tcp_host is not None:
            if self._tcp_host not in ("127.0.0.1", "localhost", "::1"):
                raise ValueError(
                    f"LocalControlPlane only allows loopback hosts, got {self._tcp_host!r}"
                )
            self._server = await asyncio.start_server(
                self._handle_client,
                host=self._tcp_host,
                port=self._tcp_port,
            )
            sockets = self._server.sockets
            if sockets:
                self._bound_port = int(sockets[0].getsockname()[1])
            return

        if self._socket_path is None:
            raise ValueError("either socket_path or tcp_host must be configured")
        self._socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self._socket_path.exists():
            self._socket_path.unlink()
        self._server = await asyncio.start_unix_server(
            self._handle_client,
            path=str(self._socket_path),
        )
        try:
            os.chmod(self._socket_path, 0o600)
        except OSError:
            pass

    async def stop(self) -> None:
        """Close the control server and clean up the Unix socket file."""
        server = self._server
        self._server = None
        self._bound_port = None
        if server is not None:
            server.close()
            await server.wait_closed()
        if self._socket_path is not None and self._socket_path.exists():
            try:
                self._socket_path.unlink()
            except OSError:
                pass

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            req = await _read_http_request(reader)
            if req is None:
                return
            method, raw_target, headers, body = req
            if not self._authorized(headers):
                writer.write(_format_http_response(401, "Unauthorized", {"error": "unauthorized"}))
                await writer.drain()
                return
            status, reason, payload = await self._dispatch(method, raw_target, body)
            writer.write(_format_http_response(status, reason, payload))
            await writer.drain()
        except Exception as exc:  # noqa: BLE001
            logger.warning("control plane request error: %s", exc)
            try:
                writer.write(_format_http_response(500, "Internal Server Error", {"error": str(exc)}))
                await writer.drain()
            except Exception:
                logger.debug("failed to write 500 response", exc_info=True)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                logger.debug("failed to close control plane writer", exc_info=True)

    def _authorized(self, headers: Mapping[str, str]) -> bool:
        if self._bearer_token is None:
            return True
        auth = headers.get("authorization", "")
        if not auth.startswith("Bearer "):
            return False
        token = auth[7:].strip()
        return hmac.compare_digest(token, self._bearer_token)

    async def _dispatch(
        self,
        method: str,
        raw_target: str,
        body: bytes,
    ) -> tuple[int, str, dict[str, Any]]:
        parsed = urlsplit(raw_target)
        path = parsed.path
        query = {k: v[0] for k, v in parse_qs(parsed.query).items() if v}

        if method == "GET" and path == "/status":
            return await self._handle_status()
        if method == "GET" and path == "/tickets":
            return self._handle_tickets(query)
        if method == "POST" and path == "/approve":
            return await self._handle_approve(body)
        if method == "GET" and path == "/logs":
            return self._handle_logs(query)
        return 404, "Not Found", {"error": f"unknown endpoint {method} {path}"}

    async def _handle_status(self) -> tuple[int, str, dict[str, Any]]:
        if self._status_provider is None:
            pending = self._approvals.store.list_tickets(state="pending")
            return 200, "OK", {"ok": True, "pending_tickets": len(pending)}
        res = self._status_provider()
        if asyncio.iscoroutine(res) or isinstance(res, Awaitable):
            data = await res
        else:
            data = res
        return 200, "OK", dict(data)

    def _handle_tickets(self, query: Mapping[str, str]) -> tuple[int, str, dict[str, Any]]:
        state_raw = query.get("state")
        state: TicketState | None = state_raw if state_raw else None  # type: ignore[assignment]
        bot_id = query.get("bot_id") or None
        limit = int(query.get("limit", "100"))
        tickets = self._approvals.store.list_tickets(state=state, bot_id=bot_id, limit=limit)
        return 200, "OK", {"tickets": [_ticket_to_dict(t) for t in tickets]}

    async def _handle_approve(self, body: bytes) -> tuple[int, str, dict[str, Any]]:
        try:
            data = json.loads(body.decode("utf-8")) if body else {}
        except json.JSONDecodeError as exc:
            return 400, "Bad Request", {"ok": False, "error": f"invalid JSON: {exc}"}

        ticket_id = str(data.get("ticket_id", "")).strip()
        decision = str(data.get("decision", "approved")).strip()
        actor_id = str(data.get("actor_id", "local-cli")).strip() or "local-cli"
        actor_roles = data.get("actor_roles")
        if not ticket_id:
            return 400, "Bad Request", {"ok": False, "error": "ticket_id is required"}
        if decision not in ("approved", "approved_session", "denied"):
            return 400, "Bad Request", {"ok": False, "error": f"invalid decision {decision!r}"}

        res = await self._approvals.resolve_from_control_plane(
            ticket_id,
            decision,  # type: ignore[arg-type]
            actor_id=actor_id,
            actor_roles=actor_roles if isinstance(actor_roles, list) else None,
            bypass_nonce=True,
        )
        if not res.ok:
            code_map = {
                "not_found": (404, "Not Found"),
                "unauthorized": (403, "Forbidden"),
                "already_decided": (409, "Conflict"),
                "expired": (410, "Gone"),
            }
            code, phrase = code_map.get(res.reason, (400, "Bad Request"))
            return code, phrase, {"ok": False, "reason": res.reason}
        return (
            200,
            "OK",
            {
                "ok": True,
                "reason": "ok",
                "ticket": _ticket_to_dict(res.ticket) if res.ticket is not None else None,
            },
        )

    def _handle_logs(self, query: Mapping[str, str]) -> tuple[int, str, dict[str, Any]]:
        entries = self._approvals.store.query_audit_logs(
            trace_id=query.get("trace_id") or None,
            bot_id=query.get("bot_id") or None,
            session_key=query.get("session_key") or None,
            event_type=query.get("event_type") or None,
            limit=int(query.get("limit", "100")),
        )
        return 200, "OK", {"logs": [_audit_to_dict(e) for e in entries]}


class LocalControlPlaneClient:
    """Async client for :class:`LocalControlPlane` (Unix socket or loopback HTTP)."""

    def __init__(
        self,
        *,
        socket_path: Path | str | None = DEFAULT_CONTROL_SOCKET,
        tcp_host: str | None = None,
        tcp_port: int | None = None,
        bearer_token: str | None = None,
        timeout_sec: float = 5.0,
    ) -> None:
        self._socket_path = Path(socket_path).expanduser() if socket_path is not None else None
        self._tcp_host = tcp_host
        self._tcp_port = tcp_port
        self._bearer_token = bearer_token
        self._timeout_sec = timeout_sec

    async def request(
        self,
        method: str,
        path: str,
        *,
        payload: Mapping[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Send one HTTP/1.1 request to the local control plane."""
        body = json.dumps(dict(payload), ensure_ascii=False).encode("utf-8") if payload else b""
        headers = [
            f"{method.upper()} {path} HTTP/1.1",
            "Host: localhost",
            "Connection: close",
        ]
        if self._bearer_token:
            headers.append(f"Authorization: Bearer {self._bearer_token}")
        if body:
            headers.append("Content-Type: application/json; charset=utf-8")
            headers.append(f"Content-Length: {len(body)}")
        raw_req = ("\r\n".join(headers) + "\r\n\r\n").encode("latin-1") + body

        if self._tcp_host is not None and self._tcp_port is not None:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self._tcp_host, self._tcp_port),
                timeout=self._timeout_sec,
            )
        elif self._socket_path is not None:
            reader, writer = await asyncio.wait_for(
                asyncio.open_unix_connection(str(self._socket_path)),
                timeout=self._timeout_sec,
            )
        else:
            raise ValueError("socket_path or (tcp_host, tcp_port) must be provided")

        try:
            writer.write(raw_req)
            await writer.drain()
            raw_resp = await asyncio.wait_for(reader.read(), timeout=self._timeout_sec)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                logger.debug("failed to close control plane client writer", exc_info=True)

        head_bytes, _, body_bytes = raw_resp.partition(b"\r\n\r\n")
        status_line = head_bytes.split(b"\r\n", 1)[0].decode("latin-1")
        status_code = int(status_line.split(" ", 2)[1])
        data = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
        return status_code, data

    async def status(self) -> dict[str, Any]:
        _, data = await self.request("GET", "/status")
        return data

    async def list_tickets(
        self,
        *,
        state: TicketState | None = None,
        bot_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        params = [f"limit={limit}"]
        if state:
            params.append(f"state={state}")
        if bot_id:
            params.append(f"bot_id={bot_id}")
        _, data = await self.request("GET", f"/tickets?{'&'.join(params)}")
        return list(data.get("tickets", []))

    async def approve(
        self,
        ticket_id: str,
        *,
        decision: TicketDecision = "approved",
        actor_id: str = "local-cli",
        actor_roles: Sequence[str] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        body: dict[str, Any] = {
            "ticket_id": ticket_id,
            "decision": decision,
            "actor_id": actor_id,
        }
        if actor_roles is not None:
            body["actor_roles"] = list(actor_roles)
        return await self.request("POST", "/approve", payload=body)

    async def logs(
        self,
        *,
        trace_id: str | None = None,
        bot_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        params = [f"limit={limit}"]
        if trace_id:
            params.append(f"trace_id={trace_id}")
        if bot_id:
            params.append(f"bot_id={bot_id}")
        _, data = await self.request("GET", f"/logs?{'&'.join(params)}")
        return list(data.get("logs", []))


__all__ = [
    "DEFAULT_CONTROL_SOCKET",
    "ApprovalService",
    "LocalControlPlane",
    "LocalControlPlaneClient",
]
