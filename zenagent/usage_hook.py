"""Core LLM usage monitoring hook.

Every LLM call funnels through :func:`zenagent.providers.registry.safe_stream`,
which builds one immutable :class:`UsageRecord` per terminal event and hands it
to every registered :data:`UsageSink`. Attribution context travels on
``contextvars`` so concurrent coroutines (and the subagent tasks they spawn)
keep independent labels without threading a parameter through the call graph.

Contract: nothing in this module may raise into its caller. A sink that fails,
an async sink that rejects, a bad record — all are logged at warning level and
swallowed so the main conversation is never disturbed.
"""

from __future__ import annotations

import contextvars
import inspect
import logging
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from zenagent.types import AssistantMessage

__all__ = [
    "UsageRecord",
    "UsageSink",
    "clear_usage_sinks",
    "current_usage_context",
    "emit_usage",
    "register_usage_sink",
    "usage_scope",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class UsageRecord:
    """One terminal LLM call, ready for billing-grade accounting."""
    timestamp_ms: int
    provider: str
    model: str
    input: int
    output: int
    cache_read: int
    cache_write: int
    reasoning: int | None
    cost_input: float
    cost_output: float
    cost_cache_read: float
    cost_cache_write: float
    cost_total: float
    stop_reason: str
    session_id: str | None
    source: str
    tags: dict[str, str] = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        return self.input + self.output + self.cache_read + self.cache_write

    def to_json(self) -> dict[str, Any]:
        return {
            "timestamp_ms": self.timestamp_ms,
            "provider": self.provider,
            "model": self.model,
            "input": self.input,
            "output": self.output,
            "cache_read": self.cache_read,
            "cache_write": self.cache_write,
            "reasoning": self.reasoning,
            "cost_input": self.cost_input,
            "cost_output": self.cost_output,
            "cost_cache_read": self.cost_cache_read,
            "cost_cache_write": self.cost_cache_write,
            "cost_total": self.cost_total,
            "stop_reason": self.stop_reason,
            "session_id": self.session_id,
            "source": self.source,
            "tags": dict(self.tags),
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> UsageRecord:
        """Parse tolerantly: missing keys fall back to defaults, unknown keys
        are ignored. Non-object JSON (a torn row that is still valid JSON)
        raises ``ValueError`` so readers can skip it with their other
        tolerant catches."""
        if not isinstance(data, dict):
            # ValueError (not TypeError) is the documented contract: ledger
            # readers skip torn rows with their other tolerant catches.
            raise ValueError("usage record must be a JSON object")  # noqa: TRY004
        return cls(
            timestamp_ms=int(data.get("timestamp_ms") or 0),
            provider=str(data.get("provider") or ""),
            model=str(data.get("model") or ""),
            input=int(data.get("input") or 0),
            output=int(data.get("output") or 0),
            cache_read=int(data.get("cache_read") or 0),
            cache_write=int(data.get("cache_write") or 0),
            reasoning=(
                int(data["reasoning"]) if data.get("reasoning") is not None else None
            ),
            cost_input=float(data.get("cost_input") or 0.0),
            cost_output=float(data.get("cost_output") or 0.0),
            cost_cache_read=float(data.get("cost_cache_read") or 0.0),
            cost_cache_write=float(data.get("cost_cache_write") or 0.0),
            cost_total=float(data.get("cost_total") or 0.0),
            stop_reason=str(data.get("stop_reason") or "unknown"),
            session_id=data.get("session_id"),
            source=str(data.get("source") or "unknown"),
            tags={str(k): str(v) for k, v in (data.get("tags") or {}).items()},
        )


#: One usage record consumer. Sync or async; exceptions are isolated.
UsageSink = Callable[[UsageRecord], Awaitable[None] | None]


@dataclass(frozen=True)
class _UsageContext:
    """Immutable attribution snapshot carried on a ``ContextVar``."""

    source: str | None = None
    session_id: str | None = None
    tags: dict[str, str] = field(default_factory=dict)


_usage_context: contextvars.ContextVar[_UsageContext | None] = contextvars.ContextVar(
    "zenagent_usage_context", default=None
)

_sinks: list[UsageSink] = []


def current_usage_context() -> _UsageContext:
    """The active attribution snapshot (never ``None`` from the caller's view)."""
    return _usage_context.get() or _UsageContext()


@contextmanager
def usage_scope(
    *, source: str | None = None, session_id: str | None = None, **tags: str
) -> Iterator[None]:
    """Attribute every LLM call inside the block.

    Nesting merges ``tags`` (inner wins per key); ``source`` / ``session_id``
    override the outer scope only when passed as non-empty values.
    """
    parent = current_usage_context()
    merged_tags = dict(parent.tags)
    merged_tags.update({str(k): str(v) for k, v in tags.items()})
    merged = _UsageContext(
        source=source if source else parent.source,
        session_id=session_id if session_id else parent.session_id,
        tags=merged_tags,
    )
    token = _usage_context.set(merged)
    try:
        yield
    finally:
        _usage_context.reset(token)


def register_usage_sink(sink: UsageSink) -> Callable[[], None]:
    """Register a sink; returns an idempotent unregister callable."""
    _sinks.append(sink)

    def unregister() -> None:
        while True:
            try:
                _sinks.remove(sink)
            except ValueError:
                return

    return unregister


def clear_usage_sinks() -> None:
    _sinks.clear()


def _record_from_message(
    message: AssistantMessage, *, session_id: str | None
) -> UsageRecord:
    context = current_usage_context()
    usage = message.usage
    cost = usage.cost
    return UsageRecord(
        timestamp_ms=message.timestamp,
        provider=message.provider,
        model=message.model,
        input=usage.input,
        output=usage.output,
        cache_read=usage.cache_read,
        cache_write=usage.cache_write,
        reasoning=usage.reasoning,
        cost_input=cost.input,
        cost_output=cost.output,
        cost_cache_read=cost.cache_read,
        cost_cache_write=cost.cache_write,
        cost_total=cost.total,
        stop_reason=str(message.stop_reason),
        session_id=session_id if session_id else context.session_id,
        source=context.source or "unknown",
        tags=dict(context.tags),
    )


async def emit_usage(
    message: AssistantMessage, *, session_id: str | None = None
) -> bool:
    """Dispatch one record for a terminal assistant message.

    Returns ``False`` — and dispatches nothing — for an all-zero failure
    (``error``/``aborted`` with no tokens and no cost), so network retries do
    not write noise rows. Never raises.
    """
    try:
        record = _record_from_message(message, session_id=session_id)
    except Exception:
        # Downstream SDKs hand-build AssistantMessage objects; a malformed
        # one (e.g. usage=None) must degrade to "not emitted", never escape
        # into safe_stream.
        logger.warning("usage record construction failed", exc_info=True)
        return False
    if (
        record.stop_reason in ("error", "aborted")
        and record.total_tokens == 0
        and record.cost_total == 0
    ):
        return False
    # Snapshot the set: sinks may register or unregister from other threads
    # while this loop is dispatching, and iterating a live set would crash.
    for sink in list(_sinks):  # noqa: PERF101
        try:
            result = sink(record)
            if inspect.isawaitable(result):
                await result
        except Exception:
            logger.warning("usage sink failed", exc_info=True)
    return True
