"""ChatController: streaming into view models, follow-up queue, steer, abort."""

import asyncio

import pytest
from conftest import text_stream

from zenagent.app.chat import ChatController
from zenagent.app.compaction_chat import CompactionRefused
from zenagent.events import AgentEvent, AssistantEvent
from zenagent.i18n import t
from zenagent.types import AssistantMessage, TextContent, Usage, UserMessage


def gated_stream(gate: asyncio.Event, started: asyncio.Event | None = None):
    async def stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[TextContent(text="")],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        if started is not None:
            started.set()
        await gate.wait()
        partial.content[0].text = "done"
        partial.stop_reason = "stop"
        yield AssistantEvent(
            type="text_delta", partial=partial, content_index=0, delta="done"
        )
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    return stream


async def test_submit_streams_and_second_submit_queues(runtime_factory):
    gate = asyncio.Event()
    started = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate, started))
    changes: list[int] = []
    chat = ChatController(runtime, on_change=lambda: changes.append(1))

    task = asyncio.create_task(chat.submit("hi"))
    await asyncio.wait_for(started.wait(), timeout=5.0)
    assert chat.status.running is True

    await chat.submit("follow up")  # running → queued
    assert chat.status.follow_ups == 1

    gate.set()
    await task

    async def _wait_drained() -> None:
        while chat.status.follow_ups > 0 or chat.status.running:
            await asyncio.sleep(0.01)

    await asyncio.wait_for(_wait_drained(), timeout=5.0)

    assert changes
    assert chat.status.follow_ups == 0
    assert chat.transcript[0].text == "hi"
    assert chat.transcript[1].text == "done"


async def test_status_reports_cache_write_and_last_turn_timing(runtime_factory):
    async def stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[],
            provider="p",
            model="m",
            usage=Usage(input=100, output=20, cache_read=60, cache_write=40),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        await asyncio.sleep(0.02)
        partial.content = [TextContent(text="hi")]
        partial.stop_reason = "stop"
        yield AssistantEvent(
            type="text_delta", partial=partial, content_index=0, delta="hi"
        )
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    runtime = await runtime_factory(stream_fn=stream)
    chat = ChatController(runtime)
    await chat.submit("hi")
    await chat.wait_for_idle()

    status = chat.status
    assert status.cache_write == 40
    assert status.turn_ms >= 15 and status.turn_output_tokens == 20


def failing_stream(message: str | None = "provider exploded"):
    async def stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="error",
            timestamp=0,
            error_message=message,
        )
        yield AssistantEvent(type="start", partial=partial)
        yield AssistantEvent(type="error", partial=partial, reason="error")

    return stream


def error_then_text_stream():
    calls = 0

    async def stream(model, messages, tools, options):
        nonlocal calls
        calls += 1
        if calls == 1:
            partial = AssistantMessage(
                content=[],
                provider="p",
                model="m",
                usage=Usage(),
                stop_reason="error",
                timestamp=0,
                error_message="boom",
            )
            yield AssistantEvent(type="start", partial=partial)
            yield AssistantEvent(type="error", partial=partial, reason="error")
            return
        partial = AssistantMessage(
            content=[TextContent(text="ok")],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        partial.stop_reason = "stop"
        yield AssistantEvent(
            type="text_delta", partial=partial, content_index=0, delta="ok"
        )
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    return stream


async def test_status_reports_a_provider_error_after_a_failed_run(runtime_factory):
    runtime = await runtime_factory(stream_fn=failing_stream())
    chat = ChatController(runtime)
    await chat.submit("hi")
    await chat.wait_for_idle()

    # Unclassifiable provider text keeps the generic provider headline with
    # the raw detail as evidence (app/error_notice.py).
    assert chat.status.last_error == f"{t('notice.error.provider')} ｜ provider exploded"


async def test_a_provider_error_is_classified_into_an_actionable_notice(runtime_factory):
    runtime = await runtime_factory(
        stream_fn=failing_stream(
            "HTTPStatusError: Client error '402 Payment Required' for url "
            "'https://api.deepseek.com/chat/completions': Insufficient Balance"
        )
    )
    chat = ChatController(runtime)
    await chat.submit("hi")
    await chat.wait_for_idle()

    assert chat.status.last_error.startswith(t("notice.error.balance"))


async def test_an_unexpected_crash_surfaces_as_a_bug_notice(runtime_factory, monkeypatch):
    runtime = await runtime_factory(stream_fn=failing_stream())

    async def broken_prompt(text, images=None):
        raise RuntimeError("boom bug")

    monkeypatch.setattr(runtime.agent, "prompt", broken_prompt)
    chat = ChatController(runtime)
    await chat.submit("hi")
    await chat.wait_for_idle()

    # A bug escaping the loop must never be a silent stop: name it and point
    # at the issue tracker, with the exception kept for reproduction.
    assert chat.status.last_error.startswith(t("notice.error.bug"))
    assert "RuntimeError" in chat.status.last_error


async def test_submit_clears_the_previous_error(runtime_factory):
    runtime = await runtime_factory(stream_fn=error_then_text_stream())
    chat = ChatController(runtime)
    await chat.submit("first")
    await chat.wait_for_idle()
    assert chat.status.last_error == f"{t('notice.error.provider')} ｜ boom"

    await chat.submit("second")
    await chat.wait_for_idle()
    assert chat.status.last_error == ""


async def test_dequeue_follow_up_takes_the_last_queued_message(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.queue_follow_up("one")
    chat.queue_follow_up("two")
    assert chat.dequeue_follow_up() == "two"
    assert chat.status.follow_ups == 1
    assert chat.dequeue_follow_up() == "one"
    assert chat.dequeue_follow_up() is None

    gate.set()
    await task


async def test_compact_now_stays_in_the_same_session(runtime_factory, capsys):
    from conftest import sequenced_stream

    from zenagent.app.sessions import records

    runtime = await runtime_factory(stream_fn=sequenced_stream(["hi", "summary text"]))
    chat = ChatController(runtime)
    await chat.submit("hello")
    await chat.wait_for_idle()
    old_path = runtime.session.path

    message = await chat.compact_now()

    assert message and "compacted" in message
    assert runtime.session.path == old_path, "compaction keeps the session identity"
    assert len(runtime.agent.messages) == 1  # the summary replaces the pair
    # Replay returns the summary segment; the file keeps the full history.
    cut = records.open_session(old_path)
    assert cut.load() == runtime.agent.messages
    # The transcript keeps the pre-compaction rows with one divider mid-stream,
    # then the summary.
    kinds = [view.kind for view in chat.transcript]
    assert kinds == ["user", "assistant", "divider", "user"]
    assert chat.take_notices() == [], "the divider is a transcript view now"
    assert capsys.readouterr().out == "", "the TUI controller must never print"


async def test_compact_now_refuses_while_streaming(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("hi"))
    await asyncio.sleep(0.05)

    # A manual compaction says why it refused; the frontend shows that line.
    # (The automatic path still answers None — see test_app_commands.)
    with pytest.raises(CompactionRefused) as refused:
        await chat.compact_now()
    assert str(refused.value) == t("cmdmsg.compact_busy")

    gate.set()
    await task
    await chat.wait_for_idle()


async def test_auto_compaction_runs_after_a_turn(runtime_factory, monkeypatch):
    from conftest import sequenced_stream

    import zenagent.app.chat as chat_module

    monkeypatch.setattr(chat_module, "should_auto_compact", lambda *a, **k: True)
    runtime = await runtime_factory(stream_fn=sequenced_stream(["hi", "summary text"]))
    chat = ChatController(runtime)

    await chat.submit("hello")
    await chat.wait_for_idle()

    kinds = [view.kind for view in chat.transcript]
    assert kinds.count("divider") == 1


def image_block():
    from zenagent.types import ImageContent

    return ImageContent(data="aGk=", mime_type="image/png")


async def test_submit_during_auto_compaction_is_queued_not_lost(
    runtime_factory, monkeypatch
):
    from conftest import sequenced_stream

    import zenagent.app.chat as chat_module
    import zenagent.app.compaction_chat as compaction_module

    real_compact = compaction_module.compact
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_compact(agent, session, stream_fn=None, **kwargs):
        started.set()
        await release.wait()
        return await real_compact(agent, session, stream_fn, **kwargs)

    monkeypatch.setattr(compaction_module, "compact", slow_compact)
    calls = {"n": 0}

    def first_turn_only(usage, window, threshold=None, **kwargs):
        calls["n"] += 1
        return calls["n"] == 1

    monkeypatch.setattr(chat_module, "should_auto_compact", first_turn_only)
    runtime = await runtime_factory(
        stream_fn=sequenced_stream(["first answer", "summary text", "second answer"])
    )
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.wait_for(started.wait(), timeout=5)

    assert chat.status.running is True, "compaction must keep the controller busy"
    await chat.submit("second")
    assert chat.status.follow_ups == 1, "submit during compaction is queued"

    release.set()
    await task
    await chat.wait_for_idle()

    prompts = [
        message.content
        for message in runtime.agent.messages
        if message.to_json()["role"] == "user"
    ]
    assert any("second" in str(prompt) for prompt in prompts), (
        "the queued turn must run"
    )
    assert chat.status.follow_ups == 0


async def test_auto_compaction_waits_for_queued_follow_ups(
    runtime_factory, monkeypatch
):
    import zenagent.app.chat as chat_module

    gate = asyncio.Event()
    requests: list[list] = []

    async def stream(model, messages, tools, options):
        requests.append(list(messages))
        partial = AssistantMessage(
            content=[TextContent(text=f"answer{len(requests)}")],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        if len(requests) == 1:
            await gate.wait()
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    monkeypatch.setattr(chat_module, "should_auto_compact", lambda *a, **k: True)
    runtime = await runtime_factory(stream_fn=stream)
    chat = ChatController(runtime)

    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)
    chat.queue_follow_up("second")
    gate.set()
    await task
    await chat.wait_for_idle()

    # The queued turn runs on the *uncompacted* transcript; compression comes after.
    queued_request = requests[1]
    roles = [message.to_json()["role"] for message in queued_request]
    assert roles[-3:] == ["user", "assistant", "user"]
    flat = [str(getattr(message, "content", "")) for message in queued_request]
    assert not any("此前会话摘要" in text for text in flat)
    assert len(requests) == 3, "summarizer runs only after the queue is drained"


async def test_queued_prompt_carries_its_attachments(runtime_factory):
    gate = asyncio.Event()
    requests: list[list] = []

    async def stream(model, messages, tools, options):
        requests.append(list(messages))
        partial = AssistantMessage(
            content=[TextContent(text=f"answer{len(requests)}")],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        if len(requests) == 1:
            await gate.wait()
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    runtime = await runtime_factory(stream_fn=stream)
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.attach_image(image_block())
    await chat.submit("queued with image")  # running → queued, must keep the image
    gate.set()
    await task
    await chat.wait_for_idle()

    user = requests[-1][-1]
    assert user.to_json()["role"] == "user"
    assert any(block.to_json()["type"] == "image" for block in user.content)
    assert chat.attachments == []


async def test_clear_drops_pending_attachments(runtime_factory):
    runtime = await runtime_factory()
    chat = ChatController(runtime)
    chat.attach_image(image_block())

    chat.clear()

    assert chat.attachments == []


async def test_cache_hit_ratio_uses_provider_usage_semantics(runtime_factory):
    async def stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[TextContent(text="hi")],
            provider="p",
            model="m",
            usage=Usage(input=1000, output=5, cache_read=750),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    runtime = await runtime_factory(stream_fn=stream)  # deepseek-flash: OpenAI-style
    chat = ChatController(runtime)
    await chat.submit("hi")
    await chat.wait_for_idle()

    assert chat.status.cache_hit_ratio == pytest.approx(0.75)


async def test_context_usage_follows_the_transcript_not_a_stale_guard(runtime_factory):
    """Undo/retry truncate the transcript while the guard keeps the old usage;
    the newest assistant turn is the request that sized the context, not the
    sum of every turn (or a turn that was just removed)."""
    runtime = (
        await runtime_factory()
    )  # deepseek-flash: OpenAI-style input includes cache
    runtime.agent.replace_messages(
        [
            UserMessage(content="one", timestamp=1),
            AssistantMessage(
                content=[TextContent(text="a")],
                provider="p",
                model="m",
                usage=Usage(input=500, output=50, cache_read=400),
                stop_reason="stop",
                timestamp=2,
            ),
            UserMessage(content="two", timestamp=3),
            AssistantMessage(
                content=[TextContent(text="b")],
                provider="p",
                model="m",
                usage=Usage(input=900, output=30, cache_read=800),
                stop_reason="stop",
                timestamp=4,
            ),
        ]
    )
    runtime.guard.last_usage = Usage(input=999_999)
    chat = ChatController(runtime)

    assert chat.status.context_used == 930
    assert chat.status.input_tokens == 1400, "session totals stay cumulative"


async def test_context_usage_counts_anthropic_cache_buckets(runtime_factory):
    """Anthropic reports uncached input separately; the prompt also holds the
    cache read/write buckets, so occupancy must add them back."""
    runtime = await runtime_factory()
    runtime.agent.model.api = "anthropic-messages"
    runtime.agent.replace_messages(
        [
            UserMessage(content="hi", timestamp=1),
            AssistantMessage(
                content=[TextContent(text="ok")],
                provider="p",
                model="m",
                usage=Usage(input=100, output=20, cache_read=700, cache_write=180),
                stop_reason="stop",
                timestamp=2,
            ),
        ]
    )
    chat = ChatController(runtime)

    assert chat.status.context_used == 1000


async def test_tool_update_events_populate_card_progress(runtime_factory):
    """bash streams partial output; the controller must expose it on the card."""
    from zenagent.agent.loop import ToolResultAgent
    from zenagent.app.views import ToolCallView
    from zenagent.events import AgentEvent
    from zenagent.types import TextContent

    runtime = await runtime_factory()
    changes: list[int] = []
    chat = ChatController(runtime, on_change=lambda: changes.append(1))

    chat._on_event(
        AgentEvent(
            type="tool_execution_start",
            tool_call_id="t1",
            tool_name="bash",
            args={"command": "make"},
        )
    )
    chat._on_event(
        AgentEvent(
            type="tool_execution_update",
            tool_call_id="t1",
            tool_name="bash",
            args={"command": "make"},
            partial_result=ToolResultAgent(
                content=[TextContent(text="compiling\nlinking 2 files")]
            ),
        )
    )

    card = chat.transcript[-1]
    assert isinstance(card, ToolCallView)
    assert card.progress == "linking 2 files"
    assert changes, "frontends must be notified about streamed progress"


async def test_tool_update_after_the_call_finished_is_ignored(runtime_factory):
    from zenagent.agent.loop import ToolResultAgent
    from zenagent.app.views import ToolCallView
    from zenagent.events import AgentEvent
    from zenagent.types import TextContent

    runtime = await runtime_factory()
    chat = ChatController(runtime)
    chat._on_event(
        AgentEvent(
            type="tool_execution_start",
            tool_call_id="t1",
            tool_name="bash",
            args={"command": "make"},
        )
    )
    chat._on_event(
        AgentEvent(
            type="tool_execution_end",
            tool_call_id="t1",
            tool_name="bash",
            args={"command": "make"},
            result=ToolResultAgent(content=[TextContent(text="done")]),
            is_error=False,
            duration_ms=5,
        )
    )
    chat._on_event(
        AgentEvent(
            type="tool_execution_update",
            tool_call_id="t1",
            tool_name="bash",
            args={"command": "make"},
            partial_result=ToolResultAgent(content=[TextContent(text="late")]),
        )
    )

    card = chat.transcript[-1]
    assert isinstance(card, ToolCallView)
    assert card.progress == ""


async def test_task_result_cost_is_surfaced_in_run_status(runtime_factory):
    from zenagent.agent.loop import ToolResultAgent
    from zenagent.app.chat import ChatController
    from zenagent.events import AgentEvent
    from zenagent.types import TextContent

    runtime = await runtime_factory()
    chat = ChatController(runtime)
    result = ToolResultAgent(
        content=[TextContent(text="<task-result …>")],
        details={"subagent_cost": 0.03, "subagent_tokens": 1500},
    )
    chat._on_event(
        AgentEvent(
            type="tool_execution_end",
            tool_call_id="t1",
            tool_name="subagent",
            result=result,
        )
    )
    status = chat.status
    assert status.subagent_cost == 0.03
    assert status.subagent_tokens == 1500


async def test_status_exposes_background_jobs(runtime_factory, monkeypatch):
    from zenagent.app.views import JobView

    runtime = await runtime_factory()
    chat = ChatController(runtime)

    class _Running:
        id = "bg_2"
        command = "pytest -q"
        status = "running"
        started_at = 20.0
        duration_ms = None
        exit_code = None

    class _Finished:
        id = "bg_1"
        command = "ls"
        status = "ok"
        started_at = 10.0
        duration_ms = 120
        exit_code = 0

    class _Manager:
        def list(self) -> list:
            return [_Finished(), _Running()]

    monkeypatch.setattr("zenagent.app.chat.get_job_manager", lambda: _Manager())

    views = chat.status.jobs

    assert [view.id for view in views] == ["bg_2", "bg_1"]
    assert all(isinstance(view, JobView) for view in views)
    assert views[1].duration_ms == 120


async def test_status_jobs_degrades_to_empty_without_a_loop(
    runtime_factory, monkeypatch
):
    runtime = await runtime_factory()
    chat = ChatController(runtime)

    def no_loop():
        raise RuntimeError("no running event loop")

    monkeypatch.setattr("zenagent.app.chat.get_job_manager", no_loop)

    assert chat.status.jobs == []


async def test_status_lists_task_subagents_with_the_active_one_first(runtime_factory):
    from zenagent.agent.loop import ToolResultAgent
    from zenagent.app.views import ToolCallView
    from zenagent.events import AgentEvent
    from zenagent.types import TextContent

    runtime = await runtime_factory()
    chat = ChatController(runtime)

    # A non-task tool must not show up in the subagent section.
    chat._on_event(
        AgentEvent(
            type="tool_execution_start",
            tool_call_id="t1",
            tool_name="bash",
            args={"command": "make"},
        )
    )
    chat._on_event(
        AgentEvent(
            type="tool_execution_end",
            tool_call_id="t1",
            tool_name="bash",
            args={"command": "make"},
            result=ToolResultAgent(content=[TextContent(text="done")]),
            is_error=False,
            duration_ms=5,
        )
    )
    chat._on_event(
        AgentEvent(
            type="tool_execution_start",
            tool_call_id="t2",
            tool_name="subagent",
            args={"prompt": "go", "name": "research"},
        )
    )
    chat._on_event(
        AgentEvent(
            type="tool_execution_end",
            tool_call_id="t2",
            tool_name="subagent",
            args={"prompt": "go", "name": "research"},
            result=ToolResultAgent(
                content=[TextContent(text="<task-result …>")],
                details={
                    "status": "ok",
                    "duration_ms": 18400,
                    "cost": 0.0031,
                    "tokens": 812,
                },
            ),
            is_error=False,
            duration_ms=18400,
        )
    )
    chat._on_event(
        AgentEvent(
            type="tool_execution_start",
            tool_call_id="t3",
            tool_name="subagent",
            args={"prompt": "again", "name": "scan"},
        )
    )

    status = chat.status

    assert [view.call_id for view in status.subagents] == ["t3", "t2"]
    active, done = status.subagents
    assert (active.status, active.name) == ("running", "scan")
    assert active.duration_ms >= 0
    assert (done.status, done.name, done.cost, done.tokens) == (
        "ok",
        "research",
        0.0031,
        812,
    )
    assert status.active_subagent == "t3"
    # A live card has no sidecar yet: its sidebar row is not clickable.
    assert active.has_transcript is False

    card = next(
        view
        for view in chat.transcript
        if isinstance(view, ToolCallView) and view.call_id == "t3"
    )
    assert card.started_at is not None


def _subagent_event(kind, name="research", **payload):
    return (kind, {"name": name, "model": "m", **payload})


def _child_events():
    from zenagent.events import AgentEvent
    from zenagent.types import AssistantMessage, Usage, UserMessage

    partial = AssistantMessage(
        content=[],
        provider="p",
        model="m",
        usage=Usage(),
        stop_reason="pending",
        timestamp=1,
    )
    return [
        AgentEvent(type="message_start", message=UserMessage("go", 0)),
        AgentEvent(type="message_start", message=partial),
        AgentEvent(
            type="tool_execution_start",
            tool_call_id="tc1",
            tool_name="read_file",
            args={"path": "a.py"},
        ),
        AgentEvent(type="message_end", message=partial),
    ]


async def test_subagent_events_build_a_live_read_only_transcript(runtime_factory):
    runtime = await runtime_factory()
    chat = ChatController(runtime)

    from zenagent.events import AgentEvent

    chat._on_event(
        AgentEvent(
            type="tool_execution_start",
            tool_call_id="c1",
            tool_name="subagent",
            args={"prompt": "go", "name": "research"},
        )
    )
    chat.on_subagent_event("c1", "start", {"name": "research", "model": "m"})
    for event in _child_events():
        chat.on_subagent_event("c1", "event", {"event": event})
    chat.on_subagent_event(
        "c1",
        "end",
        {
            "name": "research",
            "status": "ok",
            "duration_ms": 1000,
            "cost": 0.01,
            "tokens": 9,
        },
    )
    from zenagent.agent.loop import ToolResultAgent
    from zenagent.types import TextContent

    chat._on_event(
        AgentEvent(
            type="tool_execution_end",
            tool_call_id="c1",
            tool_name="subagent",
            args={"prompt": "go", "name": "research"},
            result=ToolResultAgent(
                content=[TextContent(text="<task-result …>")],
                details={
                    "status": "ok",
                    "duration_ms": 1000,
                    "cost": 0.01,
                    "tokens": 9,
                },
            ),
            is_error=False,
            duration_ms=1000,
        )
    )

    views = chat.subagent_transcript("c1")
    assert views is not None
    assert any(getattr(view, "call_id", "") == "tc1" for view in views)

    [entry] = chat.status.subagents
    assert (entry.call_id, entry.status, entry.has_transcript) == ("c1", "ok", True)
    assert entry.cost == 0.01


async def test_subagent_transcript_reads_the_session_sidecar_after_resume(
    runtime_factory,
):
    from zenagent.agent.loop import ToolResultAgent
    from zenagent.app.views import ToolCallView
    from zenagent.events import AgentEvent
    from zenagent.subagent.store import SubagentStore
    from zenagent.types import TextContent

    runtime = await runtime_factory()
    chat = ChatController(runtime)
    store = SubagentStore(chat._session_path())
    store.begin("c1", "research", "m")
    store.append("c1", [UserMessage("go", 0)])
    store.finish("c1", status="ok", duration_ms=18400, cost=0.0031, tokens=812)

    # Replayed history: the task card has no live details, only its call id.
    chat._on_event(
        AgentEvent(
            type="tool_execution_start",
            tool_call_id="c1",
            tool_name="subagent",
            args={"prompt": "go", "name": "research"},
        )
    )
    chat._on_event(
        AgentEvent(
            type="tool_execution_end",
            tool_call_id="c1",
            tool_name="subagent",
            args={"prompt": "go", "name": "research"},
            result=ToolResultAgent(content=[TextContent(text="<task-result …>")]),
            is_error=False,
            duration_ms=18400,
        )
    )

    views = chat.subagent_transcript("c1")
    assert views is not None and views[0].text == "go"

    [entry] = chat.status.subagents
    assert isinstance(chat.transcript[-1], ToolCallView)
    assert (entry.status, entry.cost, entry.tokens, entry.has_transcript) == (
        "ok",
        0.0031,
        812,
        True,
    )


async def test_sidebar_hides_transcripts_the_transcript_no_longer_references(
    runtime_factory,
):
    from zenagent.subagent.store import SubagentStore

    runtime = await runtime_factory()
    chat = ChatController(runtime)
    store = SubagentStore(chat._session_path())
    store.begin("ghost", "ghost", "m")
    store.finish("ghost", status="ok", duration_ms=1, cost=0.0, tokens=0)

    assert chat.status.subagents == []
    assert chat.subagent_transcript("ghost") is not None


async def test_status_exposes_a_context_composition_report(runtime_factory):
    runtime = await runtime_factory()
    chat = ChatController(runtime)

    report = chat.status.context

    assert report is not None
    assert report.total_tokens == report.prompt_tokens, (
        "no usage yet: total is the estimate"
    )
    assert report.window == runtime.agent.model.context_window
    assert report.measured is False, "no provider usage yet"
    ids = {item.id for item in report.slices}
    assert {"system", "tools"} <= ids
    assert any(item.chars > 0 for item in report.slices)


async def test_status_carries_git_facts(runtime_factory, monkeypatch):
    import zenagent.app.chat as chat_module
    from zenagent.app.git import GitStatus

    runtime = await runtime_factory()
    monkeypatch.setattr(
        chat_module,
        "git_status",
        lambda cwd=None: GitStatus(branch="main", staged=1, dirty=2, untracked=3),
    )
    chat = ChatController(runtime)
    status = chat.status
    assert status.git_branch == "main"
    assert (status.git_staged, status.git_dirty, status.git_untracked) == (1, 2, 3)


async def test_wait_result_cost_is_surfaced_in_run_status(runtime_factory):
    from zenagent.agent.loop import ToolResultAgent
    from zenagent.app.chat import ChatController
    from zenagent.events import AgentEvent
    from zenagent.types import TextContent

    runtime = await runtime_factory()
    chat = ChatController(runtime)
    collected = ToolResultAgent(
        content=[TextContent(text="<task-result …>")],
        details={"subagent_cost": 0.07, "subagent_tokens": 900},
    )
    chat._on_event(
        AgentEvent(
            type="tool_execution_end",
            tool_call_id="w1",
            tool_name="subagent_control",
            result=collected,
        )
    )
    status = chat.status
    assert status.subagent_cost == 0.07
    assert status.subagent_tokens == 900


async def test_task_dispatch_result_adds_no_spend(runtime_factory):
    from zenagent.agent.loop import ToolResultAgent
    from zenagent.app.chat import ChatController
    from zenagent.events import AgentEvent
    from zenagent.types import TextContent

    runtime = await runtime_factory()
    chat = ChatController(runtime)
    dispatched = ToolResultAgent(
        content=[TextContent(text="task task_1 dispatched (Research); …")],
        details={"task_id": "task_1", "name": "Research", "dispatched": True},
    )
    chat._on_event(
        AgentEvent(
            type="tool_execution_end",
            tool_call_id="t1",
            tool_name="subagent",
            result=dispatched,
        )
    )
    status = chat.status
    assert status.subagent_cost == 0.0
    assert status.subagent_tokens == 0


async def test_compact_now_sources_the_divider_and_persists_tokens(runtime_factory):
    from conftest import text_stream

    from zenagent.agent.session import Session

    runtime = await runtime_factory(stream_fn=text_stream("summary"))
    runtime.agent.replace_messages(
        [
            UserMessage(content="long chat", timestamp=1),
            AssistantMessage(
                content=[TextContent(text="done")],
                provider="p",
                model="m",
                usage=Usage(input=500),
                stop_reason="stop",
                timestamp=2,
            ),
        ]
    )
    chat = ChatController(runtime)

    notice = await chat.compact_now()

    assert notice
    assert chat.notices_snapshot == [], "the divider is a transcript view now"
    kinds = [view.kind for view in chat.transcript]
    assert kinds == ["divider", "user"], (
        "divider leads the compacted segment; nothing recent outlived the budget"
    )
    session = Session(runtime.session.path)
    session.load()
    record = next(item for item in session.records if item["type"] == "compaction")
    assert record["reason"] == "manual"
    assert record["tokensBefore"] == 500


async def test_manual_compact_keeps_a_recent_tail_and_still_shrinks(runtime_factory):
    """The manual budget is a quarter of the transcript, not the 20k auto cap."""
    from conftest import text_stream

    from zenagent.app.sessions import records

    runtime = await runtime_factory(stream_fn=text_stream("summary"))
    original = [
        UserMessage(content="please review this turn " * 80, timestamp=index)
        for index in range(12)
    ]
    for message in original:
        await runtime.session.append(message)
    runtime.agent.replace_messages(list(original))
    chat = ChatController(runtime)

    notice = await chat.compact_now()

    assert notice
    live = runtime.agent.messages
    assert 1 < len(live) < len(original), "a summary plus a smaller recent tail"
    assert records.open_session(runtime.session.path).load() == live


async def test_retry_hydrates_surviving_cards_from_records(runtime_factory):
    from zenagent.types import ToolCall, ToolResultMessage

    runtime = await runtime_factory()
    messages = [
        UserMessage(content="go", timestamp=1),
        AssistantMessage(
            content=[ToolCall(id="c1", name="bash", arguments={})],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="tool_use",
            timestamp=2,
        ),
        ToolResultMessage(
            tool_call_id="c1",
            tool_name="bash",
            content=[TextContent(text="ok")],
            is_error=False,
            timestamp=3,
        ),
        UserMessage(content="again", timestamp=4),
    ]
    runtime.agent.replace_messages(messages)
    for message in messages:
        await runtime.session.append(message)
    runtime.session.append_meta(
        {
            "type": "tool_end",
            "call_id": "c1",
            "duration_ms": 9,
            "details": {"diff": "+x"},
        }
    )
    chat = ChatController(runtime)
    chat.reload_transcript()
    assert chat._builder.cards["c1"].duration_ms == 9

    chat.retry()
    await chat.wait_for_idle()

    assert chat._builder.cards["c1"].duration_ms == 9
    assert chat._builder.cards["c1"].diff == "+x"


async def test_interactive_front_writes_exactly_one_tool_end(runtime_factory):
    """The runtime listener owns the record: a chat controller must not double it."""
    from conftest import tool_then_text_stream

    from zenagent.agent.session import Session

    runtime = await runtime_factory(stream_fn=tool_then_text_stream())
    chat = ChatController(runtime)

    await chat.submit("read the readme")
    await chat.wait_for_idle()

    session = Session(runtime.session.path)
    session.load()
    call_ids = [
        record["call_id"]
        for record in session.records
        if record.get("type") == "tool_end"
    ]
    assert call_ids == ["c1"], "one record per call, written once"


def _bash_end(details: dict, *, is_error: bool = False):
    from zenagent.agent.loop import ToolResultAgent
    from zenagent.events import AgentEvent
    from zenagent.types import TextContent

    return AgentEvent(
        type="tool_execution_end",
        tool_call_id="t1",
        tool_name="bash",
        args={"command": "sleep 5"},
        result=ToolResultAgent(
            content=[TextContent(text="exit code: -9")], details=details
        ),
        is_error=is_error,
        duration_ms=5,
    )


async def test_a_timed_out_command_is_not_shown_as_ok(runtime_factory):
    """The model contract keeps ``is_error`` False; the card must not claim ok."""
    from zenagent.app.views import ToolCallView
    from zenagent.events import AgentEvent

    runtime = await runtime_factory()
    chat = ChatController(runtime)
    chat._on_event(
        AgentEvent(
            type="tool_execution_start",
            tool_call_id="t1",
            tool_name="bash",
            args={"command": "sleep 5"},
        )
    )
    chat._on_event(_bash_end({"timed_out": True, "exit_code": -9}))

    card = chat.transcript[-1]
    assert isinstance(card, ToolCallView)
    assert card.status == "timed_out"
    assert card.is_error is False, "the model still sees an ordinary result"


async def test_an_aborted_command_is_shown_as_interrupted(runtime_factory):
    from zenagent.app.views import ToolCallView
    from zenagent.events import AgentEvent

    runtime = await runtime_factory()
    chat = ChatController(runtime)
    chat._on_event(
        AgentEvent(
            type="tool_execution_start",
            tool_call_id="t1",
            tool_name="bash",
            args={"command": "sleep 5"},
        )
    )
    chat._on_event(_bash_end({"aborted": True, "exit_code": -9}))

    card = chat.transcript[-1]
    assert isinstance(card, ToolCallView)
    assert card.status == "interrupted"


async def test_a_command_killed_by_a_signal_is_shown_as_interrupted(runtime_factory):
    from zenagent.app.views import ToolCallView
    from zenagent.events import AgentEvent

    runtime = await runtime_factory()
    chat = ChatController(runtime)
    chat._on_event(
        AgentEvent(
            type="tool_execution_start",
            tool_call_id="t1",
            tool_name="bash",
            args={"command": "sleep 5"},
        )
    )
    chat._on_event(_bash_end({"exit_code": -9}))

    card = chat.transcript[-1]
    assert isinstance(card, ToolCallView)
    assert card.status == "interrupted"


async def test_a_plain_non_zero_exit_still_settles_as_ok(runtime_factory):
    """`grep` exiting 1 is information, not a failure (bash.py's contract)."""
    from zenagent.app.views import ToolCallView
    from zenagent.events import AgentEvent

    runtime = await runtime_factory()
    chat = ChatController(runtime)
    chat._on_event(
        AgentEvent(
            type="tool_execution_start",
            tool_call_id="t1",
            tool_name="grep",
            args={"pattern": "x"},
        )
    )
    chat._on_event(_bash_end({"exit_code": 1}))

    card = chat.transcript[-1]
    assert isinstance(card, ToolCallView)
    assert card.status == "ok"


async def test_job_views_stay_inside_their_workspace(runtime_factory, tmp_path):
    alpha = tmp_path / "alpha"
    beta = tmp_path / "beta"
    (alpha / "sub").mkdir(parents=True)
    beta.mkdir()
    a = await runtime_factory(root=alpha)
    b = await runtime_factory(root=beta)
    from zenagent.tools.jobs import get_job_manager

    manager = get_job_manager()
    one = await manager.start("sleep 30", cwd=alpha)
    two = await manager.start("sleep 30", cwd=alpha / "sub")
    try:
        assert [view.id for view in ChatController(a)._job_views()] == [
            two.id,
            one.id,
        ]
        assert ChatController(b)._job_views() == []
    finally:
        await manager.kill(one.id)
        await manager.kill(two.id)


async def test_deliver_wakes_an_idle_conversation_with_a_new_run(runtime_factory):
    """A worker report arriving while the router is idle starts a run of its
    own instead of sitting in the follow-up queue until the person types."""
    runtime = await runtime_factory(stream_fn=text_stream())
    chat = ChatController(runtime)
    assert chat.busy is False

    await chat.deliver("[zen:worker w1] 修复完成，测试通过")

    assert chat.busy is True, "deliver must wake the idle conversation"
    await chat.wait_for_idle()
    texts = [view.text for view in chat.transcript if getattr(view, "kind", "") == "user"]
    assert any("[zen:worker w1]" in text for text in texts)


async def test_deliver_steers_into_a_streaming_turn(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("running"))
    await asyncio.sleep(0.05)
    assert runtime.agent.is_streaming is True

    await chat.deliver("[zen:worker w1] 中途进展")

    assert len(runtime.agent._steering) == 1
    gate.set()
    await task




# -- kernel follow-up lane (ctrl+q / the wire ``follow_up`` frame) -----------


async def test_follow_up_extends_the_running_turn(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    assert chat.follow_up("  then run the tests  ") is True
    assert runtime.agent.pending_follow_up == 1
    assert chat.status.continuing == 1
    assert chat.status.follow_ups == 0, "the next-run queue is a different lane"
    assert [item.text for item in chat.status.pending] == ["then run the tests"], (
        "a continuation is a visible row, not just a count"
    )
    assert chat.status.pending[0].lane == "continue"

    gate.set()
    await task
    await chat.wait_for_idle()
    texts = [str(getattr(m, "content", "")) for m in runtime.agent.messages]
    assert "then run the tests" in texts, "the run continued with the follow-up"
    assert chat.status.continuing == 0


async def test_follow_up_while_idle_parks_for_the_next_run(runtime_factory):
    from conftest import text_stream

    runtime = await runtime_factory(stream_fn=text_stream())
    chat = ChatController(runtime)

    assert chat.follow_up("later") is True
    assert runtime.agent.pending_follow_up == 0, "nothing live to extend"
    assert chat.status.follow_ups == 1


async def test_clear_pending_drops_undelivered_follow_ups(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.follow_up("extend")
    chat.steer("interject")
    chat.queue_follow_up("next")
    assert chat.clear_pending() == 3, "one count per visible row"
    assert runtime.agent.pending_follow_up == 0
    assert runtime.agent.pending_steering == 0
    assert chat.status.follow_ups == 0
    assert chat.status.pending == []

    gate.set()
    await task
    await chat.wait_for_idle()
    texts = [str(getattr(m, "content", "")) for m in runtime.agent.messages]
    assert "extend" not in texts and "next" not in texts


async def test_a_guard_kill_names_the_repeated_batch_in_the_transcript(runtime_factory):
    """The harness explains an interruption; it never writes into the messages."""
    from zenagent.agent.protocol import AgentTool, ToolResultAgent
    from zenagent.types import ToolCall

    async def echo(call_id, args, abort, on_update=None):
        return ToolResultAgent(content=[TextContent(text="again")])

    tool = AgentTool(
        name="echo",
        description="echo",
        parameters={"type": "object", "properties": {}},
        execute=echo,
        approval="read",
    )

    async def repeating_stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[ToolCall(id=f"t{len(messages)}", name="echo", arguments={"x": 1})],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        partial.stop_reason = "tool_use"
        yield AssistantEvent(type="done", partial=partial, reason="tool_use")

    runtime = await runtime_factory(stream_fn=repeating_stream, extra_tools=[tool])
    chat = ChatController(runtime)
    await chat.submit("go")
    await chat.wait_for_idle()

    assert runtime.agent.termination == "loop_detected"
    notices = chat.take_notices()
    assert notices and "echo" in notices[-1].text
    assert "again" not in notices[-1].text, "the notice names the call, not the output"


async def test_last_assistant_text_returns_latest_assistant_prose(runtime_factory):
    runtime = await runtime_factory()
    chat = ChatController(runtime)
    assert chat.last_assistant_text() == ""

    message = AssistantMessage(
        content=[TextContent(text="here is the plan")],
        provider="p",
        model="m",
        usage=Usage(),
        stop_reason="stop",
        timestamp=1,
    )
    chat._on_event(AgentEvent(type="message_start", message=message))
    chat._on_event(AgentEvent(type="message_end", message=message))

    assert chat.last_assistant_text() == "here is the plan"
