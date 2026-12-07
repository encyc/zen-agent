"""Runtime event protocol: AssistantEvent, AgentEvent, and AbortToken.

Two event families, each a single dataclass discriminated by its ``type``
field (consumers ``match event.type`` — no union of small dataclasses, no
pydantic). Events are runtime-only: there is deliberately no serialization.

The core trick: every ``AssistantEvent`` carries ``partial``, the complete
assistant-message snapshot assembled so far. Delta assembly belongs entirely
to the adapter (done once); the loop and UI always receive ready snapshots.

AbortToken implements cooperative cancellation: aborting is an in-protocol
state, not an exception.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Literal

from zenagent.types import AssistantMessage, Message, StopReason, ToolCall


@dataclass
class AssistantEvent:
    """Streaming event emitted by a provider adapter.

    Lifecycle: ``start → (text|thinking|toolcall)_(start|delta|end)* → done | error``.
    """

    type: Literal[
        "start",
        "text_start",
        "text_delta",
        "text_end",
        "thinking_start",
        "thinking_delta",
        "thinking_end",
        "toolcall_start",
        "toolcall_delta",
        "toolcall_end",
        "done",
        "error",
    ]
    partial: AssistantMessage
    content_index: int | None = None
    delta: str | None = None
    content: str | None = None
    tool_call: ToolCall | None = None
    reason: StopReason | None = None


@dataclass
class RetryAttempt:
    """One swallowed provider attempt, announced before its backoff sleep.

    Runtime-only: the failed attempt itself was never shown (retry only covers
    pre-content failures), so this marker is the first thing a frontend hears
    about the retry. ``message`` is the failed attempt's terminal message, kept
    for its ``error_message``.
    """

    attempt: int
    max_retries: int
    delay_s: float
    message: AssistantMessage


@dataclass
class CompactionNotice:
    """Mid-run or automatic context compaction summary emitted by the loop."""

    reason: str
    dropped_messages: int
    before_messages: int
    after_messages: int


@dataclass
class AgentEvent:
    """UI-facing event emitted by the agent loop."""

    type: Literal[
        "agent_start",
        "agent_end",
        "turn_start",
        "turn_end",
        "message_start",
        "message_update",
        "message_end",
        "tool_execution_start",
        "tool_execution_update",
        "tool_execution_end",
        "retry_attempt",
        "context_compacted",
    ]
    message: Message | None = None
    assistant_event: AssistantEvent | None = None
    tool_call_id: str | None = None
    tool_name: str | None = None
    args: Any | None = None
    result: Any | None = None
    partial_result: Any | None = None
    #: The swallowed attempt's bookkeeping, attached to ``retry_attempt``
    #: events.
    retry: RetryAttempt | None = None
    #: Summary attached to ``compaction`` events.
    compaction: CompactionNotice | None = None
    is_error: bool = False
    duration_ms: int | None = None
    #: Wall clock (ms) when a tool call began, attached to
    #: ``tool_execution_start``. Replay needs an absolute clock: the live-only
    #: ``ToolCallView.started_at`` used to be monotonic and could not be stored.
    started_at: int | None = None
    #: Wall clock (ms) of the first streamed delta for this message; None on
    #: ``turn_start`` and for providers that never stream before the terminal
    #: message. TTFT = first_token_at - the turn_start event's started_at.
    first_token_at: int | None = None
    new_messages: list[Message] | None = None
    #: Per-run tool summary, attached to ``agent_end``:
    #: ``{"tools": {name: {"calls", "errors", "ms"}}}``.
    tool_stats: dict | None = None
    #: Provider requests made this run, attached to ``agent_end`` (also 0 when
    #: the run ended before the first request, e.g. an early abort).
    turns: int | None = None
    #: Why the run ended (``"stop"``, ``"loop_detected"``, ``"aborted"``, ...),
    #: attached to ``agent_end``; mirrors ``AgentState.termination``.
    termination: str | None = None
    #: The reason behind a termination that has one, attached to ``agent_end``.
    #: ``loop_detected`` carries the repeated batch here ("5x bash({...})") so a
    #: frontend can explain the stop instead of showing a bare token.
    detail: str | None = None


class Aborted(Exception):
    """Cooperative cancellation, raised inside the transport layer.

    Deliberately NOT ``asyncio.CancelledError``: that is a ``BaseException``
    and means "this task is being cancelled", so fabricating it would break
    task supervision. Cancellation is an in-protocol state here, so the
    transport raises this ordinary exception and ``safe_stream`` turns it
    into a terminal ``error(reason="aborted")`` event.
    """


class AbortToken:
    """Cooperative cancellation signal shared by the loop, adapters, and tools.

    ``wait()`` on an already-aborted token returns immediately.
    """

    def __init__(self) -> None:
        self._event = asyncio.Event()

    def abort(self) -> None:
        self._event.set()

    @property
    def aborted(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> None:
        await self._event.wait()
