"""Adaptive streaming output throttler and ``AgentEvent`` -> ``RichCardIR`` projector.

Implements design spec §6.1:
- Three-condition flush: first output (TTFT), elapsed >= ``throttle_ms`` AND
  new chars >= ``min_delta_chars``, or state transition (tool start/end,
  approval waiting, run end).
- 429 adaptive backoff: honours ``retry_after_sec``, doubles ``throttle_ms``
  (capped at 5000ms), and degrades after 3 consecutive 429s to milestone +
  final-only delivery.
- Never raises out of flush so streaming failures never abort an agent run.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any, Literal

from zenagent.bot.protocol import (
    CardSection,
    ChannelAdapter,
    DeliveryReceipt,
    DeliveryTarget,
    OutboundEnvelope,
    RichCardIR,
)
from zenagent.events import AgentEvent

logger = logging.getLogger(__name__)

StreamingMode = Literal["card_patch", "edit_message", "chunked", "final_only"]


class AdaptiveThrottler:
    """Project ``AgentEvent`` streams onto throttled ``RichCardIR`` updates."""

    def __init__(
        self,
        adapter: ChannelAdapter,
        target: DeliveryTarget,
        *,
        title: str = "Assistant",
        trace_id: str = "",
        mode: StreamingMode = "card_patch",
        throttle_ms: int = 500,
        min_delta_chars: int = 24,
        max_throttle_ms: int = 5000,
        max_429_before_degrade: int = 3,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._adapter = adapter
        self._target = target
        self._title = title
        self._trace_id = trace_id
        self._mode: StreamingMode = mode
        self._base_throttle_ms = max(0, throttle_ms)
        self._throttle_ms = max(0, throttle_ms)
        self._min_delta_chars = max(0, min_delta_chars)
        self._max_throttle_ms = max(self._throttle_ms, max_throttle_ms)
        self._max_429 = max(1, max_429_before_degrade)
        self._clock = clock

        self._text_parts: list[str] = []
        self._thinking_parts: list[str] = []
        self._text_len = 0
        self._tools: list[dict[str, Any]] = []
        self._tool_index: dict[str, int] = {}
        self._status_badge = "thinking"
        self._usage_hint = ""
        self._last_error: str | None = None

        self._message_id: str | None = None
        self._has_flushed = False
        self._last_flush_at: float | None = None
        self._last_flushed_len = 0
        self._consecutive_429 = 0
        self._degraded = False
        self._next_allowed_at = 0.0
        self._flush_seq = 0

    @property
    def message_id(self) -> str | None:
        return self._message_id

    @property
    def throttle_ms(self) -> int:
        return self._throttle_ms

    @property
    def degraded(self) -> bool:
        return self._degraded

    @property
    def consecutive_429(self) -> int:
        return self._consecutive_429

    @property
    def text(self) -> str:
        return "".join(self._text_parts)

    @property
    def status_badge(self) -> str:
        return self._status_badge

    def build_card(self, *, placeholder: str = "") -> RichCardIR:
        """Build the current ``RichCardIR`` snapshot."""
        sections: list[CardSection] = []
        if self._tools:
            sections.append(
                CardSection(
                    kind="tool_progress_list",
                    items=[dict(item) for item in self._tools],
                )
            )
        body = self.text.strip()
        if body:
            sections.append(CardSection(kind="markdown", content=body))
        elif placeholder:
            sections.append(CardSection(kind="markdown", content=placeholder))
        elif self._thinking_parts:
            sections.append(CardSection(kind="markdown", content="思考中..."))
        return RichCardIR(
            title=self._title,
            status_badge=self._status_badge,
            sections=sections,
            trace_id=self._trace_id,
            usage_hint=self._usage_hint,
        )

    async def send_placeholder(self, text: str = "思考中...") -> DeliveryReceipt | None:
        """Send an initial placeholder card immediately (unless ``final_only``)."""
        if self._mode == "final_only" or self._has_flushed:
            return None
        return await self._deliver(placeholder=text, is_final=False)

    async def notify_approval_waiting(self, tool_name: str) -> DeliveryReceipt | None:
        """Emit a state-transition update when a tool awaits HITL approval."""
        self._status_badge = "awaiting_approval"
        self._record_tool(tool_name, tool_call_id=None, status="awaiting_approval")
        return await self.flush(transition=True)

    async def on_event(self, event: AgentEvent) -> DeliveryReceipt | None:
        """Consume one ``AgentEvent`` and flush if any trigger condition holds."""
        etype = event.type
        if etype == "message_update":
            return await self._on_message_update(event)
        if etype == "message_end":
            err = getattr(event.message, "error_message", None) if event.message is not None else None
            if isinstance(err, str) and err.strip():
                self._last_error = err.strip()
            return None
        if etype == "tool_execution_start":
            self._status_badge = "running"
            self._record_tool(
                event.tool_name or "tool",
                tool_call_id=event.tool_call_id,
                status="running",
            )
            return await self.flush(transition=True)
        if etype == "tool_execution_end":
            status = "error" if event.is_error else "ok"
            self._record_tool(
                event.tool_name or "tool",
                tool_call_id=event.tool_call_id,
                status=status,
                duration_ms=event.duration_ms,
            )
            return await self.flush(transition=True)
        if etype == "agent_end":
            if event.termination == "aborted":
                self._status_badge = "aborted"
            elif event.termination == "error":
                self._status_badge = "error"
                detail = (event.detail or self._last_error or "").strip()
                if detail:
                    err_line = f"⚠️ 执行失败：{detail}"
                    if err_line not in self.text:
                        prefix = "\n\n" if self.text.strip() else ""
                        chunk = f"{prefix}{err_line}"
                        self._text_parts.append(chunk)
                        self._text_len += len(chunk)
            else:
                self._status_badge = "done"
            if event.turns is not None:
                self._usage_hint = f"turns:{event.turns}"
            return await self.flush(final=True)
        return None

    async def _on_message_update(self, event: AgentEvent) -> DeliveryReceipt | None:
        ae = event.assistant_event
        if ae is None:
            return None
        if ae.type == "text_delta":
            delta = ae.delta or ""
            if delta:
                self._text_parts.append(delta)
                self._text_len += len(delta)
                self._status_badge = "streaming"
            return await self.flush()
        if ae.type == "thinking_delta":
            delta = ae.delta or ""
            if delta:
                self._thinking_parts.append(delta)
            if not self._has_flushed:
                return await self.flush()
        if ae.type == "error":
            err = getattr(ae.partial, "error_message", None)
            if not err and event.message is not None:
                err = getattr(event.message, "error_message", None)
            if isinstance(err, str) and err.strip():
                self._last_error = err.strip()
        return None

    def _record_tool(
        self,
        name: str,
        *,
        tool_call_id: str | None,
        status: str,
        duration_ms: int | None = None,
    ) -> None:
        key = tool_call_id or name
        entry: dict[str, Any] = {"name": name, "status": status}
        if duration_ms is not None:
            entry["duration_ms"] = duration_ms
        idx = self._tool_index.get(key)
        if idx is None:
            self._tool_index[key] = len(self._tools)
            self._tools.append(entry)
        else:
            self._tools[idx] = entry

    def _should_flush(self, *, now: float, force: bool, transition: bool, final: bool) -> bool:
        if final:
            return True
        if self._mode == "final_only":
            return False
        if now < self._next_allowed_at:
            return False
        if force or transition:
            return True
        if not self._has_flushed:
            return True
        if self._degraded:
            return False
        elapsed_ms = (
            (now - self._last_flush_at) * 1000.0
            if self._last_flush_at is not None
            else float("inf")
        )
        delta_chars = self._text_len - self._last_flushed_len
        return elapsed_ms >= self._throttle_ms and delta_chars >= self._min_delta_chars

    async def flush(
        self,
        *,
        force: bool = False,
        transition: bool = False,
        final: bool = False,
    ) -> DeliveryReceipt | None:
        """Flush buffered state to the channel adapter if trigger rules allow."""
        now = self._clock()
        if not self._should_flush(now=now, force=force, transition=transition, final=final):
            return None
        return await self._deliver(placeholder="", is_final=final)

    async def _deliver(self, *, placeholder: str, is_final: bool) -> DeliveryReceipt:
        card = self.build_card(placeholder=placeholder)
        can_edit = self._message_id is not None and self._mode in ("card_patch", "edit_message")
        mode: Literal["send", "update"] = "update" if can_edit else "send"
        self._flush_seq += 1
        envelope = OutboundEnvelope(
            target=self._target,
            mode=mode,
            target_message_id=self._message_id if can_edit else None,
            text=card.to_markdown(),
            card=card,
            idempotency_key=f"{self._trace_id or 'stream'}:{self._flush_seq}",
        )
        now = self._clock()
        try:
            receipt = await self._adapter.send(envelope)
        except Exception as exc:  # noqa: BLE001 - streaming errors must never abort the agent run
            logger.warning("streaming flush failed (trace=%s): %s", self._trace_id, exc)
            return DeliveryReceipt(status="transient", error=str(exc))

        self._handle_receipt(receipt, now=now, is_final=is_final)
        return receipt

    def _handle_receipt(self, receipt: DeliveryReceipt, *, now: float, is_final: bool) -> None:
        if receipt.status == "rate_limited":
            self._consecutive_429 += 1
            doubled = max(self._throttle_ms * 2, 1000 if self._throttle_ms == 0 else 0)
            self._throttle_ms = min(doubled, self._max_throttle_ms)
            if receipt.retry_after_sec is not None and receipt.retry_after_sec > 0:
                self._next_allowed_at = now + receipt.retry_after_sec
            else:
                self._next_allowed_at = now + (self._throttle_ms / 1000.0)
            if self._consecutive_429 >= self._max_429:
                self._degraded = True
            return

        if receipt.ok:
            self._consecutive_429 = 0
            self._has_flushed = True
            self._last_flush_at = now
            self._last_flushed_len = self._text_len
            if self._message_id is None and receipt.message_id:
                self._message_id = receipt.message_id
        elif is_final:
            logger.warning(
                "final streaming delivery returned %s (trace=%s): %s",
                receipt.status,
                self._trace_id,
                receipt.error,
            )


__all__ = [
    "AdaptiveThrottler",
    "StreamingMode",
]
