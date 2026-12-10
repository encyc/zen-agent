"""ChatController's pending-message view model and its queue lane.

The TUI renders ``RunStatus.pending`` above the composer; these tests pin the
data path: a submit while a run is in flight becomes a visible ``queue`` entry,
dequeue takes the last one back (restoring its images), and clearing reports
how many entries disappeared.
"""

import asyncio

from conftest import text_stream

from zenagent.app.chat import ChatController
from zenagent.app.views import PendingMessage
from zenagent.events import Aborted, AssistantEvent
from zenagent.types import (
    AssistantMessage,
    ImageContent,
    TextContent,
    ToolCall,
    Usage,
    UserMessage,
)


def gated_stream(gate: asyncio.Event):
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
        await gate.wait()
        partial.content[0].text = "done"
        partial.stop_reason = "stop"
        yield AssistantEvent(
            type="text_delta", partial=partial, content_index=0, delta="done"
        )
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    return stream


def aborting_stream(gate: asyncio.Event):
    """Stops at the gate, then ends the run as aborted (not a clean stop)."""

    async def stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[TextContent(text="")], provider="p", model="m",
            usage=Usage(), stop_reason="pending", timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        await gate.wait()
        raise Aborted("interrupted by the user")

    return stream


def gated_tool_stream(gate: asyncio.Event):
    """First turn asks for ``read_file`` and waits at ``gate``; then answers."""

    calls = {"n": 0}

    async def stream(model, messages, tools, options):
        calls["n"] += 1
        partial = AssistantMessage(
            content=[],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        if calls["n"] == 1:
            call = ToolCall(
                id="c1", name="read_file", arguments={"path": "README.md"}
            )
            partial.content = [call]
            yield AssistantEvent(
                type="toolcall_end", partial=partial, tool_call=call
            )
            await gate.wait()
            partial.stop_reason = "tool_use"
            yield AssistantEvent(type="done", partial=partial, reason="tool_use")
        else:
            partial.content = [TextContent(text="done")]
            partial.stop_reason = "stop"
            yield AssistantEvent(
                type="text_delta", partial=partial, content_index=0, delta="done"
            )
            yield AssistantEvent(type="done", partial=partial, reason="stop")

    return stream


async def test_second_submit_becomes_a_visible_queue_entry(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("hi"))
    await asyncio.sleep(0.05)

    await chat.submit("follow up")

    assert [(p.lane, p.text) for p in chat.status.pending] == [
        ("queue", "follow up")
    ]
    assert chat.status.follow_ups == 1

    gate.set()
    await task
    await chat.wait_for_idle()


async def test_dequeue_returns_the_last_queue_entry_and_restores_images(
    runtime_factory,
):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("hi"))
    await asyncio.sleep(0.05)

    chat.attach_image(ImageContent(data="aGk=", mime_type="image/png"))
    chat.queue_follow_up("one")   # takes the attached image
    chat.queue_follow_up("two")
    assert [(p.text, p.images) for p in chat.status.pending] == [
        ("one", 1),
        ("two", 0),
    ]

    assert chat.dequeue_follow_up() == "two"
    assert [p.text for p in chat.status.pending] == ["one"]
    assert chat.attachments == []

    assert chat.dequeue_follow_up() == "one"
    assert len(chat.attachments) == 1   # images come back to the composer
    assert chat.dequeue_follow_up() is None

    gate.set()
    await task
    await chat.wait_for_idle()


async def test_clear_pending_returns_the_cleared_count(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("hi"))
    await asyncio.sleep(0.05)

    chat.queue_follow_up("one")
    chat.queue_follow_up("two")

    assert chat.clear_pending() == 2
    assert chat.status.pending == []
    assert chat.status.follow_ups == 0

    gate.set()
    await task
    await chat.wait_for_idle()


async def test_pending_ids_increase_and_survive_dequeue(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("hi"))
    await asyncio.sleep(0.05)

    chat.queue_follow_up("one")
    chat.queue_follow_up("two")
    ids = [p.id for p in chat.status.pending]
    chat.dequeue_follow_up()
    chat.queue_follow_up("three")

    assert ids[0] < ids[1]
    assert chat.status.pending[-1].id > ids[1]

    gate.set()
    await task
    await chat.wait_for_idle()


async def test_steer_while_streaming_shows_in_the_steer_lane(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("hi"))
    await asyncio.sleep(0.05)

    chat.steer("actually, check the logs")

    assert [(p.lane, p.text) for p in chat.status.pending] == [
        ("steer", "actually, check the logs")
    ]
    assert runtime.agent.pending_steering == 1

    gate.set()
    await task


async def test_promote_moves_a_queued_entry_to_the_steer_lane(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("hi"))
    await asyncio.sleep(0.05)

    chat.queue_follow_up("use the staging config")
    entry = chat.status.pending[0]

    assert chat.promote(entry.id) == "ok"
    assert [(p.lane, p.text) for p in chat.status.pending] == [
        ("steer", "use the staging config")
    ]
    assert runtime.agent.pending_steering == 1
    assert chat.promote(entry.id) == "missing", "a steer row is read-only"

    gate.set()
    await task


async def test_promote_rejects_entries_with_images(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("hi"))
    await asyncio.sleep(0.05)

    chat.attach_image(ImageContent(data="aGk=", mime_type="image/png"))
    chat.queue_follow_up("with a screenshot")
    entry = chat.status.pending[0]

    assert chat.promote(entry.id) == "blocked_images"
    assert [p.lane for p in chat.status.pending] == ["queue"]
    assert runtime.agent.pending_steering == 0

    gate.set()
    await task


async def test_promote_when_idle_is_not_running(runtime_factory):
    runtime = await runtime_factory(stream_fn=text_stream())
    chat = ChatController(runtime)
    chat.queue_follow_up("later")
    entry = chat.status.pending[0]

    assert chat.promote(entry.id) == "not_running"
    assert [p.lane for p in chat.status.pending] == ["queue"]
    assert chat.promote(999) == "missing"


async def test_steer_when_idle_falls_back_to_the_queue(runtime_factory):
    runtime = await runtime_factory(stream_fn=text_stream())
    chat = ChatController(runtime)

    chat.steer("later")

    assert [(p.lane, p.text) for p in chat.status.pending] == [
        ("queue", "later")
    ]
    assert runtime.agent.pending_steering == 0


async def test_injected_steering_clears_the_mirror_and_lands_in_transcript(
    runtime_factory,
):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_tool_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("check the readme"))
    await asyncio.sleep(0.05)

    chat.steer("actually, check the logs")
    assert [(p.lane, p.text) for p in chat.status.pending] == [
        ("steer", "actually, check the logs")
    ]
    gate.set()
    await task
    await chat.wait_for_idle()

    assert chat.status.pending == []
    assert runtime.agent.pending_steering == 0
    users = [m for m in runtime.agent.messages if isinstance(m, UserMessage)]
    assert any("actually, check the logs" in str(m.content) for m in users)


async def test_two_steers_merge_into_one_user_message(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_tool_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("check the readme"))
    await asyncio.sleep(0.05)

    chat.steer("first correction")
    chat.steer("second correction")
    assert [p.lane for p in chat.status.pending] == ["steer", "steer"]

    gate.set()
    await task
    await chat.wait_for_idle()

    assert chat.status.pending == []
    users = [m for m in runtime.agent.messages if isinstance(m, UserMessage)]
    merged = [m for m in users if "first correction" in str(m.content)]
    assert len(merged) == 1, "the loop aggregates queued steers into one message"
    assert "second correction" in str(merged[0].content)


async def test_stranded_steering_continues_the_run(runtime_factory):
    gate = asyncio.Event()
    calls: list[list] = []

    async def stream(model, messages, tools, options):
        calls.append(list(messages))
        partial = AssistantMessage(
            content=[TextContent(text="")], provider="p", model="m",
            usage=Usage(), stop_reason="pending", timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        await gate.wait()
        partial.content = [TextContent(text=f"answer{len(calls)}")]
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    runtime = await runtime_factory(stream_fn=stream)
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("hi"))
    await asyncio.sleep(0.05)

    chat.steer("also add tests")   # 本轮没有工具轮，插话等不到边界
    gate.set()
    await task
    await chat.wait_for_idle()

    assert len(calls) == 2, "the stranded steer must trigger a continuation run"
    assert chat.status.running is False
    assert chat.status.pending == []
    users = [m for m in runtime.agent.messages if isinstance(m, UserMessage)]
    assert any("also add tests" in str(m.content) for m in users)


async def test_error_ending_demotes_steering_to_the_queue(runtime_factory):
    gate = asyncio.Event()
    calls: list[list] = []
    states: list[tuple[bool, list[PendingMessage], str]] = []

    async def stream(model, messages, tools, options):
        calls.append(list(messages))
        partial = AssistantMessage(
            content=[TextContent(text="")], provider="p", model="m",
            usage=Usage(), stop_reason="pending", timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        await gate.wait()
        if len(calls) == 1:
            partial.stop_reason = "error"
            yield AssistantEvent(type="error", partial=partial, reason="error")
        else:
            partial.content = [TextContent(text="carried on")]
            partial.stop_reason = "stop"
            yield AssistantEvent(type="done", partial=partial, reason="stop")

    runtime = await runtime_factory(stream_fn=stream)
    chat = ChatController(
        runtime,
        on_change=lambda: states.append(
            (chat.status.running, list(chat.status.pending), chat.status.last_error)
        ),
    )
    task = asyncio.create_task(chat.submit("hi"))
    await asyncio.sleep(0.05)

    chat.steer("save the logs")
    gate.set()
    await task
    await chat.wait_for_idle()

    demoted = [
        state
        for state in states
        if state[2] and state[1] and all(p.lane == "queue" for p in state[1])
    ]
    assert demoted, "the steer must become a visible queue entry"
    assert len(calls) == 1, "an error ending must not start another run"
    assert [(p.lane, p.text) for p in chat.status.pending] == [
        ("queue", "save the logs")
    ]
    assert chat.status.running is False
    assert chat.status.last_error != "", "the error banner must survive the demotion"


async def test_aborted_run_keeps_steering_as_a_visible_queue_entry(runtime_factory):
    gate = asyncio.Event()
    calls: list[list] = []

    async def stream(model, messages, tools, options):
        calls.append(list(messages))
        partial = AssistantMessage(
            content=[TextContent(text="")], provider="p", model="m",
            usage=Usage(), stop_reason="pending", timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        await gate.wait()
        if options.abort is not None and options.abort.aborted:
            raise Aborted("cancelled by user")
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    runtime = await runtime_factory(stream_fn=stream)
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("hi"))
    await asyncio.sleep(0.05)

    chat.steer("save the logs")
    chat.abort()
    gate.set()
    await task
    await chat.wait_for_idle()

    assert len(calls) == 1, "an aborted run must not auto-continue"
    assert chat.status.running is False
    assert [(p.lane, p.text) for p in chat.status.pending] == [
        ("queue", "save the logs")
    ]


async def test_continuation_runs_before_auto_compaction(runtime_factory, monkeypatch):
    import zenagent.app.chat as chat_module

    gate = asyncio.Event()
    compacted: list[list[str]] = []
    calls: list[list] = []

    async def stream(model, messages, tools, options):
        calls.append(list(messages))
        partial = AssistantMessage(
            content=[TextContent(text="")], provider="p", model="m",
            usage=Usage(), stop_reason="pending", timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        await gate.wait()
        partial.content = [TextContent(text=f"answer{len(calls)}")]
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    runtime = await runtime_factory(stream_fn=stream)
    chat = ChatController(runtime)
    monkeypatch.setattr(chat_module, "should_auto_compact", lambda *a, **k: True)

    async def fake_compact(force: bool = False) -> str | None:
        compacted.append([p.lane for p in chat.status.pending])
        return None

    monkeypatch.setattr(chat, "compact_now", fake_compact)

    task = asyncio.create_task(chat.submit("hi"))
    await asyncio.sleep(0.05)
    chat.steer("also add tests")
    gate.set()
    await task
    await chat.wait_for_idle()

    assert compacted == [[]], "compaction must wait until the pending lanes are empty"


async def test_session_switch_drops_pending_with_a_notice(runtime_factory):
    runtime = await runtime_factory(stream_fn=text_stream())
    chat = ChatController(runtime)
    chat.queue_follow_up("leftover")

    assert chat.drop_pending() == 1
    assert chat.status.pending == []
    notices = chat.take_notices()
    assert notices and "pending messages" in notices[-1].text


async def test_clear_drops_pending(runtime_factory):
    runtime = await runtime_factory(stream_fn=text_stream())
    chat = ChatController(runtime)
    chat.queue_follow_up("leftover")

    chat.clear()

    assert chat.status.pending == []


async def test_reload_transcript_keeps_pending_by_default(runtime_factory):
    runtime = await runtime_factory(stream_fn=text_stream())
    chat = ChatController(runtime)
    chat.queue_follow_up("keep me")

    chat.reload_transcript()
    assert [p.text for p in chat.status.pending] == ["keep me"]

    chat.reload_transcript(drop_pending=True)
    assert chat.status.pending == []


async def test_manual_compaction_keeps_pending(runtime_factory):
    from conftest import sequenced_stream

    runtime = await runtime_factory(stream_fn=sequenced_stream(["hi", "summary"]))
    chat = ChatController(runtime)
    await chat.submit("hello")
    await chat.wait_for_idle()
    chat.queue_follow_up("keep me")

    await chat.compact_now()

    assert [p.text for p in chat.status.pending] == ["keep me"]


# -- PendingQueue unit contract (extracted state object) ---------------------


def test_queue_add_clear_and_lane_counts():
    from zenagent.app.pending import PendingQueue

    queue = PendingQueue()
    message = queue.queue("hello", [])
    assert message.lane == "queue"
    assert message.id == 1
    queue.queue("again", [])
    assert [m.text for m in queue.items] == ["hello", "again"]
    assert queue.count("queue") == 2
    assert queue.count("steer") == 0

    assert queue.clear() == 2
    assert queue.items == []
    assert queue.clear() == 0


def test_dequeue_latest_pops_the_last_queue_entry_with_images():
    from zenagent.app.pending import PendingQueue

    queue = PendingQueue()
    images = [ImageContent(data="a", mime_type="image/png")]
    queue.queue("first", [])
    queue.queue("second", images)
    taken = queue.dequeue_latest()
    assert taken == ("second", images)
    # The earliest entry survives; ids keep increasing across dequeues.
    assert [m.text for m in queue.items] == ["first"]
    assert queue.queue("third", []).id == 3
    assert queue.dequeue_latest() == ("third", [])


def test_take_next_queue_item_is_oldest_first_and_lane_scoped():
    from zenagent.app.pending import PendingQueue

    queue = PendingQueue()
    queue.queue("q1", [])
    queue.add("s1", [], "steer")
    queue.queue("q2", [])
    item = queue.take_next_queue_item()
    assert item is not None and item.message.text == "q1"
    queue.remove_lane("steer")
    assert queue.count("steer") == 0
    assert queue.count("queue") == 1


def test_lane_ordinal_counts_only_that_lane():
    from zenagent.app.pending import PendingQueue

    queue = PendingQueue()
    first = queue.add("q1", [], "queue")
    steer_a = queue.add("s1", [], "steer")
    cont_a = queue.add("c1", [], "continue")
    steer_b = queue.add("s2", [], "steer")
    cont_b = queue.add("c2", [], "continue")

    assert queue.lane_ordinal(steer_a.id, "steer") == 0
    assert queue.lane_ordinal(steer_b.id, "steer") == 1
    assert queue.lane_ordinal(cont_a.id, "continue") == 0
    assert queue.lane_ordinal(cont_b.id, "continue") == 1
    assert queue.lane_ordinal(first.id, "steer") is None


def test_count_handles_the_continue_lane():
    from zenagent.app.pending import PendingQueue

    queue = PendingQueue()
    queue.add("c1", [], "continue")
    queue.add("c2", [], "continue")
    queue.add("q1", [], "queue")
    assert queue.count("continue") == 2
    assert queue.count("queue") == 1
    assert queue.count("steer") == 0


def test_find_and_remove_by_id():
    from zenagent.app.pending import PendingQueue

    queue = PendingQueue()
    message = queue.queue("q1", [])
    found = queue.find(message.id)
    assert found is not None and found.message.text == "q1"
    queue.remove(found)
    assert queue.items == []
    assert queue.find(message.id) is None


# -- per-row dequeue and the continuation lane -------------------------------


async def test_dequeue_pending_takes_one_steering_row_back(runtime_factory):
    """A steering row must leave the agent queue too, or it is delivered anyway."""
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.steer("one")
    chat.steer("two")
    assert runtime.agent.pending_steering == 2
    newest = [item for item in chat.status.pending if item.lane == "steer"][-1]

    assert chat.dequeue_pending(newest.id) == "two"
    assert runtime.agent.pending_steering == 1
    assert [item.text for item in chat.status.pending] == ["one"]

    gate.set()
    await task
    await chat.wait_for_idle()
    texts = [str(getattr(message, "content", "")) for message in runtime.agent.messages]
    assert "one" in texts, "the row that stayed visible still reaches the model"
    assert "two" not in texts, "the taken-back text must not be delivered"


async def test_clear_continuations_leaves_the_pending_lanes_alone(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.follow_up("continue")
    chat.queue_follow_up("next")
    assert runtime.agent.pending_follow_up == 1

    assert chat.clear_continuations() == 1
    assert runtime.agent.pending_follow_up == 0
    assert chat.status.follow_ups == 1, "the next-run queue is a different lane"

    gate.set()
    await task


async def test_interrupt_pending_aborts_and_sends_the_text_now(runtime_factory):
    """立即插话: the live turn is cancelled and the text becomes the next turn."""
    first = {"armed": True}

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
        if first["armed"]:
            first["armed"] = False
            while not options.abort.aborted:
                await asyncio.sleep(0.001)
            raise Aborted("interrupted by the user")
        partial.content[0].text = "done"
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    runtime = await runtime_factory(stream_fn=stream)
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)
    chat.steer("now, not later")
    row = next(item for item in chat.status.pending if item.lane == "steer")

    assert await chat.interrupt_pending(row.id) is True
    await task
    await chat.wait_for_idle()

    texts = [str(getattr(message, "content", "")) for message in runtime.agent.messages]
    assert "now, not later" in texts, "the row was sent as its own turn"
    assert chat.status.pending == []
    assert await chat.interrupt_pending(row.id) is False, "the row is already gone"


async def test_a_takeover_burst_aborts_once_and_demotes_the_rest(runtime_factory):
    """立即插话 is preemptive, not per-message: the live turn is aborted once.

    Steering that had not reached the model when the abort lands is demoted to
    the queue lane (its own FIFO), so a burst cannot lose text and cannot run
    two agent turns at once — the second click simply finds its row demoted.
    """
    calls = {"n": 0}

    async def stream(model, messages, tools, options):
        calls["n"] += 1
        partial = AssistantMessage(
            content=[TextContent(text="")],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        if calls["n"] == 1:
            while not options.abort.aborted:
                await asyncio.sleep(0.001)
            raise Aborted("taken over")
        partial.content[0].text = "done"
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    runtime = await runtime_factory(stream_fn=stream)
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)
    chat.steer("A")
    chat.steer("B")
    rows = [item for item in chat.status.pending if item.lane == "steer"]

    assert await chat.interrupt_pending(rows[0].id) is True
    # A aborted the live turn once; B never got its own abort — it was demoted
    # to the queue before a second takeover could target it.
    assert await chat.interrupt_pending(rows[1].id) is False
    await task
    await chat.wait_for_idle()

    assert calls["n"] == 3, "original + the takeover turn + the demoted queue turn"
    texts = [str(getattr(message, "content", "")) for message in runtime.agent.messages]
    assert "A" in texts and "B" in texts, "nothing was lost in the takeover"
    assert texts.index("A") < texts.index("B"), "the takeover ran first, the rest FIFO"
    assert chat.status.last_error == "", "no concurrent-run crash"
    assert chat.status.running is False
    assert chat.status.pending == []


async def test_a_second_takeover_aborts_the_first_takeover_turn(runtime_factory):
    """Serial takeovers: each aborts the live turn; no run ever overlaps.

    "Am I a turn that waits for an abort" is decided by the prompt text, not by
    a shared call counter. A takeover can land before its run reaches the first
    request — legitimate, and what a fast second interrupt does — and a counter
    then hands the next turn the previous turn's role: it waits for an abort
    that no longer exists and hangs. The turn identity is the prompt.
    """
    calls = {"n": 0}

    async def stream(model, messages, tools, options):
        calls["n"] += 1
        last = str(getattr(messages[-1], "content", "")) if messages else ""
        partial = AssistantMessage(
            content=[TextContent(text="")],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        if last in ("first", "A"):
            while not options.abort.aborted:
                await asyncio.sleep(0.001)
            raise Aborted("taken over")
        partial.content[0].text = "done"
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    runtime = await runtime_factory(stream_fn=stream)
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)
    chat.steer("A")
    chat.queue_follow_up("B")
    steer_row = next(item for item in chat.status.pending if item.lane == "steer")
    queue_row = next(item for item in chat.status.pending if item.lane == "queue")

    assert await chat.interrupt_pending(steer_row.id) is True
    # the second takeover targets the turn the first one just started
    assert await chat.interrupt_pending(queue_row.id) is True
    await task
    await chat.wait_for_idle()

    # Not a fixed count: a takeover that lands before its run's first request
    # skips that request entirely, so only "more than one" is guaranteed.
    assert calls["n"] >= 2, "both takeover turns reached a provider call"
    texts = [str(getattr(message, "content", "")) for message in runtime.agent.messages]
    assert "A" in texts and "B" in texts
    assert texts.index("A") < texts.index("B")
    assert chat.status.last_error == "", "the abort landed instead of a lost interrupt"


async def test_a_delivered_continuation_leaves_no_mirror_row(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.follow_up("extend")
    assert chat.status.continuing == 1

    gate.set()
    await task
    await chat.wait_for_idle()
    assert chat.status.pending == [], "the card must not keep a row the engine ate"
    assert chat.status.continuing == 0


async def test_clear_continuations_clears_its_rows_too(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.follow_up("extend")
    assert chat.status.continuing == 1

    assert chat.clear_continuations() == 1
    assert chat.status.continuing == 0
    assert chat.status.pending == [], "an engine-cleared row must leave the card"

    gate.set()
    await task


async def test_an_undelivered_continuation_demotes_to_a_visible_queue_row(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=aborting_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.follow_up("keep me visible")
    gate.set()
    await task
    await chat.wait_for_idle()

    rows = [item for item in chat.status.pending if "keep me visible" in item.text]
    assert len(rows) == 1, "the text must not vanish"
    assert rows[0].lane == "queue", "and it must not auto-retry"
    assert chat.status.continuing == 0


async def test_dequeue_pending_takes_one_continuation_row_back(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.follow_up("one")
    chat.follow_up("two")
    assert runtime.agent.pending_follow_up == 2
    newest = [item for item in chat.status.pending if item.lane == "continue"][-1]

    assert chat.dequeue_pending(newest.id) == "two"
    assert runtime.agent.pending_follow_up == 1
    assert [item.text for item in chat.status.pending] == ["one"]

    gate.set()
    await task
    await chat.wait_for_idle()
    texts = [str(getattr(message, "content", "")) for message in runtime.agent.messages]
    assert "one" in texts
    assert "two" not in texts, "the taken-back text must not be delivered"


async def test_drop_one_pending_removes_a_row_without_touching_the_draft(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.steer("throw me away")
    row = chat.status.pending[0]
    assert chat.dequeue_pending(row.id, keep_text=False) is None, "a drop returns no text"
    assert chat.status.pending == []
    assert runtime.agent.pending_steering == 0
    assert chat.dequeue_pending(row.id, keep_text=False) is None, "an unknown id is a no-op"

    gate.set()
    await task


async def test_dropping_a_row_with_images_returns_them_to_the_composer(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    image = ImageContent(data="a", mime_type="image/png")
    chat.queue_follow_up("with a screenshot", [image])
    row = next(item for item in chat.status.pending if item.lane == "queue")

    assert chat.dequeue_pending(row.id, keep_text=False) is None
    assert chat.status.pending == []
    assert chat.attachments == [image], "a dropped attachment must not vanish"

    gate.set()
    await task


async def test_promote_can_target_the_continue_lane(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.queue_follow_up("move me")
    row = next(item for item in chat.status.pending if item.lane == "queue")

    assert chat.promote(row.id, to="continue") == "ok"
    assert runtime.agent.pending_follow_up == 1
    assert runtime.agent.pending_steering == 0
    assert [item.lane for item in chat.status.pending] == ["continue"]

    gate.set()
    await task


async def test_lane_counts_equal_the_visible_rows(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.queue_follow_up("q")
    chat.steer("s")
    chat.follow_up("c")
    status = chat.status
    assert (status.follow_ups, status.steering, status.continuing) == (1, 1, 1)
    assert len(status.pending) == 3

    gate.set()
    await task
    await chat.wait_for_idle()
    assert (chat.status.follow_ups, chat.status.steering, chat.status.continuing) == (0, 0, 0)


async def test_a_count_never_disagrees_with_the_rows_it_labels(runtime_factory):
    """A stale mirror must still count as a row: the card's number labels what
    the user sees, so it cannot be derived from an engine copy that may have
    been drained by a path that did not clean the mirror."""
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.follow_up("extend")
    runtime.agent.take_follow_up()  # drained behind the mirror's back

    assert len(chat.status.pending) == 1
    assert chat.status.continuing == 1, "the number labels the visible row"

    gate.set()
    await task


async def test_promote_can_retime_a_continuation_into_steering(runtime_factory):
    """The spec's other direction: a row already in the continue lane can be
    pulled forward to the next step boundary."""
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.follow_up("pull me forward")
    row = next(item for item in chat.status.pending if item.lane == "continue")

    assert chat.promote(row.id, to="steer") == "ok"
    assert runtime.agent.pending_steering == 1
    assert runtime.agent.pending_follow_up == 0, "the continue copy must be gone"
    assert [item.lane for item in chat.status.pending] == ["steer"]

    gate.set()
    await task
