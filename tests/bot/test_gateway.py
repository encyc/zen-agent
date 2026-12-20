"""Unit tests for ``zenagent.bot.gateway.BotGateway``."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from zenagent.bot.gateway import BotGateway, BotSlot, TurnContext
from zenagent.bot.protocol import (
    ChannelCapabilities,
    ChannelHealth,
    DeliveryReceipt,
    ExternalSender,
    InboundEnvelope,
    InteractionCallback,
    OutboundEnvelope,
    TextBlock,
)
from zenagent.bot.spec import BotSpec, BotSpecWatcher, load_bot_spec_dict
from zenagent.bot.store import BotStore
from zenagent.events import AgentEvent, AssistantEvent
from zenagent.types import AssistantMessage, Usage


class _MockAdapter:
    def __init__(self, account_id: str = "mock-1", channel_type: str = "mock") -> None:
        self.channel_type = channel_type
        self.account_id = account_id
        self.capabilities = ChannelCapabilities(
            supports_streaming_card=True,
            supports_edit_message=True,
            supports_interactive_cards=True,
        )
        self.sent: list[OutboundEnvelope] = []
        self.started = False
        self.stopped = False
        self._seq = 0

    async def start(self, on_message, on_interaction) -> None:
        self.started = True

    async def send(self, envelope: OutboundEnvelope) -> DeliveryReceipt:
        self.sent.append(envelope)
        self._seq += 1
        return DeliveryReceipt(
            status="ok",
            message_id=envelope.target_message_id or f"m_{self._seq}",
        )

    async def health(self) -> ChannelHealth:
        return ChannelHealth(status="healthy")

    async def stop(self) -> None:
        self.stopped = True


def _spec(
    bot_id: str = "ops-bot",
    *,
    per_session: str = "queue",
    max_queue_depth: int = 5,
    session_scope: str = "chat",
    dm_policy: str = "open",
    group_policy: str = "all",
) -> BotSpec:
    return load_bot_spec_dict(
        {
            "apiVersion": "zenbot/v1",
            "kind": "BotSpec",
            "metadata": {"id": bot_id, "name": "OpsBot"},
            "channels": [
                {
                    "id": "mock-1",
                    "type": "mock",
                    "routing": {
                        "dm_policy": dm_policy,
                        "group_policy": group_policy,
                        "session_scope": session_scope,
                    },
                }
            ],
            "interaction": {
                "streaming": {"mode": "card_patch", "throttle_ms": 0, "min_delta_chars": 1},
                "concurrency": {"per_session": per_session, "max_queue_depth": max_queue_depth},
                "approval": {
                    "mode": "ask",
                    "timeout_sec": 10,
                    "approver_roles": ["admin"],
                    "approver_users": ["u_admin"],
                },
            },
        }
    )


def _env(
    event_id: str,
    text: str,
    *,
    chat_id: str = "c1",
    uid: str = "u_alice",
    chat_type: str = "group",
) -> InboundEnvelope:
    return InboundEnvelope(
        event_id=event_id,
        channel_type="mock",
        account_id="mock-1",
        chat_type=chat_type,  # type: ignore[arg-type]
        chat_id=chat_id,
        message_id=f"msg_{event_id}",
        sender=ExternalSender(platform_uid=uid, display_name=uid),
        content_blocks=[TextBlock(text=text)],
    )


async def _dummy_slot_factory(spec: BotSpec, session_key: str, session_path: Path) -> BotSlot:
    return BotSlot(
        key=session_key,
        root=session_path.parent,
        project_key=f"{spec.metadata.tenant_id}:{spec.metadata.project_id}",
        session_path=str(session_path),
        bot_id=spec.metadata.id,
    )


def _delta_event(text: str) -> AgentEvent:
    return AgentEvent(
        type="message_update",
        assistant_event=AssistantEvent(
            type="text_delta",
            partial=AssistantMessage(
                content=[],
                provider="mock",
                model="mock-1",
                usage=Usage(),
                stop_reason="stop",
                timestamp=0,
            ),
            delta=text,
        ),
    )


@pytest.mark.asyncio
async def test_per_session_serial_and_cross_session_parallel(tmp_path: Path):
    order: list[str] = []
    both_started = asyncio.Event()
    in_flight: set[str] = set()
    max_concurrent = 0
    release_first = asyncio.Event()

    async def runner(ctx: TurnContext) -> None:
        nonlocal max_concurrent
        tag = ctx.envelope.event_id
        order.append(f"start:{tag}")
        in_flight.add(tag)
        max_concurrent = max(max_concurrent, len(in_flight))
        if len(in_flight) >= 2:
            both_started.set()
        if tag in ("s1-a", "s2-a"):
            await asyncio.wait_for(release_first.wait(), timeout=2.0)
        await ctx.emit(_delta_event(f"reply:{tag}"))
        await ctx.emit(AgentEvent(type="agent_end", termination="stop"))
        in_flight.discard(tag)
        order.append(f"end:{tag}")

    adapter = _MockAdapter()
    gw = BotGateway(
        [_spec(per_session="queue")],
        store=BotStore(":memory:"),
        data_dir=tmp_path,
        slot_factory=_dummy_slot_factory,
        turn_runner=runner,
    )
    gw.register_adapter(adapter)
    await gw.start()

    try:
        # s1-a and s1-b share chat c1 (must serialize); s2-a is in chat c2 (runs in parallel)
        await gw.handle_inbound(_env("s1-a", "first", chat_id="c1"))
        await gw.handle_inbound(_env("s1-b", "second", chat_id="c1"))
        await gw.handle_inbound(_env("s2-a", "other", chat_id="c2"))

        await asyncio.wait_for(both_started.wait(), timeout=1.0)
        assert max_concurrent == 2
        assert "start:s1-b" not in order  # strictly blocked behind s1-a

        release_first.set()
        await asyncio.sleep(0.05)

        assert order.index("end:s1-a") < order.index("start:s1-b")
        assert "end:s1-b" in order
        assert "end:s2-a" in order

        # Duplicate event_id is silently dropped
        before_count = len(order)
        await gw.handle_inbound(_env("s1-a", "dup", chat_id="c1"))
        await asyncio.sleep(0.02)
        assert len(order) == before_count
    finally:
        await gw.stop()


@pytest.mark.asyncio
async def test_coalesce_and_reject_busy_policies(tmp_path: Path):
    gate = asyncio.Event()
    prompts: list[str] = []

    async def runner(ctx: TurnContext) -> None:
        prompts.append(ctx.prompt)
        if len(prompts) == 1:
            await asyncio.wait_for(gate.wait(), timeout=2.0)
        await ctx.emit(AgentEvent(type="agent_end", termination="stop"))

    # 1. Coalesce merges consecutive queued messages from the same user
    adapter_c = _MockAdapter()
    gw_c = BotGateway(
        [_spec(per_session="coalesce")],
        store=BotStore(":memory:"),
        data_dir=tmp_path / "coalesce",
        slot_factory=_dummy_slot_factory,
        turn_runner=runner,
    )
    gw_c.register_adapter(adapter_c)
    await gw_c.start()
    try:
        await gw_c.handle_inbound(_env("e1", "msg1"))
        await asyncio.sleep(0.02)
        await gw_c.handle_inbound(_env("e2", "msg2"))
        await gw_c.handle_inbound(_env("e3", "msg3"))
        gate.set()
        await asyncio.sleep(0.05)
        assert len(prompts) == 2
        assert "msg2" in prompts[1] and "msg3" in prompts[1]
    finally:
        await gw_c.stop()

    # 2. reject_busy immediately replies busy notice
    gate2 = asyncio.Event()

    async def slow_runner(ctx: TurnContext) -> None:
        await asyncio.wait_for(gate2.wait(), timeout=2.0)

    adapter_r = _MockAdapter()
    gw_r = BotGateway(
        [_spec(per_session="reject_busy")],
        store=BotStore(":memory:"),
        data_dir=tmp_path / "reject",
        slot_factory=_dummy_slot_factory,
        turn_runner=slow_runner,
    )
    gw_r.register_adapter(adapter_r)
    await gw_r.start()
    try:
        await gw_r.handle_inbound(_env("r1", "first"))
        await asyncio.sleep(0.02)
        await gw_r.handle_inbound(_env("r2", "second"))
        assert any("正忙" in (m.text or "") for m in adapter_r.sent)
        gate2.set()
        await asyncio.sleep(0.05)
    finally:
        await gw_r.stop()


@pytest.mark.asyncio
async def test_slash_stop_and_graceful_shutdown(tmp_path: Path):
    aborted_flag = asyncio.Event()
    started = asyncio.Event()

    async def abortable_runner(ctx: TurnContext) -> None:
        started.set()
        await ctx.abort_token.wait()
        aborted_flag.set()
        await ctx.emit(AgentEvent(type="agent_end", termination="aborted"))

    adapter = _MockAdapter()
    gw = BotGateway(
        [_spec()],
        store=BotStore(":memory:"),
        data_dir=tmp_path,
        slot_factory=_dummy_slot_factory,
        turn_runner=abortable_runner,
        shutdown_grace_sec=0.1,
    )
    gw.register_adapter(adapter)
    await gw.start()

    # /stop aborts active turn immediately
    await gw.handle_inbound(_env("run-1", "long task"))
    await asyncio.wait_for(started.wait(), timeout=1.0)
    await gw.handle_inbound(_env("cmd-stop", "/stop"))
    await asyncio.wait_for(aborted_flag.wait(), timeout=1.0)
    assert any("中止" in (m.text or "") for m in adapter.sent)

    # /status and /help work directly
    await gw.handle_inbound(_env("cmd-status", "/status"))
    await gw.handle_inbound(_env("cmd-help", "/help"))
    assert any("ops-bot" in (m.text or "") for m in adapter.sent)
    assert any("/stop" in (m.text or "") for m in adapter.sent)

    # Graceful stop cancels hung turn after grace period and stops adapter
    started.clear()
    aborted_flag.clear()
    await gw.handle_inbound(_env("run-2", "another long task"))
    await asyncio.wait_for(started.wait(), timeout=1.0)
    await gw.stop(grace_sec=0.05)
    assert adapter.stopped is True
    assert len(gw.slots) == 0


@pytest.mark.asyncio
async def test_hot_reload_idle_reap_and_approval_roundtrip(tmp_path: Path):
    now = 1000.0
    spec_file = tmp_path / "ops-bot.json"
    spec_doc = {
        "apiVersion": "zenbot/v1",
        "kind": "BotSpec",
        "metadata": {"id": "ops-bot", "name": "OpsBot-v1"},
        "channels": [{"id": "mock-1", "type": "mock", "routing": {"group_policy": "all", "session_scope": "chat"}}],
        "interaction": {
            "approval": {"mode": "ask", "timeout_sec": 10, "approver_roles": ["admin"], "approver_users": ["u_admin"]}
        },
    }
    spec_file.write_text(json.dumps(spec_doc), encoding="utf-8")
    watcher = BotSpecWatcher(spec_file)

    decisions: list[str] = []

    async def approval_runner(ctx: TurnContext) -> None:
        dec = await ctx.confirm_callback("bash", {"command": "echo hi"}, None)
        decisions.append(dec)
        await ctx.emit(_delta_event(f"tool:{dec}"))
        await ctx.emit(AgentEvent(type="agent_end", termination="stop"))

    adapter = _MockAdapter()
    gw = BotGateway(
        store=BotStore(":memory:"),
        data_dir=tmp_path / "data",
        spec_watcher=watcher,
        slot_factory=_dummy_slot_factory,
        turn_runner=approval_runner,
        warm_s=900.0,
        clock=lambda: now,
    )
    gw.register_adapter(adapter)
    await gw.start()

    try:
        assert gw.router.get_bot("ops-bot").metadata.name == "OpsBot-v1"  # type: ignore[union-attr]

        # Trigger turn that waits on approval
        await gw.handle_inbound(_env("ap-1", "run deploy"))
        await asyncio.sleep(0.03)
        t = gw.store.list_tickets(state="pending")[0]

        # Approve via interaction callback
        await gw.handle_interaction(
            InteractionCallback(
                callback_id="cb-ap-1",
                channel_type="mock",
                account_id="mock-1",
                chat_id="c1",
                message_id=t.card_message_id or "",
                actor=ExternalSender(platform_uid="u_admin", display_name="Admin"),
                action_type="approval.allow",
                ticket_id=t.ticket_id,
                nonce=t.nonce,
            )
        )
        await asyncio.sleep(0.05)
        assert decisions == ["allow"]
        assert len(gw.slots) == 1

        # Hot reload updates spec
        spec_doc["metadata"]["name"] = "OpsBot-v2"
        spec_doc["runtime"] = {"model": "opencode-go/deepseek-v4.1-flash"}
        spec_file.write_text(json.dumps(spec_doc), encoding="utf-8")
        changes = gw.reload_specs()
        assert len(changes) == 1 and changes[0].kind == "updated"
        assert gw.router.get_bot("ops-bot").metadata.name == "OpsBot-v2"  # type: ignore[union-attr]

        # Next turn after spec update must respawn the warm slot with the new spec
        old_slot = next(iter(gw.slots.values()))
        await gw.handle_inbound(_env("ap-2", "check model"))
        await asyncio.sleep(0.03)
        t2 = gw.store.list_tickets(state="pending")[0]
        await gw.handle_interaction(
            InteractionCallback(
                callback_id="cb-ap-2",
                channel_type="mock",
                account_id="mock-1",
                chat_id="c1",
                message_id=t2.card_message_id or "",
                actor=ExternalSender(platform_uid="u_admin", display_name="Admin"),
                action_type="approval.allow",
                ticket_id=t2.ticket_id,
                nonce=t2.nonce,
            )
        )
        await asyncio.sleep(0.05)
        new_slot = next(iter(gw.slots.values()))
        assert new_slot is not old_slot
        assert new_slot.spec_snapshot is not None
        assert new_slot.spec_snapshot.runtime.model == "opencode-go/deepseek-v4.1-flash"

        # Idle slot reaped after WARM_S (900s)
        now += 901.0
        reaped = await gw.reap_idle_slots()
        assert len(reaped) == 1
        assert len(gw.slots) == 0
    finally:
        await gw.stop()
