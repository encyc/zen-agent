"""The agent loop: turns, tool rounds, hooks, steering, and abort.

``agent_loop`` is the heart of zenagent. Each iteration builds the request
context (system prompt + history, optionally rewritten by ``transform_context``),
streams one assistant turn through the never-raise ``safe_stream`` wrapper,
appends the final assistant message to ``AgentState``, executes any requested
tools (parallel batch, with ``execution_mode="sequential"`` tools serialized in
call order), appends tool results in assistant source order, then consults
``get_steering_messages`` before looping.

Runtime contract highlights:

* The system message is prepended to a *copy* sent to the provider — it never
  lands in ``state.messages``.
* ``agent_end`` is always emitted (try/finally), carrying ``new_messages``,
  every message this run appended, prompt user message included.
* Degraded tool calls (unknown tool, broken arguments, schema-invalid
  arguments, tool exceptions, hooks blocking) become ``is_error`` tool results;
  the loop keeps running. Only an assistant ``error``/``aborted`` stop reason, a
  non-``tool_use`` stop, every result asking to ``terminate``, or a tool batch
  that repeats identically (``loop_detected``, see
  :class:`zenagent.agent.guard.RunawayDetector`) ends the run.
* A ``length`` stop with tool calls never executes anything: truncated
  arguments are unsafe, and leaving the assistant turn's ``tool_calls``
  unresolved would poison the *next* request, so every call fails as is_error
  and the model gets one chance to re-issue.
* ``on_update`` progress from a running tool is forwarded as
  ``tool_execution_update`` events; updates arriving after the tool settled are
  dropped.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from zenagent.agent.guard import LOOP_GUARD_THRESHOLD, RunawayDetector
from zenagent.agent.protocol import AgentTool, ToolContext, ToolResultAgent
from zenagent.agent.result_budget import MAX_RESULT_BYTES
from zenagent.agent.tool_exec import run_tool_batch, truncated_call_outcome
from zenagent.clock import now_ms
from zenagent.events import (
    AbortToken,
    AgentEvent,
    CompactionNotice,
    RetryAttempt,
)
from zenagent.providers.catalog import Model
from zenagent.providers.registry import StreamFn, stream_fn_for
from zenagent.providers.stream_options import StreamOptions
from zenagent.retry import stream_with_retry
from zenagent.types import (
    AssistantMessage,
    ImageContent,
    Message,
    SystemMessage,
    TextContent,
    ToolCall,
    ToolDef,
    ToolResultMessage,
    Usage,
    UserMessage,
)
from zenagent.usage_hook import current_usage_context, usage_scope

__all__ = [
    "AgentConfig",
    "AgentState",
    "AgentTool",
    "ToolContext",
    "ToolResultAgent",
    "agent_loop",
]


@dataclass
class AgentConfig:
    """Everything one agent run needs: model, prompt framing, tools, hooks.

    Hooks (all optional, all may be sync or async unless typed otherwise):

    * ``before_tool_call(tool_call, args, tool)`` — return ``{"block": True,
      "reason": str}`` to veto the call; the tool result becomes an is_error
      carrying the reason and ``execute`` is never invoked. ``tool`` is the
      resolved :class:`AgentTool`, so policy can read its declarations. A
      2-argument hook is still accepted (the v0.3 signature).
    * ``after_tool_call(tool_call, result)`` — return a ``ToolResultAgent`` to
      replace the result, or a ``{"content"/"is_error"/"terminate"}`` dict to
      patch individual fields.
    * ``get_steering_messages()`` — async; consulted after each tool round.
      Non-empty results are appended to the state as new context.
    * ``get_followup_messages()`` — async; consulted only when the run would
      otherwise stop (a plain end of turn). Non-empty results are appended as
      new context and the loop keeps going; abort/error/cost/terminate stops
      never drain it.
    * ``transform_context(request_messages)`` — async; rewrites the full
      request list (system message first) for the LLM call only; the state is
      never touched.
    """

    model: Model | None
    system_prompt: str
    tools: list[AgentTool] = field(default_factory=list)
    thinking: str | None = None
    api_key: str = ""
    session_id: str | None = None
    before_tool_call: Callable | None = None
    after_tool_call: Callable | None = None
    get_steering_messages: Callable[[], Awaitable[list[Message]]] | None = None
    get_followup_messages: Callable[[], Awaitable[list[Message]]] | None = None
    transform_context: Callable[[list[Message]], Awaitable[list[Message]]] | None = None
    stream_fn: StreamFn | None = None  # None -> stream_fn_for(model)
    #: Identical tool-call batches in a row before the run is interrupted
    #: (``[limits.agent].loop_guard_threshold``).
    loop_guard_threshold: int = LOOP_GUARD_THRESHOLD
    #: Per-result byte budget before head+tail truncation
    #: (``[limits.agent].max_result_bytes``).
    max_result_bytes: int = MAX_RESULT_BYTES
    #: Extra attempts for transient assistant-call failures (0 -> no retry).
    retries: int = 0
    #: Observer for swallowed retry attempts:
    #: ``on_retry(message, attempt, max_retries, delay_s)`` before each backoff.
    on_retry: Callable[[AssistantMessage, int, int, float], None] | None = None
    #: Optional artifact spill sink for oversized tool results: called as
    #: ``sink(tool_name, full_text)`` and returns the saved path (or None when
    #: spilling failed). None keeps the plain truncation behavior.
    artifact_sink: Callable[[str, str], Path | None] | None = None
    #: Optional mid-run compaction hook: consulted at turn boundaries after tool
    #: results land. Receives ``(messages, last_usage)`` and returns a compacted
    #: message list to swap into ``state.messages`` in place, or ``None``.
    compact_context: (
        Callable[[list[Message], Usage | None], Awaitable[list[Message] | None]] | None
    ) = None


@dataclass
class AgentState:
    """The durable conversation; the loop appends every new message here.

    ``termination`` records *why* the last run ended. It is deliberately not a
    ``StopReason``: that type describes one provider response, while this
    describes the run (e.g. ``"loop_detected"``), and the session JSON stays
    unchanged.
    """

    messages: list[Message] = field(default_factory=list)
    termination: str | None = None


#: How many consecutive length-truncated turns we re-issue before giving up.
_MAX_LENGTH_FAILURES = 2


async def _maybe_compact_mid_run(
    state: AgentState,
    config: AgentConfig,
    usage: Usage | None,
    abort: AbortToken | None,
) -> CompactionNotice | None:
    """Run the optional mid-run compaction hook safely at a turn boundary."""
    if config.compact_context is None or (abort is not None and abort.aborted):
        return None
    before = len(state.messages)
    try:
        compacted = await config.compact_context(list(state.messages), usage)
    except Exception:  # noqa: BLE001 - compaction failure must never abort a run
        return None
    if abort is not None and abort.aborted:
        return None
    if compacted is not None:
        state.messages[:] = compacted
        after = len(compacted)
        return CompactionNotice(
            reason="auto_mid_run",
            dropped_messages=max(0, before - after),
            before_messages=before,
            after_messages=after,
        )
    return None



async def _post_round_events(
    state: AgentState,
    new_messages: list[Message],
    config: AgentConfig,
    usage: Usage | None,
    abort: AbortToken | None,
) -> AsyncIterator[AgentEvent]:
    notice = await _maybe_compact_mid_run(state, config, usage, abort)
    if notice is not None:
        yield AgentEvent(type="context_compacted", compaction=notice)
    if config.get_steering_messages is not None:
        steered = await config.get_steering_messages()
        for message in steered:
            state.messages.append(message)
            new_messages.append(message)
            yield AgentEvent(type="message_start", message=message)
            yield AgentEvent(type="message_end", message=message)


async def agent_loop(
    prompt: str | list[TextContent | ImageContent] | None,
    state: AgentState,
    config: AgentConfig,
    abort: AbortToken | None = None,
    *,
    user_goal: bool = False,
) -> AsyncIterator[AgentEvent]:
    """Run the agent loop, yielding ``AgentEvent`` until the run ends.

    A run ends when the assistant stops without asking for tools, its stop
    reason is ``error``/``aborted``, every tool result in a batch asks to
    terminate, or the abort token fires. ``agent_end`` is always emitted and
    carries ``new_messages`` — everything appended to ``state`` this run.
    """
    new_messages: list[Message] = []
    yield AgentEvent(type="agent_start")

    if prompt is not None:
        user = UserMessage(
            content=prompt, timestamp=now_ms(), goal=user_goal
        )
        state.messages.append(user)
        new_messages.append(user)
        yield AgentEvent(type="message_start", message=user)
        yield AgentEvent(type="message_end", message=user)

    turns = 0
    length_failures = 0
    termination = "stop"
    detail: str | None = None
    detector = RunawayDetector(config.loop_guard_threshold)
    tool_stats: dict[str, dict] = {}
    try:
        # Input typed while the previous run was finishing is still queued: pick
        # it up before the first request instead of waiting for a tool round.
        if config.get_steering_messages is not None:
            for message in await config.get_steering_messages():
                state.messages.append(message)
                new_messages.append(message)
                yield AgentEvent(type="message_start", message=message)
                yield AgentEvent(type="message_end", message=message)

        while True:
            if abort is not None and abort.aborted:
                termination = "aborted"
                break
            turns += 1

            # Request context: system prompt prepended to a COPY — the state
            # never sees it. transform_context may rewrite the whole list,
            # again without touching the state.
            request_messages: list[Message] = [
                SystemMessage(content=config.system_prompt, timestamp=now_ms()),
                *state.messages,
            ]
            if config.transform_context is not None:
                request_messages = list(
                    await config.transform_context(request_messages)
                )

            # "off" is a user-level setting meaning "no thinking"; the wire
            # side never receives the literal string.
            thinking = None if config.thinking in (None, "off") else config.thinking
            stream_fn = (
                config.stream_fn
                if config.stream_fn is not None
                else stream_fn_for(config.model)
            )
            tool_defs = [
                ToolDef(t.name, t.description, t.parameters) for t in config.tools
            ]
            options = StreamOptions(
                api_key=config.api_key,
                thinking=thinking,
                session_id=config.session_id,
                abort=abort,
            )

            turn_started_at = now_ms()
            yield AgentEvent(type="turn_start", started_at=turn_started_at)
            final: AssistantMessage | None = None
            saw_message_start = False
            # Usage attribution: label the main loop's calls "agent" only when
            # no enclosing scope (subagent runtime, compact, …) claimed them.
            with usage_scope(
                source=None
                if current_usage_context().source not in (None, "unknown")
                else "agent"
            ):
                async for event in stream_with_retry(
                    stream_fn,
                    config.model,
                    request_messages,
                    tool_defs,
                    options,
                    retries=config.retries,
                    on_retry=config.on_retry,
                ):
                    if isinstance(event, RetryAttempt):
                        # The attempt failed before anything was shown; the loop
                        # announces the retry so live frontends can render progress
                        # instead of a silent gap. The failed message never enters
                        # the transcript.
                        yield AgentEvent(type="retry_attempt", retry=event)
                        continue
                    if not saw_message_start:
                        saw_message_start = True
                        first_token_at = now_ms()
                        yield AgentEvent(type="message_start", message=event.partial)
                        # The first delta is what TTFT measures from the turn start.
                        event.partial.first_token_at = first_token_at
                    yield AgentEvent(
                        type="message_update",
                        assistant_event=event,
                        message=event.partial,
                        first_token_at=event.partial.first_token_at,
                    )
                    if event.type in ("done", "error"):
                        final = event.partial
                        break

            if final is None:  # stream produced no terminal event: stop safely
                termination = "no_stream"
                break

            state.messages.append(final)
            new_messages.append(final)
            yield AgentEvent(type="message_end", message=final)
            yield AgentEvent(type="turn_end")

            if final.stop_reason in ("error", "aborted"):
                termination = final.stop_reason  # provider failure or cancellation
                break

            calls = [
                block
                for block in final.content
                if isinstance(block, ToolCall)
                and not (block.id == "" and block.name == "")
            ]

            if final.stop_reason == "length" and not calls:
                # A truncated answer is not a successful stop, even when it
                # contains no tool calls. Keep the termination visible to the
                # run ledger, Goal and ACP instead of falling into the plain
                # end-of-turn path below.
                termination = "length"
                break

            if final.stop_reason == "length" and calls:
                # Output hit the token limit: argument fragments may be
                # truncated, and an assistant turn whose tool_calls never get
                # results poisons the next request. Fail every call instead of
                # executing, then let the model re-issue.
                length_failures += 1
                for call in calls:
                    yield AgentEvent(
                        type="tool_execution_start",
                        tool_call_id=call.id,
                        tool_name=call.name,
                        args=call.arguments,
                        started_at=now_ms(),
                    )
                outcomes = [truncated_call_outcome(call) for call in calls]
            elif final.stop_reason == "tool_use" and calls:
                length_failures = 0
                for call in calls:
                    yield AgentEvent(
                        type="tool_execution_start",
                        tool_call_id=call.id,
                        tool_name=call.name,
                        args=call.arguments,
                        started_at=now_ms(),
                    )
                update_queue: asyncio.Queue[AgentEvent | None] = asyncio.Queue()

                def emit_update(event: AgentEvent, _queue=update_queue) -> None:
                    # loop vars are bound as defaults so the closure cannot
                    # observe a later iteration's queue (B023)
                    _queue.put_nowait(event)

                async def run_batch(
                    _calls=calls, _queue=update_queue, _emit=emit_update
                ) -> list:
                    try:
                        return await run_tool_batch(_calls, config, abort, _emit)
                    finally:
                        _queue.put_nowait(None)  # sentinel: batch settled

                batch_task = asyncio.create_task(run_batch())
                try:
                    while (update := await update_queue.get()) is not None:
                        yield update
                    outcomes = await batch_task
                finally:
                    if not batch_task.done():  # consumer went away mid-batch
                        batch_task.cancel()
                        await asyncio.gather(batch_task, return_exceptions=True)
            else:
                # Plain end of turn: the run would stop here. A queued
                # follow-up keeps it alive as a normal user turn — abort,
                # error, cost and terminate stops never reach this drain.
                followups = (
                    list(await config.get_followup_messages())
                    if config.get_followup_messages is not None
                    else []
                )
                if not followups:
                    break
                for message in followups:
                    state.messages.append(message)
                    new_messages.append(message)
                    yield AgentEvent(type="message_start", message=message)
                    yield AgentEvent(type="message_end", message=message)
                continue  # another round with the follow-up in context

            # Append and announce in assistant source order, not completion
            # order — the transcript must read as a coherent round.
            for outcome in outcomes:
                message = ToolResultMessage(
                    tool_call_id=outcome.call.id,
                    tool_name=outcome.call.name,
                    content=outcome.result.content,
                    is_error=outcome.result.is_error,
                    timestamp=now_ms(),
                )
                state.messages.append(message)
                new_messages.append(message)
                stats = tool_stats.setdefault(
                    outcome.call.name, {"calls": 0, "errors": 0, "ms": 0}
                )
                stats["calls"] += 1
                stats["errors"] += int(bool(outcome.result.is_error))
                stats["ms"] += outcome.duration_ms
                yield AgentEvent(
                    type="tool_execution_end",
                    tool_call_id=outcome.call.id,
                    tool_name=outcome.call.name,
                    args=outcome.call.arguments,
                    result=outcome.result,
                    is_error=outcome.result.is_error,
                    duration_ms=outcome.duration_ms,
                )
                yield AgentEvent(type="message_start", message=message)
                yield AgentEvent(type="message_end", message=message)

            if all(outcome.result.terminate for outcome in outcomes):
                termination = "tool_terminate"
                break
            if length_failures >= _MAX_LENGTH_FAILURES:
                # Truncation is not resolving: re-asking cannot help, so the run
                # ends as what it is (output that never fit) rather than as a
                # success the caller cannot distinguish from a real answer.
                termination = "length"
                break

            # A batch identical to the previous one (or oscillating / repeating
            # the same failure) asks the world for the same thing again.
            runaway = detector.observe(calls, outcomes=outcomes)
            if runaway is not None:
                termination = "loop_detected"
                detail = runaway
                break

            async for ev in _post_round_events(
                state, new_messages, config, final.usage, abort
            ):
                yield ev
            # else / loop continues: another round with the tool results in context
    finally:
        state.termination = termination
        yield AgentEvent(
            type="agent_end",
            new_messages=new_messages,
            tool_stats={"tools": tool_stats} if tool_stats else None,
            turns=turns,
            termination=termination,
            detail=detail,
        )
