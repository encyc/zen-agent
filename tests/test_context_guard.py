"""Tests for step-level pruning in ``zenagent.config.naive_overflow_prune``."""

from zenagent.config import naive_overflow_prune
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
