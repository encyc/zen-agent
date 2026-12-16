"""Unit tests for ``MockChannelAdapter``, ``WebChannelAdapter``, and channel factory."""

from __future__ import annotations

import pytest

from zenagent.bot.channels import (
    DingTalkChannelAdapter,
    FeishuChannelAdapter,
    MockChannelAdapter,
    WebChannelAdapter,
    chunk_text,
    create_channel_adapter,
    parse_retry_after,
)
from zenagent.bot.protocol import (
    CardSection,
    ChannelAdapter,
    DeliveryTarget,
    InboundEnvelope,
    InteractionCallback,
    OutboundEnvelope,
    RichCardIR,
)
from zenagent.bot.secrets import SecretResolver
from zenagent.bot.spec import ChannelBindingSpec


async def test_mock_adapter_inbound_outbound_tracking_and_rate_limit() -> None:
    received_msgs: list[InboundEnvelope] = []
    received_cbs: list[InteractionCallback] = []

    async def _on_msg(env: InboundEnvelope) -> None:
        received_msgs.append(env)

    async def _on_cb(cb: InteractionCallback) -> None:
        received_cbs.append(cb)

    adapter = MockChannelAdapter(
        account_id="mock-cli",
        simulate_rate_limit_count=2,
        retry_after_sec=2.5,
    )
    assert isinstance(adapter, ChannelAdapter)
    await adapter.start(_on_msg, _on_cb)
    assert (await adapter.health()).status == "healthy"

    # Inject inbound message & interaction
    in_env = await adapter.inject_message("hello @bot", mentions=["ops-bot"], sender_uid="u_1")
    assert len(received_msgs) == 1
    assert received_msgs[0].event_id == in_env.event_id
    assert received_msgs[0].mentions == ["ops-bot"]

    cb = await adapter.inject_interaction(
        "approval.allow",
        ticket_id="tk_1",
        nonce="n_1",
        actor_uid="u_admin",
        message_id="mock_msg_1",
    )
    assert len(received_cbs) == 1
    assert received_cbs[0].callback_id == cb.callback_id
    assert received_cbs[0].action_type == "approval.allow"

    # First 2 sends trigger simulated 429
    target = DeliveryTarget(channel_id="mock-cli", chat_id="mock_chat")
    r1 = await adapter.send(OutboundEnvelope(target=target, mode="send", text="attempt 1"))
    r2 = await adapter.send(OutboundEnvelope(target=target, mode="send", text="attempt 2"))
    assert r1.status == "rate_limited"
    assert r1.retry_after_sec == pytest.approx(2.5)
    assert r2.status == "rate_limited"
    assert len(adapter.sent) == 0

    # 3rd send succeeds, followed by card update tracking same message_id
    card1 = RichCardIR(title="Run", status_badge="running", sections=[CardSection(content="step 1")])
    r3 = await adapter.send(OutboundEnvelope(target=target, mode="send", card=card1))
    assert r3.ok
    assert r3.message_id is not None

    card2 = RichCardIR(title="Run", status_badge="done", sections=[CardSection(content="finished")])
    r4 = await adapter.send(
        OutboundEnvelope(target=target, mode="update", target_message_id=r3.message_id, card=card2)
    )
    assert r4.ok
    assert r4.message_id == r3.message_id
    assert len(adapter.message_history[r3.message_id]) == 2
    latest = adapter.latest_for_message(r3.message_id)
    assert latest is not None
    assert latest.card is not None
    assert latest.card.status_badge == "done"

    await adapter.stop()
    assert (await adapter.health()).status == "disconnected"


async def test_web_adapter_in_memory_bridge_and_sse_stream() -> None:
    received: list[InboundEnvelope] = []

    async def _on_msg(env: InboundEnvelope) -> None:
        received.append(env)

    async def _on_cb(_cb: InteractionCallback) -> None:
        return None

    web = WebChannelAdapter(account_id="web-debug")
    await web.start(_on_msg, _on_cb)
    queue = web.subscribe_events()

    await web.submit_message("ping from web")
    assert len(received) == 1
    assert received[0].channel_type == "web"
    assert received[0].plain_text() == "ping from web"

    target = DeliveryTarget(channel_id="web-debug", chat_id="web_default")
    receipt = await web.send(
        OutboundEnvelope(
            target=target,
            mode="send",
            card=RichCardIR(title="Reply", sections=[CardSection(content="pong")]),
        )
    )
    assert receipt.ok
    assert receipt.message_id is not None

    sse_iter = web.iter_sse_events(queue)
    chunk = await anext(sse_iter)
    assert chunk.startswith("event: outbound.send\n")
    assert "pong" in chunk
    web.unsubscribe_events(queue)
    await web.stop()


def test_create_channel_adapter_factory_and_helpers() -> None:
    resolver = SecretResolver()

    fs = create_channel_adapter(ChannelBindingSpec(id="fs-1", type="feishu"), resolver)
    dt = create_channel_adapter(ChannelBindingSpec(id="dt-1", type="dingtalk"), resolver)
    wb = create_channel_adapter(ChannelBindingSpec(id="wb-1", type="web"), resolver)
    mk = create_channel_adapter(ChannelBindingSpec(id="mk-1", type="mock"), resolver)

    assert isinstance(fs, FeishuChannelAdapter)
    assert isinstance(dt, DingTalkChannelAdapter)
    assert isinstance(wb, WebChannelAdapter)
    assert isinstance(mk, MockChannelAdapter)

    with pytest.raises(ValueError, match="unsupported channel type"):
        create_channel_adapter(ChannelBindingSpec(id="tg-1", type="telegram"), resolver)

    assert parse_retry_after({"Retry-After": "12"}) == pytest.approx(12.0)
    assert parse_retry_after({"retry-after": "invalid"}, default=3.0) == pytest.approx(3.0)
    chunks = chunk_text("alpha beta\ngamma delta epsilon", max_chars=12)
    assert all(len(c) <= 12 for c in chunks)
    assert "epsilon" in chunks[-1]
