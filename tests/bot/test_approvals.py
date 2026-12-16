"""Unit tests for ``zenagent.bot.approvals`` (ApprovalService & LocalControlPlane)."""

from __future__ import annotations

import asyncio
import tempfile
import uuid
from pathlib import Path

import pytest

from zenagent.bot.approvals import (
    ApprovalService,
    LocalControlPlane,
    LocalControlPlaneClient,
)
from zenagent.bot.protocol import (
    ChannelCapabilities,
    ChannelHealth,
    DeliveryReceipt,
    DeliveryTarget,
    ExternalSender,
    InteractionCallback,
    OutboundEnvelope,
)
from zenagent.bot.spec import load_bot_spec_dict
from zenagent.bot.store import BotStore


class _RecordingAdapter:
    def __init__(self, account_id: str = "feishu-ops") -> None:
        self.channel_type = "feishu"
        self.account_id = account_id
        self.capabilities = ChannelCapabilities(supports_interactive_cards=True)
        self.sent: list[OutboundEnvelope] = []
        self._seq = 0

    async def start(self, on_message, on_interaction) -> None:
        return None

    async def send(self, envelope: OutboundEnvelope) -> DeliveryReceipt:
        self.sent.append(envelope)
        self._seq += 1
        return DeliveryReceipt(
            status="ok",
            message_id=envelope.target_message_id or f"card_{self._seq}",
        )

    async def health(self) -> ChannelHealth:
        return ChannelHealth(status="healthy")

    async def stop(self) -> None:
        return None


def _bot_spec():
    return load_bot_spec_dict(
        {
            "apiVersion": "zenbot/v1",
            "kind": "BotSpec",
            "metadata": {"id": "ops-bot", "name": "OpsBot"},
            "channels": [{"id": "feishu-ops", "type": "feishu"}],
            "interaction": {
                "approval": {
                    "mode": "ask",
                    "timeout_sec": 30,
                    "approver_roles": ["admin"],
                    "approver_users": ["u_admin"],
                }
            },
        }
    )


@pytest.mark.asyncio
async def test_approval_admin_allow_non_admin_denied_and_replay_rejected():
    store = BotStore(":memory:")
    adapter = _RecordingAdapter()
    roles_map = {"u_admin": ["admin"], "u_guest": ["member"]}
    service = ApprovalService(
        store,
        adapter_resolver=lambda cid: adapter if cid == "feishu-ops" else None,
        role_resolver=lambda _cid, uid: roles_map.get(uid, []),
    )
    spec = _bot_spec()
    target = DeliveryTarget(channel_id="feishu-ops", chat_id="oc_1")

    task = asyncio.create_task(
        service.request_approval(
            bot_spec=spec,
            session_key="t:p:ops-bot:feishu-ops:chat:oc_1",
            trace_id="trace-1",
            target=target,
            tool_name="bash",
            arguments={"command": "rm -rf build/"},
        )
    )
    await asyncio.sleep(0.02)

    tickets = store.list_tickets(state="pending")
    assert len(tickets) == 1
    ticket = tickets[0]
    assert len(adapter.sent) == 1
    assert adapter.sent[0].card is not None
    assert len(adapter.sent[0].card.actions) == 3

    # Non-admin click -> rejected, ticket remains pending
    res_guest = await service.handle_interaction(
        InteractionCallback(
            callback_id="cb-1",
            channel_type="feishu",
            account_id="feishu-ops",
            chat_id="oc_1",
            message_id="card_1",
            actor=ExternalSender(platform_uid="u_guest", display_name="Guest"),
            action_type="approval.allow",
            ticket_id=ticket.ticket_id,
            nonce=ticket.nonce,
        )
    )
    assert not res_guest.ok and res_guest.reason == "unauthorized"
    assert store.get_ticket(ticket.ticket_id).state == "pending"  # type: ignore[union-attr]
    assert not task.done()

    # Wrong nonce -> rejected
    res_bad_nonce = await service.handle_interaction(
        InteractionCallback(
            callback_id="cb-2",
            channel_type="feishu",
            account_id="feishu-ops",
            chat_id="oc_1",
            message_id="card_1",
            actor=ExternalSender(platform_uid="u_admin", display_name="Admin"),
            action_type="approval.allow",
            ticket_id=ticket.ticket_id,
            nonce="wrong-nonce",
        )
    )
    assert not res_bad_nonce.ok and res_bad_nonce.reason == "invalid_nonce"

    # Admin approves for session -> wakes Future with "always" & updates card removing buttons
    res_ok = await service.handle_interaction(
        InteractionCallback(
            callback_id="cb-3",
            channel_type="feishu",
            account_id="feishu-ops",
            chat_id="oc_1",
            message_id="card_1",
            actor=ExternalSender(platform_uid="u_admin", display_name="Admin"),
            action_type="approval.always",
            ticket_id=ticket.ticket_id,
            nonce=ticket.nonce,
        )
    )
    assert res_ok.ok
    decision = await asyncio.wait_for(task, timeout=1.0)
    assert decision == "always"
    assert len(adapter.sent) == 2
    assert adapter.sent[1].mode == "update"
    assert adapter.sent[1].card is not None and adapter.sent[1].card.actions == []

    # Replay click -> rejected as already_decided
    res_replay = await service.handle_interaction(
        InteractionCallback(
            callback_id="cb-4",
            channel_type="feishu",
            account_id="feishu-ops",
            chat_id="oc_1",
            message_id="card_1",
            actor=ExternalSender(platform_uid="u_admin", display_name="Admin"),
            action_type="approval.deny",
            ticket_id=ticket.ticket_id,
            nonce=ticket.nonce,
        )
    )
    assert not res_replay.ok and res_replay.reason == "already_decided"
    store.close()


@pytest.mark.asyncio
async def test_approval_timeout_and_orphan_recovery():
    store = BotStore(":memory:")
    adapter = _RecordingAdapter()
    service = ApprovalService(
        store,
        adapter_resolver=lambda _cid: adapter,
    )
    spec = _bot_spec()
    target = DeliveryTarget(channel_id="feishu-ops", chat_id="oc_1")

    # Timeout -> auto deny + card updated
    decision = await service.request_approval(
        bot_spec=spec,
        session_key="sk-1",
        trace_id="tr-timeout",
        target=target,
        tool_name="write_file",
        arguments={"path": "a.txt"},
        timeout_sec=0.05,
    )
    assert decision == "deny"
    expired = store.list_tickets(state="expired")
    assert len(expired) == 1
    assert any(env.mode == "update" and env.card and env.card.status_badge == "expired" for env in adapter.sent)

    # Simulate leftover pending ticket before restart
    orphan_ticket = store.create_ticket(
        trace_id="tr-restart",
        session_key="sk-2",
        bot_id="ops-bot",
        request_id="req-old",
        tool_name="bash",
        args_preview="{}",
        risk_level="destructive",
        allowed_approvers={"roles": ["admin"]},
        channel_target=target.to_dict(),
        card_message_id="card_old",
    )
    recovered = await service.recover_orphaned_tickets()
    assert [t.ticket_id for t in recovered] == [orphan_ticket.ticket_id]
    assert store.get_ticket(orphan_ticket.ticket_id).state == "orphaned"  # type: ignore[union-attr]
    assert adapter.sent[-1].mode == "update"
    assert adapter.sent[-1].target_message_id == "card_old"
    assert adapter.sent[-1].card is not None
    assert adapter.sent[-1].card.status_badge == "orphaned"
    store.close()


@pytest.mark.asyncio
async def test_local_control_plane_unix_socket_wakes_future(tmp_path: Path):
    store = BotStore(tmp_path / "bot.db")
    adapter = _RecordingAdapter()
    service = ApprovalService(store, adapter_resolver=lambda _cid: adapter)
    sock_path = Path(tempfile.gettempdir()) / f"zb-{uuid.uuid4().hex[:8]}.sock"
    plane = LocalControlPlane(
        service,
        socket_path=sock_path,
        status_provider=lambda: {"running": True, "bots": ["ops-bot"]},
    )
    await plane.start()
    client = LocalControlPlaneClient(socket_path=sock_path)

    try:
        st = await client.status()
        assert st["running"] is True
        assert st["bots"] == ["ops-bot"]

        # Start pending approval in gateway
        wait_task = asyncio.create_task(
            service.request_approval(
                bot_spec=_bot_spec(),
                session_key="sk-cp",
                trace_id="tr-cp",
                target=DeliveryTarget(channel_id="feishu-ops", chat_id="oc_1"),
                tool_name="bash",
                arguments={"command": "deploy"},
            )
        )
        await asyncio.sleep(0.02)

        pending = await client.list_tickets(state="pending")
        assert len(pending) == 1
        tid = pending[0]["ticket_id"]

        # Approve over Unix socket -> wakes Future immediately
        code, resp = await client.approve(tid, decision="approved", actor_id="cli-admin")
        assert code == 200 and resp["ok"] is True

        decision = await asyncio.wait_for(wait_task, timeout=1.0)
        assert decision == "allow"

        logs = await client.logs(trace_id="tr-cp")
        assert any(entry["event_type"] == "approval.decided" for entry in logs)
    finally:
        await plane.stop()
        store.close()


@pytest.mark.asyncio
async def test_local_control_plane_loopback_http_bearer_and_sqlite_poller(tmp_path: Path):
    store = BotStore(tmp_path / "bot.db")
    service = ApprovalService(store, poll_interval_sec=0.05)
    plane = LocalControlPlane(service, socket_path=None, tcp_host="127.0.0.1", tcp_port=0)
    await plane.start()
    assert plane.tcp_port is not None and plane.bearer_token is not None

    bad_client = LocalControlPlaneClient(
        socket_path=None,
        tcp_host="127.0.0.1",
        tcp_port=plane.tcp_port,
        bearer_token="wrong",
    )
    good_client = LocalControlPlaneClient(
        socket_path=None,
        tcp_host="127.0.0.1",
        tcp_port=plane.tcp_port,
        bearer_token=plane.bearer_token,
    )
    try:
        code, _ = await bad_client.request("GET", "/status")
        assert code == 401
        code2, data = await good_client.request("GET", "/status")
        assert code2 == 200 and data["ok"] is True

        # SQLite fallback poller wakes Future when SQLite is updated directly
        wait_task = asyncio.create_task(
            service.request_approval(
                bot_spec=_bot_spec(),
                session_key="sk-poll",
                trace_id="tr-poll",
                target=DeliveryTarget(channel_id="feishu-ops", chat_id="oc_1"),
                tool_name="write_file",
                arguments={"path": "x.py"},
            )
        )
        await asyncio.sleep(0.02)
        t = store.list_tickets(state="pending")[0]
        res = store.decide_ticket(t.ticket_id, t.nonce, "u_admin", ["admin"], "approved")
        assert res.ok
        woken = await service.poll_once()
        assert woken == 1
        assert await asyncio.wait_for(wait_task, timeout=1.0) == "allow"
    finally:
        await plane.stop()
        store.close()
