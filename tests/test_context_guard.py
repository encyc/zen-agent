"""Tests for step-level pruning in ``zenagent.config.naive_overflow_prune``."""

from zenagent.config import ContextGuard, naive_overflow_prune
from zenagent.events import AgentEvent, CompactionNotice
from zenagent.types import (
    AssistantMessage,
    SystemMessage,
    TextContent,
    ToolCall,
    ToolResultMessage,
    Usage,
    UserMessage,
)


def _assistant_with_tool(call_id: str, text: str = "thinking ") -> AssistantMessage:
    return AssistantMessage(
        content=[
            TextContent(text=text * 40),
            ToolCall(id=call_id, name="bash", arguments={"cmd": "echo " * 20}),
        ],
        provider="p",
        model="m",
        usage=Usage(),
        stop_reason="tool_use",
        timestamp=1,
    )


def _tool_result(call_id: str, text: str = "output ") -> ToolResultMessage:
    return ToolResultMessage(
        tool_call_id=call_id,
        tool_name="bash",
        content=[TextContent(text=text * 60)],
        is_error=False,
        timestamp=2,
    )


async def test_naive_overflow_prune_trims_single_user_turn_by_atomic_steps():
    """Single-UserMessage transcripts prune oldest atomic (assistant + tool_results) steps."""
    sys_msg = SystemMessage(content="system prompt", timestamp=0)
    anchor = UserMessage(content="please investigate the repo", timestamp=1)
    messages = [sys_msg, anchor]
    for i in range(6):
        messages.append(_assistant_with_tool(f"c{i}"))
        messages.append(_tool_result(f"c{i}"))

    pruned = await naive_overflow_prune(messages, context_window=800)

    assert len(pruned) < len(messages)
    assert pruned[0] is sys_msg
    assert pruned[1] is anchor
    # Newest step survives.
    assert pruned[-2:] == messages[-2:]

    # Atomic pairing: every remaining ToolCall has its matching ToolResultMessage.
    call_ids = [
        block.id
        for msg in pruned
        if isinstance(msg, AssistantMessage)
        for block in msg.content
        if isinstance(block, ToolCall)
    ]
    result_ids = [
        msg.tool_call_id
        for msg in pruned
        if isinstance(msg, ToolResultMessage)
    ]
    assert call_ids == result_ids
    assert len(call_ids) >= 1


async def test_context_guard_resets_last_usage_on_context_compacted():
    """After context_compacted, ContextGuard.transform must not prune freshly compacted messages."""
    guard = ContextGuard(context_window=1000)
    high_usage_msg = AssistantMessage(
        content=[TextContent(text="ok")],
        provider="p",
        model="m",
        usage=Usage(input=950, output=40),
        stop_reason="stop",
        timestamp=1,
    )
    guard.on_event(AgentEvent(type="message_end", message=high_usage_msg))
    assert guard.last_usage is not None

    guard.on_event(
        AgentEvent(
            type="context_compacted",
            compaction=CompactionNotice(
                reason="auto", before_messages=10, after_messages=3, dropped_messages=7
            ),
        )
    )
    assert guard.last_usage is None

    sys_msg = SystemMessage(content="sys", timestamp=0)
    summary = UserMessage(content="summary", timestamp=1)
    recent = AssistantMessage(
        content=[TextContent(text="recent")],
        provider="p",
        model="m",
        usage=Usage(),
        stop_reason="stop",
        timestamp=2,
    )
    compacted = [sys_msg, summary, recent]
    transformed = await guard.transform(compacted)
    assert transformed == compacted


async def test_context_guard_keeps_usage_dialect_across_provider_switch():
    guard = ContextGuard(context_window=2000, api="anthropic-messages")
    high = AssistantMessage(
        content=[TextContent(text="done")],
        provider="kimi",
        model="kimi-k2-thinking",
        usage=Usage(input=100, cache_read=1800, cache_write=100, output=50),
        stop_reason="stop",
        timestamp=1,
    )
    guard.on_event(AgentEvent(type="message_end", message=high))
    guard.api = "openai-completions"
    messages = [
        UserMessage(content="first " * 40, timestamp=1),
        AssistantMessage(
            content=[TextContent(text="ok")],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="stop",
            timestamp=2,
        ),
        UserMessage(content="second " * 40, timestamp=3),
        AssistantMessage(
            content=[TextContent(text="ok")],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="stop",
            timestamp=4,
        ),
    ]
    assert guard.last_usage_api == "anthropic-messages"
    assert len(await guard.transform(messages)) < len(messages)
