"""Tests for zenagent.subagent.runtime (sanitize, construct_child, run_child)."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from zenagent.agent.agent import Agent
from zenagent.events import AssistantEvent, CompactionNotice
from zenagent.providers.catalog import Model
from zenagent.providers.compat import CompatFlags
from zenagent.subagent.config import SubagentRuntimeConfig
from zenagent.subagent.registry import SubagentManager
from zenagent.subagent.runtime import (
    construct_child,
    run_child,
    sanitize_resumed_messages,
)
from zenagent.subagent.store import SubagentStore
from zenagent.types import (
    AssistantMessage,
    Cost,
    TextContent,
    ToolCall,
    ToolResultMessage,
    Usage,
    UserMessage,
)


def _dummy_model() -> Model:
    return Model(
        id="test-model",
        provider="anthropic",
        api="anthropic-messages",
        base_url="https://example.invalid",
        context_window=32000,
        max_tokens=4096,
        reasoning=False,
        cost=Cost(input=0.0, output=0.0, cache_read=0.0, cache_write=0.0),
        compat=CompatFlags(),
    )


def _assistant_msg(
    text: str = "",
    tool_calls: list[ToolCall] | None = None,
) -> AssistantMessage:
    content: list[Any] = []
    if text:
        content.append(TextContent(text=text))
    if tool_calls:
        content.extend(tool_calls)
    return AssistantMessage(
        content=content,
        provider="anthropic",
        model="test-model",
        usage=Usage(input=10, output=5),
        stop_reason="tool_use" if tool_calls else "stop",
        timestamp=1000,
    )


def test_sanitize_resumed_messages_closes_dangling_tool_calls():
    tc1 = ToolCall(id="tc_1", name="read_file", arguments={"path": "a.py"})
    tc2 = ToolCall(id="tc_2", name="grep", arguments={"pattern": "foo"})
    messages = [
        UserMessage(content="check files", timestamp=900),
        _assistant_msg(tool_calls=[tc1, tc2]),
        ToolResultMessage(
            tool_call_id="tc_1",
            tool_name="read_file",
            content=[TextContent(text="contents")],
            is_error=False,
            timestamp=1010,
        ),
    ]

    sanitized = sanitize_resumed_messages(messages)

    assert len(sanitized) == 4
    assert len(messages) == 3  # does not mutate input
    tail = sanitized[-1]
    assert isinstance(tail, ToolResultMessage)
    assert tail.tool_call_id == "tc_2"
    assert tail.tool_name == "grep"
    assert tail.is_error is True


@pytest.mark.asyncio
async def test_run_child_feeds_watchdog_and_records_compaction(tmp_path: Path):
    session_file = tmp_path / "sess.jsonl"
    session_file.write_text("", encoding="utf-8")
    store = SubagentStore(session_file)
    model = _dummy_model()

    # Build a stream_fn that triggers a slow turn (longer than idle_timeout_s if not
    # touched), emits deltas that feed the watchdog, and triggers mid-run compaction.
    turn_counter = 0

    async def stream_fn(_model, _messages, _tools, _options):
        nonlocal turn_counter
        turn_counter += 1
        if turn_counter == 1:
            msg = _assistant_msg(
                tool_calls=[ToolCall(id="tc_1", name="echo", arguments={})]
            )
            yield AssistantEvent(type="start", partial=msg)
            await asyncio.sleep(0.06)
            yield AssistantEvent(type="text_delta", delta="thinking...", partial=msg)
            await asyncio.sleep(0.06)
            yield AssistantEvent(type="done", reason="tool_use", partial=msg)
        else:
            msg = _assistant_msg(text="all done after compaction")
            yield AssistantEvent(type="start", partial=msg)
            await asyncio.sleep(0.06)
            yield AssistantEvent(type="done", reason="stop", partial=msg)

    async def compact_context(messages, _usage):
        # Shrink transcript to 1 summary message
        return [UserMessage(content="compacted summary", timestamp=2000)]

    from zenagent.agent.protocol import AgentTool, ToolResultAgent

    async def _echo_exec(_tool_call_id, _args, _ctx):
        return ToolResultAgent(content=[TextContent(text="echoed")])

    echo_tool = AgentTool(
        name="echo",
        description="echo",
        parameters={"type": "object", "properties": {}},
        execute=_echo_exec,
        approval="read",
    )

    child = construct_child(
        model=model,
        api_key="k",
        thinking=None,
        stream_fn=stream_fn,
        system_prompt="sys",
        child_tools=[echo_tool],
        artifact_sink=None,
        before_tool_call=None,
        compact_context=compact_context,
    )
    config = SubagentRuntimeConfig(
        idle_timeout_s=0.10,  # shorter than total run (~0.18s), so only survives if touched!
        timeout_s=5,
        wind_down_grace_s=1,
    )
    manager = SubagentManager()
    run = manager.register_sync("call_compact_1", "compactor", model.id)

    envelope, details = await run_child(
        child=child,
        prompt_body="do work",
        name="compactor",
        call_id="call_compact_1",
        store=store,
        started=time.monotonic(),
        config=config,
        on_update=None,
        run=run,
    )

    assert details["status"] == "ok"
    assert "all done after compaction" in envelope
    replayed = store.load("call_compact_1")
    assert replayed is not None
    # First message in replayed transcript is the compaction summary, followed by turn 2 assistant msg
    assert len(replayed) == 2
    assert isinstance(replayed[0], UserMessage)
    assert replayed[0].content == "compacted summary"
    assert isinstance(replayed[1], AssistantMessage)


@pytest.mark.asyncio
async def test_run_child_inherits_retries_and_limits_and_reports_id_in_envelope(
    tmp_path: Path,
):
    store = SubagentStore(None)  # memory-only
    model = _dummy_model()

    async def stream_fn(_model, _messages, _tools, _options):
        msg = _assistant_msg(text="finished cleanly")
        yield AssistantEvent(type="start", partial=msg)
        yield AssistantEvent(type="done", reason="stop", partial=msg)

    config = SubagentRuntimeConfig(
        idle_timeout_s=10,
        timeout_s=30,
        wind_down_grace_s=5,
        retries=3,
        loop_guard_threshold=9,
        max_result_bytes=12345,
    )
    child = construct_child(
        model=model,
        api_key="k",
        thinking=None,
        stream_fn=stream_fn,
        system_prompt="sys",
        child_tools=[],
        artifact_sink=None,
        before_tool_call=None,
        retries=config.retries,
        loop_guard_threshold=config.loop_guard_threshold,
        max_result_bytes=config.max_result_bytes,
    )
    assert isinstance(child, Agent)
    assert child.retries == 3
    assert child.loop_guard_threshold == 9
    assert child.max_result_bytes == 12345

    manager = SubagentManager()
    run = manager.register_sync("call_id_1", "checker", model.id)
    envelope, details = await run_child(
        child=child,
        prompt_body="hello",
        name="checker",
        call_id="call_id_1",
        store=store,
        started=time.monotonic(),
        config=config,
        on_update=None,
        run=run,
    )

    assert '<subagent-result id="sub_1" call_id="call_id_1"' in envelope
    assert details["status"] == "ok"
    assert details["subagent_id"] == "sub_1"
    # CompactionNotice imported to verify event type compatibility if needed
    assert CompactionNotice is not None


@pytest.mark.asyncio
async def test_construct_child_mid_run_compaction_resets_context_guard_usage():
    """After mid-run compaction on a child with high prior usage, next turn's transform_context does not prune."""
    model = _dummy_model()
    model.context_window = 1000
    seen_message_counts: list[int] = []
    compacted_calls = 0

    async def compact_context(messages, _usage):
        nonlocal compacted_calls
        compacted_calls += 1
        return [
            messages[0],
            _assistant_msg(tool_calls=[ToolCall(id="tc_prev", name="echo", arguments={})]),
            ToolResultMessage(
                tool_call_id="tc_prev",
                tool_name="echo",
                content=[TextContent(text="prev")],
                is_error=False,
                timestamp=1500,
            ),
            UserMessage(content="compacted summary", timestamp=2000),
        ]

    turn = 0

    async def stream_fn(_model, messages, _tools, _options):
        nonlocal turn
        turn += 1
        seen_message_counts.append(len(messages))
        if turn == 1:
            # First turn reports very high usage (95% of 1000 window) with a tool call
            # so compaction runs after turn 1, and then turn 2 runs.
            msg = AssistantMessage(
                content=[ToolCall(id="tc_c1", name="echo", arguments={})],
                provider="anthropic",
                model="test-model",
                usage=Usage(input=950, output=40),
                stop_reason="tool_use",
                timestamp=1000,
            )
            yield AssistantEvent(type="start", partial=msg)
            yield AssistantEvent(type="done", reason="tool_use", partial=msg)
        else:
            msg = _assistant_msg(text="done after compact")
            yield AssistantEvent(type="start", partial=msg)
            yield AssistantEvent(type="done", reason="stop", partial=msg)

    from zenagent.agent.protocol import AgentTool, ToolResultAgent

    async def _echo(_cid, _args, _abort, _on_update=None):
        return ToolResultAgent(content=[TextContent(text="ok")])

    echo_tool = AgentTool(
        name="echo",
        description="echo",
        parameters={"type": "object", "properties": {}},
        execute=_echo,
        approval="read",
    )

    child = construct_child(
        model=model,
        api_key="k",
        thinking=None,
        stream_fn=stream_fn,
        system_prompt="sys",
        child_tools=[echo_tool],
        artifact_sink=None,
        before_tool_call=None,
        compact_context=compact_context,
    )
    await child.prompt("go")

    assert compacted_calls == 1
    # Turn 2 sees SystemMessage + 4 compacted messages (not pruned down)
    assert seen_message_counts[1] == 5


def test_subagent_recorder_snapshot_exposes_winding_down():
    from zenagent.subagent.runtime import _SubagentRecorder
    from zenagent.subagent.watchdog import SubagentWatchdog

    watchdog = SubagentWatchdog(
        idle_timeout_s=10.0,
        wall_timeout_s=10.0,
        wind_down_grace_s=1.0,
        on_steer=lambda _m: None,
        on_abort=lambda: None,
    )
    recorder = _SubagentRecorder(
        store=SubagentStore(None),
        call_id="c_snap",
        name="snap",
        model="anthropic/test-model",
        messages=list,
        on_update=None,
        get_observer=lambda: None,
        watchdog=watchdog,
    )
    assert recorder.snapshot()["winding_down"] is False
    watchdog._state = "winding_down"
    assert recorder.snapshot()["winding_down"] is True
