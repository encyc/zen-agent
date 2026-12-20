"""Unit tests for ``zenagent.bot.streaming.AdaptiveThrottler``."""

from __future__ import annotations

import pytest

from zenagent.bot.protocol import (
    ChannelCapabilities,
    ChannelHealth,
    DeliveryReceipt,
    DeliveryTarget,
    OutboundEnvelope,
)
from zenagent.bot.streaming import AdaptiveThrottler
from zenagent.events import AgentEvent, AssistantEvent
from zenagent.types import AssistantMessage, Usage


class _FakeAdapter:
    def __init__(self, receipts: list[DeliveryReceipt | Exception] | None = None) -> None:
        self.channel_type = "mock"
        self.account_id = "mock-1"
        self.capabilities = ChannelCapabilities(
            supports_streaming_card=True,
            supports_edit_message=True,
        )
        self.sent: list[OutboundEnvelope] = []
        self._receipts = list(receipts or [])
        self._seq = 0

    async def start(self, on_message, on_interaction) -> None:
        return None

    async def send(self, envelope: OutboundEnvelope) -> DeliveryReceipt:
        self.sent.append(envelope)
        if self._receipts:
            nxt = self._receipts.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        self._seq += 1
        return DeliveryReceipt(status="ok", message_id=envelope.target_message_id or f"msg_{self._seq}")

    async def health(self) -> ChannelHealth:
        return ChannelHealth(status="healthy")

    async def stop(self) -> None:
        return None


def _text_delta_event(delta: str) -> AgentEvent:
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
            delta=delta,
        ),
    )


@pytest.mark.asyncio
async def test_three_condition_flush():
    now = 10.0
    adapter = _FakeAdapter()
    target = DeliveryTarget(channel_id="mock-1", chat_id="c1")
    th = AdaptiveThrottler(
        adapter,
        target,
        title="OpsBot",
        trace_id="tr-1",
        throttle_ms=500,
        min_delta_chars=10,
        clock=lambda: now,
    )

    # Condition 1: first output flushes immediately (send mode)
    r1 = await th.on_event(_text_delta_event("Hi"))
    assert r1 is not None and r1.ok
    assert len(adapter.sent) == 1
    assert adapter.sent[0].mode == "send"
    assert th.message_id == "msg_1"

    # Within throttle window -> suppressed
    now += 0.2
    assert await th.on_event(_text_delta_event("0123456789abc")) is None
    assert len(adapter.sent) == 1

    # Past throttle window, delta chars >= 10 -> flushes via update
    now += 0.4
    r2 = await th.on_event(_text_delta_event("!"))
    assert r2 is not None and r2.ok
    assert len(adapter.sent) == 2
    assert adapter.sent[1].mode == "update"
    assert adapter.sent[1].target_message_id == "msg_1"

    # Past throttle window, but delta chars < 10 -> suppressed
    now += 1.0
    assert await th.on_event(_text_delta_event("tiny")) is None
    assert len(adapter.sent) == 2

    # Condition 3: state transition (tool start/end) flushes immediately regardless of delta chars
    r3 = await th.on_event(
        AgentEvent(type="tool_execution_start", tool_call_id="tc1", tool_name="read_file")
    )
    assert r3 is not None and r3.ok
    assert len(adapter.sent) == 3
    card3 = adapter.sent[2].card
    assert card3 is not None
    assert any(s.kind == "tool_progress_list" and s.items[0]["status"] == "running" for s in card3.sections)

    r4 = await th.on_event(
        AgentEvent(type="tool_execution_end", tool_call_id="tc1", tool_name="read_file", duration_ms=42)
    )
    assert r4 is not None and r4.ok
    assert len(adapter.sent) == 4
    card4 = adapter.sent[3].card
    assert card4 is not None
    assert any(s.kind == "tool_progress_list" and s.items[0]["status"] == "ok" for s in card4.sections)

    # agent_end flushes final card
    r5 = await th.on_event(AgentEvent(type="agent_end", turns=2, termination="stop"))
    assert r5 is not None and r5.ok
    assert len(adapter.sent) == 5
    assert adapter.sent[4].card is not None
    assert adapter.sent[4].card.status_badge == "done"


@pytest.mark.asyncio
async def test_429_backoff_and_degrade_without_crashing():
    now = 100.0
    adapter = _FakeAdapter(
        receipts=[
            DeliveryReceipt(status="ok", message_id="m_init"),
            DeliveryReceipt(status="rate_limited", retry_after_sec=1.5),
            DeliveryReceipt(status="rate_limited", retry_after_sec=2.0),
            DeliveryReceipt(status="rate_limited", retry_after_sec=2.0),
            DeliveryReceipt(status="ok", message_id="m_init"),
            RuntimeError("network boom"),
            DeliveryReceipt(status="ok", message_id="m_init"),
        ]
    )
    th = AdaptiveThrottler(
        adapter,
        DeliveryTarget(channel_id="mock-1", chat_id="c1"),
        throttle_ms=500,
        min_delta_chars=5,
        max_throttle_ms=5000,
        clock=lambda: now,
    )

    # Initial frame succeeds
    await th.on_event(_text_delta_event("start"))
    assert th.throttle_ms == 500
    assert not th.degraded

    # 1st 429: throttle doubles to 1000ms and honours retry_after_sec=1.5
    now += 0.6
    r1 = await th.on_event(_text_delta_event("123456"))
    assert r1 is not None and r1.status == "rate_limited"
    assert th.throttle_ms == 1000
    assert th.consecutive_429 == 1
    assert not th.degraded

    # Still within retry_after_sec (1.0 < 1.5) -> suppressed
    now += 1.0
    assert await th.on_event(_text_delta_event("abcdef")) is None

    # 2nd 429: throttle doubles to 2000ms
    now += 0.6
    r2 = await th.on_event(_text_delta_event("ghijkl"))
    assert r2 is not None and r2.status == "rate_limited"
    assert th.throttle_ms == 2000
    assert th.consecutive_429 == 2
    assert not th.degraded

    # 3rd consecutive 429: throttle doubles to 4000ms and degrades!
    now += 2.5
    r3 = await th.on_event(_text_delta_event("mnopqr"))
    assert r3 is not None and r3.status == "rate_limited"
    assert th.throttle_ms == 4000
    assert th.consecutive_429 == 3
    assert th.degraded

    # While degraded, regular text deltas are skipped even after retry_after
    now += 10.0
    assert await th.on_event(_text_delta_event("very long delta text that would normally flush")) is None

    # State transition still flushes
    r_tr = await th.on_event(AgentEvent(type="tool_execution_start", tool_call_id="t1", tool_name="grep"))
    assert r_tr is not None and r_tr.ok

    # Adapter exception never crashes caller
    r_err = await th.on_event(AgentEvent(type="tool_execution_end", tool_call_id="t1", tool_name="grep"))
    assert r_err is not None and r_err.status == "transient"

    # Final flush still delivers terminal state
    r_final = await th.on_event(AgentEvent(type="agent_end", termination="stop"))
    assert r_final is not None and r_final.ok


@pytest.mark.asyncio
async def test_error_message_from_message_end_rendered_on_error_card() -> None:
    adapter = _FakeAdapter()
    target = DeliveryTarget(channel_id="mock-1", chat_id="c1")
    th = AdaptiveThrottler(
        adapter,
        target,
        title="c-risk-monthly-report",
        trace_id="t-err",
        mode="card_patch",
    )

    err_msg = AssistantMessage(
        content=[],
        provider="deepseek",
        model="deepseek-flash",
        usage=Usage(),
        stop_reason="error",
        error_message="HTTPStatusError: Client error '402 Payment Required': Insufficient Balance",
        timestamp=0,
    )
    await th.on_event(AgentEvent(type="message_end", message=err_msg))
    receipt = await th.on_event(AgentEvent(type="agent_end", termination="error", detail=None))

    assert receipt is not None and receipt.ok
    assert th.status_badge == "error"
    final_card = adapter.sent[-1].card
    assert final_card is not None
    assert final_card.status_badge == "error"
    assert any("402 Payment Required" in s.content for s in final_card.sections)
