"""Every message reaches the session file as it ends, not at ``agent_end``.

The transcript used to be written once, when the run ended. An agentic run can
talk for an hour, so a brand-new session had *no file at all* until it was over:
quitting the app (or any hard kill) destroyed the whole conversation. The write
now happens per ``message_end`` — scheduled off the event pump, so the run never
waits on a disk.

What is left for the explicit flush is the refuse-and-retry contract: a write
the disk rejected keeps its remainder in the tail, in order, for the next
message, ``agent_end`` or ``close``. A session switch must land the tail in the
session it came from, never in the file the switch retargets.
"""

import asyncio
import contextlib

import pytest
from conftest import tool_then_text_stream

from zenagent.agent.session import Session, unique_session_path
from zenagent.events import AgentEvent
from zenagent.types import AssistantMessage, ToolResultMessage, UserMessage


@contextlib.contextmanager
def make_flaky_append():
    """Patch Session.append so exactly the first assistant write fails.

    A context manager over its own ``MonkeyPatch``, not the test's fixture: a
    test that wants the real append back must undo *only* this patch.
    ``monkeypatch.undo()`` would also drop the autouse home/session isolation,
    and the rest of the transcript would land in the developer's real
    ``~/.zenagent``.
    """
    with pytest.MonkeyPatch.context() as patch:
        real_append = Session.append
        failed = {"assistant": False}

        async def flaky_append(self, message):
            if not failed["assistant"] and isinstance(message, AssistantMessage):
                failed["assistant"] = True
                raise OSError(28, "disk full")
            return await real_append(self, message)

        patch.setattr(Session, "append", flaky_append)
        yield patch


@contextlib.contextmanager
def make_dead_disk():
    """Patch Session.append so every write fails while the block runs."""
    with pytest.MonkeyPatch.context() as patch:

        async def refuse(self, message):
            raise OSError(28, "disk full")

        patch.setattr(Session, "append", refuse)
        yield patch


def kinds_on_disk(path):
    return [type(message) for message in Session(path).load()]


async def wait_for_messages(path, count, timeout=5.0):
    """Poll until ``path`` holds ``count`` readable messages."""
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        written = Session(path).load()
        if len(written) >= count:
            return written
        await asyncio.sleep(0.01)
    raise AssertionError(
        f"{path.name}: expected {count} messages on disk, found "
        f"{len(Session(path).load())}: {kinds_on_disk(path)}"
    )


async def test_each_message_lands_before_the_run_ends(runtime_factory):
    """The 76-minute bug: a talking run used to own no file at all.

    The second model call is held open, so ``agent_end`` cannot have happened:
    everything the test reads back was written while the run was still going.
    """
    release = asyncio.Event()
    second_turn = asyncio.Event()
    inner = tool_then_text_stream()

    async def stream(model, messages, tools, options):
        if isinstance(messages[-1], ToolResultMessage):
            second_turn.set()
            await release.wait()
        async for event in inner(model, messages, tools, options):
            yield event

    runtime = await runtime_factory(stream_fn=stream)
    path = runtime.session.path
    assert not path.exists(), "a lazy session starts without a file"

    task = asyncio.create_task(runtime.agent.prompt("read the readme"))
    await asyncio.wait_for(second_turn.wait(), timeout=5)

    written = await wait_for_messages(path, 3)
    assert [type(message) for message in written] == [
        UserMessage,
        AssistantMessage,
        ToolResultMessage,
    ], "the run is still open; these three were persisted as they ended"
    assert written[0].content == "read the readme"

    release.set()
    await task
    assert len(Session(path).load()) == 4


async def test_a_refused_write_is_retried_by_the_next_message(runtime_factory):
    """A failed append keeps its place; the next message ends and retries it."""
    runtime = await runtime_factory(stream_fn=tool_then_text_stream())
    path = runtime.session.path

    with make_flaky_append():
        await runtime.agent.prompt("read the readme")

    assert kinds_on_disk(path) == [
        UserMessage,
        AssistantMessage,
        ToolResultMessage,
        AssistantMessage,
    ], "the refused assistant turn landed when the tool result ended"
    assert runtime.persist_failures == 1, "the refusal was surfaced, not swallowed"


async def test_a_dead_disk_throughout_the_run_still_lands_at_close(runtime_factory):
    """Shutdown is the last chance: a still-full disk must not make close fail."""
    runtime = await runtime_factory(stream_fn=tool_then_text_stream())
    path = runtime.session.path

    with make_dead_disk():
        await runtime.agent.prompt("read the readme")
        assert Session(path).load() == [], "nothing could be written"
        assert runtime.persist_failures >= 1

    await runtime.close()

    assert kinds_on_disk(path) == [
        UserMessage,
        AssistantMessage,
        ToolResultMessage,
        AssistantMessage,
    ], "close retried the whole deferred tail"


async def test_close_lands_the_tail_before_the_slow_teardown(runtime_factory):
    """The desktop grants a dying child about three seconds: the transcript is
    written first, not after whatever slow teardown comes before it today."""
    runtime = await runtime_factory(stream_fn=tool_then_text_stream())
    path = runtime.session.path
    with make_dead_disk():
        await runtime.agent.prompt("read the readme")
        assert Session(path).load() == [], "the run's own writes were refused"
        # The run leaves a scheduled drain in flight; wait for it to finish
        # (refused) so the tail is owed to ``close`` alone, and undoing the
        # patch cannot land it behind close's back.
        await runtime._tail.join()

    gate = asyncio.Event()

    class SlowMcp:
        async def close(self) -> None:
            await gate.wait()

    runtime.mcp = SlowMcp()  # type: ignore[assignment]
    closing = asyncio.create_task(runtime.close())
    await asyncio.sleep(0.05)
    try:
        assert kinds_on_disk(path) == [
            UserMessage,
            AssistantMessage,
            ToolResultMessage,
            AssistantMessage,
        ], "the deferred tail lands while the slow teardown is still waiting"
        assert not closing.done()
    finally:
        gate.set()
        await closing
    assert kinds_on_disk(path) == [
        UserMessage,
        AssistantMessage,
        ToolResultMessage,
        AssistantMessage,
    ]


async def test_a_switch_lands_the_tail_in_its_own_session(runtime_factory):
    """The tail belongs to the session it came from.

    A tail written after the switch would append session A's messages into
    session B's file, and a later repair could synthesize a duplicate tool
    result.
    """
    runtime = await runtime_factory(stream_fn=tool_then_text_stream())
    path_a = runtime.session.path

    with make_dead_disk():
        await runtime.agent.prompt("read the readme")
        assert Session(path_a).load() == []

    await runtime.switch_session(unique_session_path(root=runtime.root))
    path_b = runtime.session.path
    assert path_b != path_a
    await runtime.agent.prompt("in session B")

    a_messages = Session(path_a).load()
    assert [type(message) for message in a_messages] == [
        UserMessage,
        AssistantMessage,
        ToolResultMessage,
        AssistantMessage,
    ], "the switch landed the deferred tail in its own session's file"
    assert all("in session B" not in str(m.content) for m in a_messages)

    b_messages = Session(path_b).load()
    assert str(b_messages[0].content) == "in session B"
    assert all(message.content != "read the readme" for message in b_messages), (
        "session A's tail must never land in session B's file"
    )


async def test_a_cancelled_drain_keeps_its_tail(runtime_factory):
    """Cancelling a write mid-drain hands the remainder back, in order.

    ``close`` cancels the scheduled task; a drain that dropped its remainder on
    cancellation would lose exactly the messages the writer exists to save.
    """
    runtime = await runtime_factory(stream_fn=tool_then_text_stream())
    tail = runtime._tail
    gate = asyncio.Event()
    real_append = Session.append

    async def slow_append(self, message):
        await gate.wait()
        return await real_append(self, message)

    def ended(content, timestamp):
        return AgentEvent(
            type="message_end",
            message=UserMessage(content=content, timestamp=timestamp),
        )

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Session, "append", slow_append)
        tail.record(ended("first", 1))
        tail.record(ended("second", 2))
        await asyncio.sleep(0.02)  # the scheduled drain is blocked in the write
        assert not tail.messages, "the drain took the tail"
        scheduled = tail._scheduled
        assert scheduled is not None
        scheduled.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await scheduled

    # Cancelled mid-drain: nothing written, and the whole tail is back in order.
    assert [message.content for message in tail.messages] == ["first", "second"]
    gate.set()
