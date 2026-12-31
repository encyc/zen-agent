"""Tests for zenagent.context_pipeline."""

from zenagent.context_pipeline import (
    PRUNE_TARGET,
    PRUNE_TRIGGER,
    ContextGuard,
    ContextPipeline,
    naive_overflow_prune,
    token_estimate,
)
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


def _assistant(text: str = "ok", *, usage: Usage | None = None) -> AssistantMessage:
    return AssistantMessage(
        content=[TextContent(text=text)],
        provider="p",
        model="m",
        usage=usage or Usage(),
        stop_reason="stop",
        timestamp=1,
    )


def test_constants_and_compat_alias():
    assert PRUNE_TRIGGER == 0.85
    assert PRUNE_TARGET == 0.70
    assert ContextGuard is ContextPipeline


async def test_cjk_heavy_transcript_triggers_overflow_prune():
    """Review Focus #1: CJK tokens are ~1/char, not len(json)//4."""
    sys_msg = SystemMessage(content="系统提示", timestamp=0)
    messages = [
        sys_msg,
        UserMessage(content="中" * 300, timestamp=1),
        _assistant("答" * 200),
        UserMessage(content="新问题", timestamp=2),
        _assistant("新回答"),
    ]
    assert token_estimate(messages) > 500
    pruned = await naive_overflow_prune(messages, context_window=500)
    assert len(pruned) < len(messages)
    assert pruned[0] is sys_msg
    assert pruned[-2:] == messages[-2:]


async def test_stages_run_in_order_before_overflow_prune():
    """Review Focus #2: sync + async stages execute before prune."""
    order: list[str] = []

    def shrink_sync(msgs: list):
        order.append("sync")
        return [msgs[0], *msgs[-2:]]

    async def tag_async(msgs: list):
        order.append("async")
        return list(msgs)

    pipeline = ContextPipeline(
        context_window=500,
        api="openai-completions",
        stages=[shrink_sync, tag_async],
    )
    messages = [
        SystemMessage(content="sys", timestamp=0),
        UserMessage(content="x" * 2000, timestamp=1),
        _assistant("y" * 2000),
        UserMessage(content="last", timestamp=2),
        _assistant("done"),
    ]
    out = await pipeline.transform(messages)
    assert order == ["sync", "async"]
    assert len(out) == 3
    assert out[0].content == "sys"
    assert out[-2:] == messages[-2:]


def test_set_model_preserves_last_usage_dialect():
    """Review Focus #3: cross-provider switch keeps last_usage & last_usage_api."""
    pipeline = ContextPipeline(context_window=4000, api="anthropic-messages")
    usage = Usage(input=100, cache_read=1800, cache_write=100, output=50)
    pipeline.on_event(AgentEvent(type="message_end", message=_assistant(usage=usage)))

    pipeline.set_model(8000, "openai-completions")

    assert pipeline.context_window == 8000
    assert pipeline.api == "openai-completions"
    assert pipeline.last_usage is usage
    assert pipeline.last_usage_api == "anthropic-messages"
    assert pipeline.effective_usage_api() == "anthropic-messages"
    assert pipeline.occupancy() == 2050


def test_sync_transcript_clears_stale_usage_when_no_assistant():
    """Review Focus #4: empty or assistant-free transcript resets usage."""
    pipeline = ContextPipeline(context_window=2000, api="anthropic-messages")
    pipeline.on_event(
        AgentEvent(type="message_end", message=_assistant(usage=Usage(input=900)))
    )
    assert pipeline.last_usage is not None

    pipeline.sync_transcript([])
    assert pipeline.last_usage is None
    assert pipeline.last_usage_api == ""
    assert pipeline.effective_usage_api() == "anthropic-messages"

    pipeline.on_event(
        AgentEvent(type="message_end", message=_assistant(usage=Usage(input=500)))
    )
    pipeline.sync_transcript([UserMessage(content="only user", timestamp=1)])
    assert pipeline.last_usage is None
    assert pipeline.last_usage_api == ""


def test_sync_transcript_uses_resolve_api_and_reset_usage():
    pipeline = ContextPipeline(context_window=2000, api="openai-completions")
    usage = Usage(input=100, cache_read=700, cache_write=50, output=20)
    msg = _assistant(usage=usage)
    pipeline.sync_transcript(
        [UserMessage(content="hi", timestamp=1), msg],
        resolve_api=lambda _m: "anthropic-messages",
    )
    assert pipeline.last_usage is usage
    assert pipeline.last_usage_api == "anthropic-messages"
    assert pipeline.occupancy([UserMessage(content="hi", timestamp=1), msg]) == 870

    pipeline.reset_usage()
    assert pipeline.last_usage is None
    assert pipeline.last_usage_api == ""


def test_on_event_resets_usage_on_context_compacted():
    pipeline = ContextPipeline(context_window=2000, api="openai-completions")
    pipeline.on_event(
        AgentEvent(type="message_end", message=_assistant(usage=Usage(input=1800)))
    )
    assert pipeline.last_usage is not None

    pipeline.on_event(
        AgentEvent(
            type="context_compacted",
            compaction=CompactionNotice(
                reason="auto", before_messages=10, after_messages=3, dropped_messages=7
            ),
        )
    )
    assert pipeline.last_usage is None
    assert pipeline.last_usage_api == ""


async def test_naive_overflow_prune_preserves_atomic_tool_pairs():
    sys_msg = SystemMessage(content="sys", timestamp=0)
    anchor = UserMessage(content="investigate", timestamp=1)
    messages = [sys_msg, anchor]
    for i in range(6):
        messages.append(
            AssistantMessage(
                content=[
                    TextContent(text="think " * 40),
                    ToolCall(id=f"c{i}", name="bash", arguments={"cmd": "echo " * 20}),
                ],
                provider="p",
                model="m",
                usage=Usage(),
                stop_reason="tool_use",
                timestamp=1,
            )
        )
        messages.append(
            ToolResultMessage(
                tool_call_id=f"c{i}",
                tool_name="bash",
                content=[TextContent(text="out " * 60)],
                is_error=False,
                timestamp=2,
            )
        )

    pruned = await naive_overflow_prune(messages, context_window=800)
    assert pruned[0] is sys_msg
    assert pruned[1] is anchor
    assert pruned[-2:] == messages[-2:]
    call_ids = [
        b.id
        for m in pruned
        if isinstance(m, AssistantMessage)
        for b in m.content
        if isinstance(b, ToolCall)
    ]
    result_ids = [m.tool_call_id for m in pruned if isinstance(m, ToolResultMessage)]
    assert call_ids == result_ids


def test_config_reexports_are_identical_objects():
    """Review Focus #5: zenagent.config keeps identity-equal compat exports."""
    import zenagent.config as cfg
    import zenagent.context_pipeline as cp

    assert cfg.ContextGuard is cp.ContextGuard
    assert cfg.ContextPipeline is cp.ContextPipeline
    assert cfg.PRUNE_TRIGGER == cp.PRUNE_TRIGGER
    assert cfg.PRUNE_TARGET == cp.PRUNE_TARGET
    assert cfg.naive_overflow_prune is cp.naive_overflow_prune
    assert cfg.token_estimate is cp.token_estimate


async def test_shrinking_stage_prevents_stale_last_usage_from_pruning():
    """Shrinking stages must be re-measured without stale pre-stage last_usage."""
    sys_msg = SystemMessage(content="sys", timestamp=0)
    messages = [
        sys_msg,
        UserMessage(content="detour " * 200, timestamp=1),
        _assistant("ok " * 200, usage=Usage(input=950, output=20)),
        UserMessage(content="follow up", timestamp=2),
        _assistant("done", usage=Usage(input=960, output=10)),
    ]

    def drop_detour(msgs: list):
        return [msgs[0], *msgs[3:]]

    pipeline = ContextPipeline(
        context_window=1000,
        api="openai-completions",
        stages=[drop_detour],
    )
    pipeline.on_event(AgentEvent(type="message_end", message=messages[-1]))

    out = await pipeline.transform(messages)
    assert out == [sys_msg, *messages[3:]]
    # Cached usage remains untouched for external observers.
    assert pipeline.last_usage is messages[-1].usage

    # In-place payload shrinking (same message count) must also re-measure.
    def stub_old_payload(msgs: list):
        return [
            msgs[0],
            UserMessage(content="stub", timestamp=1),
            _assistant("stub"),
            *msgs[3:],
        ]

    in_place = ContextPipeline(
        context_window=1000,
        api="openai-completions",
        stages=[stub_old_payload],
    )
    in_place.on_event(AgentEvent(type="message_end", message=messages[-1]))
    out_in_place = await in_place.transform(messages)
    assert len(out_in_place) == len(messages)


