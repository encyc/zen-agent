"""Tests for ``zenagent.bot.protocol``."""

from __future__ import annotations

from datetime import UTC, datetime

from zenagent.bot.protocol import (
    AttachmentRef,
    CardButton,
    CardSection,
    ChannelAdapter,
    ChannelCapabilities,
    ChannelHealth,
    DeliveryReceipt,
    DeliveryTarget,
    ExternalSender,
    FileBlock,
    ImageBlock,
    InboundEnvelope,
    InteractionCallback,
    OutboundEnvelope,
    QuoteBlock,
    RichCardIR,
    TextBlock,
)


def test_inbound_envelope_plain_text_combines_text_and_quotes() -> None:
    env = InboundEnvelope(
        event_id="evt_1",
        channel_type="feishu",
        account_id="feishu-ops",
        chat_type="group",
        chat_id="oc_123",
        thread_id="th_1",
        message_id="om_1",
        sender=ExternalSender(platform_uid="u_alice", display_name="Alice"),
        mentions=["support-ops"],
        content_blocks=[
            QuoteBlock(text="Deploy failed", sender_name="Bob", message_id="om_0"),
            TextBlock(text="Please inspect the logs"),
            ImageBlock(url="https://example.com/a.png"),
            FileBlock(name="err.log", size_bytes=120),
        ],
        trace_id="trace_abc",
    )
    assert env.plain_text() == "[quote Bob] Deploy failed\nPlease inspect the logs"


def test_delivery_target_round_trip() -> None:
    exp = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    target = DeliveryTarget(
        channel_id="dingtalk-ops",
        chat_id="cid_1",
        thread_id="th_9",
        reply_to_message_id="msg_8",
        ephemeral_webhook="https://oapi.dingtalk.com/robot/sendBySession?session=abc",
        ephemeral_webhook_expires_at=exp,
    )
    restored = DeliveryTarget.from_dict(target.to_dict())
    assert restored == target


def test_rich_card_ir_markdown_fallback() -> None:
    card = RichCardIR(
        title="Approval Required",
        status_badge="pending",
        sections=[
            CardSection(kind="markdown", content="Run `deploy.sh`"),
            CardSection(kind="fields", fields=[("Tool", "bash"), ("Risk", "destructive")]),
            CardSection(
                kind="tool_progress_list",
                items=[{"name": "read_file", "status": "done"}],
            ),
        ],
        actions=[CardButton(action_id="approve", label="Approve", style="primary")],
        trace_id="tr_1",
        usage_hint="1.2k tokens",
    )
    md = card.to_markdown()
    assert "**Approval Required** [pending]" in md
    assert "Run `deploy.sh`" in md
    assert "- **Tool**: bash" in md
    assert "- `read_file`: done" in md
    assert "_trace:tr_1 | 1.2k tokens_" in md


def test_delivery_receipt_and_outbound_envelope() -> None:
    target = DeliveryTarget(channel_id="mock", chat_id="c1")
    out = OutboundEnvelope(
        target=target,
        mode="send",
        text="hello",
        attachments=[AttachmentRef(name="report.md", file_path="/tmp/report.md")],
        idempotency_key="idem_1",
    )
    assert out.mode == "send"
    assert DeliveryReceipt(status="ok", message_id="m1").ok is True
    assert DeliveryReceipt(status="rate_limited", retry_after_sec=2.5).ok is False
    assert DeliveryReceipt(status="uncertain", error="timeout").ok is False


def test_channel_adapter_runtime_protocol_check() -> None:
    class _DummyAdapter:
        channel_type = "mock"
        account_id = "mock-1"
        capabilities = ChannelCapabilities(supports_streaming_card=True)

        async def start(self, on_message, on_interaction) -> None:
            return None

        async def send(self, envelope: OutboundEnvelope) -> DeliveryReceipt:
            return DeliveryReceipt(status="ok", message_id="m1")

        async def health(self) -> ChannelHealth:
            return ChannelHealth(status="healthy")

        async def stop(self) -> None:
            return None

    class _IncompleteAdapter:
        channel_type = "mock"
        account_id = "mock-2"

    assert isinstance(_DummyAdapter(), ChannelAdapter)
    assert not isinstance(_IncompleteAdapter(), ChannelAdapter)


def test_interaction_callback_fields() -> None:
    cb = InteractionCallback(
        callback_id="cb_1",
        channel_type="feishu",
        account_id="feishu-ops",
        chat_id="oc_1",
        message_id="om_1",
        actor=ExternalSender(platform_uid="u_admin", display_name="Admin"),
        action_type="approval.allow",
        ticket_id="tkt_1",
        nonce="nonce_xyz",
        payload={"extra": 1},
    )
    assert cb.action_type == "approval.allow"
    assert cb.ticket_id == "tkt_1"
    assert cb.nonce == "nonce_xyz"
