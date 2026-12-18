"""``/compact``: summarize the transcript in place, behind a replay boundary.

The session file stays append-only and the session itself keeps its identity:
the summary message is appended after a ``compaction`` boundary record, and
boundary-aware replay (:func:`zenagent.app.sessions.records.open_session`) returns only
the messages after the latest effective boundary. The pre-boundary history
stays in the file as the audit trail — bare ``Session`` reads and ``/export``
still see all of it. If summarization fails, nothing is appended.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from zenagent.agent import Agent
from zenagent.agent.session import Session, session_title, set_session_title
from zenagent.app.sessions import records
from zenagent.app.support import model_api_of, model_window_of
from zenagent.clock import now_ms
from zenagent.context_budget import projected_occupancy
from zenagent.events import Aborted, AbortToken
from zenagent.prompts import compact_result, compose_compact
from zenagent.prompts.registry import read_block
from zenagent.providers.catalog import Model
from zenagent.providers.limits import estimate_text_tokens
from zenagent.providers.registry import StreamFn, safe_stream, stream_fn_for
from zenagent.providers.stream_options import StreamOptions
from zenagent.types import (
    AssistantMessage,
    Message,
    SystemMessage,
    TextContent,
    ToolCall,
    ToolResultMessage,
    Usage,
    UserMessage,
)
from zenagent.usage_hook import usage_scope

__all__ = [
    "AUTO_COMPACT_THRESHOLD",
    "KEEP_RECENT_TOKENS",
    "compact",
    "compact_in_run",
    "compact_messages_in_memory",
    "manual_keep_recent",
    "maybe_auto_compact",
    "should_auto_compact",
]

#: Fraction of the context window that triggers an automatic compaction.
AUTO_COMPACT_THRESHOLD = 0.85

#: Recent-context target for the keep-recent tail (pi learnings ③): the
#: newest messages within this estimated budget stay in context un-summarized.
KEEP_RECENT_TOKENS = 20_000


def _message_tokens(message: Message) -> int:
    """Estimated token cost of one message, via the shared heuristic."""
    return estimate_text_tokens(_render_transcript([message]))


def _orphans_tool_result(tail: list[Message]) -> bool:
    """True when a tail holds a tool result whose tool call is outside it."""
    call_ids = {
        block.id
        for message in tail
        if isinstance(message, AssistantMessage)
        for block in message.content
        if isinstance(block, ToolCall)
    }
    return any(
        isinstance(message, ToolResultMessage)
        and message.tool_call_id not in call_ids
        for message in tail
    )


def _choose_cut(
    messages: list[Message], keep_tokens: int, *, floor: int = 1
) -> int:
    """Index where the kept tail starts: ``floor <= cut <= len(messages)``.

    The tail (``messages[cut:]``) is the largest run of trailing messages
    whose estimated tokens fit ``keep_tokens`` — the head always keeps at
    least ``floor`` messages to summarize. A cut is never left between a
    tool call and its result: when the tail would hold a
    ``ToolResultMessage`` whose tool call is outside it, the cut walks back
    until the whole round is inside, even if that overshoots the budget.
    ``cut == len(messages)`` means nothing fits: no tail, the pre-tail
    full-summarize behavior.
    """
    if keep_tokens <= 0 or not messages:
        return len(messages)
    suffix = 0
    cut = len(messages)
    while cut > floor:
        cost = _message_tokens(messages[cut - 1])
        if suffix + cost > keep_tokens:
            break
        suffix += cost
        cut -= 1
    while cut > floor and _orphans_tool_result(messages[cut:]):
        cut -= 1
    if _orphans_tool_result(messages[cut:]):
        # The floor blocks walking back further: shrink the tail instead —
        # a tail holding an orphaned result would poison the next request.
        while cut < len(messages) and _orphans_tool_result(messages[cut:]):
            cut += 1
    return cut


def manual_keep_recent(messages: list[Message]) -> int:
    """Keep budget for an explicit ``/compact``: a quarter of the transcript.

    ``KEEP_RECENT_TOKENS`` is tuned for automatic compaction, which only fires
    near the context limit. Applying that budget to a manual compaction would
    keep the whole conversation verbatim and summarize almost nothing, so the
    manual path scales the tail down with the transcript — still leaving recent
    context unsummarized, but always freeing most of it.
    """
    total = sum(_message_tokens(message) for message in messages)
    return min(KEEP_RECENT_TOKENS, total // 4)


def _previous_summary(messages: list[Message]) -> str | None:
    """Raw summary text when the transcript leads with a compaction result.

    The wrapper text comes from the ``compact.result`` block itself, so the
    detection never drifts from what was written.
    """
    if not messages:
        return None
    first = messages[0]
    if not (isinstance(first, UserMessage) and isinstance(first.content, str)):
        return None
    prefix = read_block("compact.result").split("{{summary}}")[0]
    if first.content.startswith(prefix):
        return first.content[len(prefix) :].strip() or None
    return None


_TOOL_ERROR_SUMMARY_CHARS = 600
_TOOL_OK_SUMMARY_CHARS = 240


def _clip_tool_text(text: str, limit: int) -> str:
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    head = limit // 2
    tail = limit - head
    return f"{cleaned[:head]}\n… [clipped] …\n{cleaned[-tail:]}"


def _render_transcript(messages) -> str:
    """Flatten messages into role-tagged text for the summarizer.

    Preserves clipped ``toolResult`` excerpts (larger budget for errors so
    stack traces, compiler errors, and file paths survive compaction).
    """
    lines: list[str] = []
    for message in messages:
        role = message.to_json().get("role", "unknown")
        if isinstance(message.content, str):  # SystemMessage / UserMessage text form
            text = message.content
        else:
            parts: list[str] = []
            for block in message.content:
                kind = block.to_json().get("type")
                if kind == "text":
                    parts.append(block.text)
                elif kind == "thinking":
                    parts.append(f"[thinking] {block.thinking}")
                elif kind == "toolCall":
                    parts.append(f"[tool_call {block.name}] {block.arguments}")
                elif kind == "image":
                    parts.append("[image]")
            text = "\n".join(parts)
        if role == "toolResult":
            tool_name = getattr(message, "tool_name", "tool")
            is_err = bool(getattr(message, "is_error", False))
            limit = _TOOL_ERROR_SUMMARY_CHARS if is_err else _TOOL_OK_SUMMARY_CHARS
            excerpt = _clip_tool_text(text, limit)
            if not excerpt:
                continue
            tag = "tool_error" if is_err else "tool_result"
            lines.append(f"## {tag} ({tool_name})\n{excerpt}")
            continue
        lines.append(f"## {role}\n{text}")
    return "\n\n".join(lines)


def _last_usage(agent: Agent) -> Usage | None:
    for message in reversed(agent.messages):
        if isinstance(message, AssistantMessage):
            return message.usage
    return None


def should_auto_compact(
    usage: Usage | None,
    context_window: int,
    threshold: float = AUTO_COMPACT_THRESHOLD,
    *,
    api: str = "",
    messages: list[Message] | None = None,
) -> bool:
    """True when the next request is projected to cross the compaction threshold.

    With ``api``, use the provider-aware occupancy (input + cache + output);
    ``messages`` also contributes everything appended after the last assistant
    response, because a tool result has not entered the last request's usage.
    An empty ``api`` keeps the original input+cache_read wording for callers
    that predate provider-aware sizing.
    """
    if usage is None or context_window <= 0:
        return False
    return (
        projected_occupancy(messages or [], usage, api)
        >= context_window * threshold
    )


async def maybe_auto_compact(
    agent: Agent,
    session: Session,
    *,
    threshold: float = AUTO_COMPACT_THRESHOLD,
    stream_fn: StreamFn | None = None,
    print_fn=print,
    usage_api: str | None = None,
) -> Path | None:
    """Compact between runs when the context is nearly full.

    Never runs mid-run (nested model calls would complicate the transcript), and
    a failed summarization leaves the conversation untouched.
    """
    if agent.is_streaming or not agent.messages:
        return None
    api = usage_api or model_api_of(agent.model)
    if not should_auto_compact(
        _last_usage(agent),
        model_window_of(agent.model),
        threshold,
        api=api,
        messages=agent.messages,
    ):
        return None
    try:
        path = await compact(agent, session, stream_fn, reason="auto", usage_api=api)
    except Exception as exc:  # noqa: BLE001 - automatic path must never break the session
        print_fn(f"auto-compaction failed: {exc}")
        return None
    print_fn("context compacted")
    return path


async def _summarize(
    summarize_source: list[Message],
    *,
    previous: str | None,
    model: Model | None,
    api_key: str,
    session_id: str | None,
    stream_fn: StreamFn | None,
    abort: AbortToken | None,
    usage_source: str,
    preserve_goal_anchor: bool = False,
) -> tuple[str, str | None]:
    """Run the summarizer model call and return ``(summary_text, error_message)``."""
    transcript = _render_transcript(summarize_source)
    now = now_ms()
    system_prompt, user_prompt = compose_compact(
        transcript, previous_summary=previous
    )
    if preserve_goal_anchor and previous is None:
        user_prompt = (
            "重要指令：请在摘要中务必原样保留原始任务目标、文件范围约束以及已修改文件清单。\n\n"
            + user_prompt
        )
    request: list[Message] = [
        SystemMessage(content=system_prompt, timestamp=now),
        UserMessage(content=user_prompt, timestamp=now),
    ]
    # The summarizer is a second caller of the provider, not a special case: it
    # must carry the session id the loop sends, or a gateway that routes on it
    # (opencode-go) refuses the request with a 400 while every normal turn works.
    options = StreamOptions(
        api_key=api_key,
        thinking=None,
        session_id=session_id,
        abort=abort,
    )
    fn = stream_fn or stream_fn_for(model)
    summary = ""
    error: str | None = None
    with usage_scope(source=usage_source):
        async for event in safe_stream(fn, model, request, [], options):
            if event.type in ("done", "error"):
                summary = "".join(
                    block.text
                    for block in event.partial.content
                    if isinstance(block, TextContent)
                )
                error = event.partial.error_message
    return summary, error


async def compact_messages_in_memory(
    messages: list[Message],
    usage: Usage | None,
    *,
    model: Model,
    api_key: str,
    session_id: str | None = None,
    stream_fn: StreamFn | None = None,
    threshold: float = AUTO_COMPACT_THRESHOLD,
    keep_recent_tokens: int = KEEP_RECENT_TOKENS,
    abort: AbortToken | None = None,
    usage_source: str = "compact",
    preserve_goal_anchor: bool = False,
) -> tuple[UserMessage, list[Message]] | None:
    """Compact ``messages`` in memory without touching any session file.

    Returns ``(summary_msg, tail)`` when compacted, or ``None`` when below
    threshold, aborted, failed, or nothing compactable exists.
    """
    if abort is not None and abort.aborted:
        return None
    if not messages or not should_auto_compact(
        usage,
        model_window_of(model),
        threshold,
        api=model.api,
        messages=messages,
    ):
        return None
    previous = _previous_summary(messages)
    cut = _choose_cut(messages, keep_recent_tokens, floor=2 if previous else 1)
    head, tail = messages[:cut], messages[cut:]
    summarize_source = head[1:] if previous is not None else head
    if not summarize_source:
        return None
    summary, error = await _summarize(
        summarize_source,
        previous=previous,
        model=model,
        api_key=api_key,
        session_id=session_id,
        stream_fn=stream_fn,
        abort=abort,
        usage_source=usage_source,
        preserve_goal_anchor=preserve_goal_anchor,
    )
    if (abort is not None and abort.aborted) or error or not summary.strip():
        return None
    summary_msg = UserMessage(
        content=compact_result(summary.strip()), timestamp=now_ms()
    )
    return summary_msg, tail


async def _write_compaction_block(
    session: Session,
    *,
    tokens_before: int,
    reason: str,
    summary: UserMessage,
    tail: list[Message],
) -> None:
    """Append a compaction that is replayable only after its commit marker."""
    commit_id = uuid4().hex
    session.append_meta_strict(
        records.compaction(
            tokens_before,
            reason=reason,
            kept=len(tail),
            commit_id=commit_id,
        )
    )
    await session.append(summary)
    for kept_message in tail:
        await session.append(kept_message)
    session.append_meta_strict(records.compaction_commit(commit_id))
    if records.open_session(session.path).load() != [summary, *tail]:
        raise RuntimeError("compaction replay does not match the written block")


async def compact_in_run(
    messages: list[Message],
    usage: Usage | None,
    *,
    agent: Agent,
    session: Session,
    threshold: float = AUTO_COMPACT_THRESHOLD,
    keep_recent_tokens: int = KEEP_RECENT_TOKENS,
    stream_fn: StreamFn | None = None,
    abort: AbortToken | None = None,
) -> list[Message] | None:
    """Compact between tool turns inside a long run when prompt usage nears the window.

    Returns the compacted ``[summary, *tail]`` view to swap into ``state.messages``
    or ``None`` when below threshold, aborted, or nothing compactable exists.
    """
    if agent.model is None:
        return None
    compacted = await compact_messages_in_memory(
        messages,
        usage,
        model=agent.model,
        api_key=agent.api_key,
        session_id=agent.session_id,
        stream_fn=stream_fn or agent.stream_fn,
        threshold=threshold,
        keep_recent_tokens=keep_recent_tokens,
        abort=abort,
    )
    if compacted is None:
        return None
    summary_msg, tail = compacted
    tokens_before = projected_occupancy(messages, usage, agent.model.api)
    if session.path.exists():
        set_session_title(session.path, session_title(session.path))
    await _write_compaction_block(
        session,
        tokens_before=tokens_before,
        reason="auto_mid_run",
        summary=summary_msg,
        tail=tail,
    )
    session.load()
    return [summary_msg, *tail]


async def compact(
    agent: Agent,
    session: Session,
    stream_fn: StreamFn | None = None,
    *,
    reason: str = "manual",
    tokens_before: int | None = None,
    keep_recent_tokens: int = KEEP_RECENT_TOKENS,
    abort: AbortToken | None = None,
    usage_api: str | None = None,
) -> Path:
    """Append the summary to ``session`` behind a compaction boundary.

    The cut follows the keep-recent discipline: the newest messages whose
    estimated tokens fit ``keep_recent_tokens`` stay in context un-summarized
    (the tail), and the cut never separates a tool call from its result. A
    re-compaction updates the previous summary instead of rebuilding it. The
    file keeps the full history — boundary replay returns summary + tail —
    and the session keeps its identity. Raises ``ValueError`` when there is
    nothing to compact and ``RuntimeError`` when the summarization call
    fails — in both cases nothing is written and the Agent is unchanged.
    """
    if not agent.messages:
        raise ValueError("nothing to compact: the transcript is empty")

    if tokens_before is None:
        usage = _last_usage(agent)
        tokens_before = projected_occupancy(
            agent.messages,
            usage,
            usage_api or model_api_of(agent.model),
        )

    messages = list(agent.messages)
    previous = _previous_summary(messages)
    # With a previous summary in the lead, the head must still hold at least
    # one message that is not the summary itself — otherwise there is nothing
    # new to merge and the cut would strand the whole tail unsummarized.
    cut = _choose_cut(messages, keep_recent_tokens, floor=2 if previous else 1)
    head, tail = messages[:cut], messages[cut:]
    # A previous summary describes the head's lead message; what needs
    # merging is everything that came after it (the tail stays raw in
    # context either way — it is recent, not summarized).
    summarize_source = head[1:] if previous is not None else head
    if not summarize_source:
        raise ValueError(
            "nothing to compact: nothing new since the last summary"
        )
    # ``abort`` is the caller's own token: compaction is not a run, so it must
    # never inherit the run's (that one is minted per turn and already spent).
    # A manual /compact on a large transcript spends tens of seconds here, and
    # the frontend's Esc has to be able to stop it.
    summary, error = await _summarize(
        summarize_source,
        previous=previous,
        model=agent.model,
        api_key=agent.api_key,
        session_id=agent.session_id,
        stream_fn=stream_fn or agent.stream_fn,
        abort=abort,
        usage_source="compact",
    )
    # ``safe_stream`` folds an aborted transport into a terminal error event;
    # re-raise the cancellation so callers can tell it apart from a failure
    # (nothing is written either way).
    if abort is not None and abort.aborted:
        raise Aborted("compaction cancelled")
    if error:
        raise RuntimeError(f"compaction failed: {error}")
    if not summary.strip():
        raise RuntimeError("compaction produced an empty summary")

    # Pin the display title first: after the cut the first message is the
    # summary, and a derived title would collapse to its header line.
    set_session_title(session.path, session_title(session.path))
    message = UserMessage(
        content=compact_result(summary.strip()), timestamp=now_ms()
    )
    # The tail lands after the boundary too, so boundary-aware replay returns
    # summary + tail — exactly the live view the Agent now holds. The file
    # stays append-only: the pre-boundary copies remain as the audit trail.
    await _write_compaction_block(
        session,
        tokens_before=tokens_before,
        reason=reason,
        summary=message,
        tail=tail,
    )
    agent.replace_messages([message, *tail])
    session.load()  # re-sync the cached view with the replay cut
    return session.path
