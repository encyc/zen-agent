"""ChatController wakeup: a finished background job restarts a clean run."""

import asyncio

import pytest
from conftest import text_stream

from zenagent.app.chat import ChatController
from zenagent.events import AssistantEvent


def gated_stream_late():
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
        await asyncio.sleep(0.3)
        partial.content[0].text = "done"
        partial.stop_reason = "stop"
        yield AssistantEvent(
            type="text_delta", partial=partial, content_index=0, delta="done"
        )
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    return stream
from zenagent.tools.jobs import Job, get_job_manager
from zenagent.types import AssistantMessage, TextContent, Usage


def _finished_job(job_id: str, *, status: str = "ok") -> Job:
    job = Job(id=job_id, command="echo hi", timeout_s=600.0)
    job.status = status
    job.exit_code = 0
    job.duration_ms = 5
    job._buffer.add(b"hi\n")
    get_job_manager()._jobs[job_id] = job
    return job


@pytest.fixture
async def cleanup_jobs():
    ids: list[str] = []
    yield ids
    manager = get_job_manager()
    for job_id in ids:
        manager._jobs.pop(job_id, None)


async def _settle(chat: ChatController, timeout: float = 10.0) -> None:
    async def _poll() -> None:
        # The wakeup starts a second run; wait for the whole chain to go idle.
        while chat.status.running:
            await asyncio.sleep(0.01)

    await asyncio.wait_for(_poll(), timeout=timeout)


async def test_a_finished_job_wakes_a_clean_run(runtime_factory, cleanup_jobs):
    runtime = await runtime_factory(stream_fn=text_stream("done"))
    chat = ChatController(runtime)
    cleanup_jobs.append("bg_wake_1")
    _finished_job("bg_wake_1")

    await chat.submit("go")
    await _settle(chat)

    injected = [
        message
        for message in runtime.agent.messages
        if getattr(message, "background", False)
    ]
    assert len(injected) == 1
    assert 'job="bg_wake_1"' in injected[0].content
    assert runtime.agent.messages[-1] is injected[0] or injected[0] in (
        runtime.agent.messages
    )
    assert get_job_manager()._jobs["bg_wake_1"].delivered is True


async def test_an_errored_run_is_not_woken(runtime_factory, cleanup_jobs):
    async def error_stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[TextContent(text="")],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="error",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        yield AssistantEvent(type="done", partial=partial, reason="error")

    runtime = await runtime_factory(stream_fn=error_stream)
    chat = ChatController(runtime)
    cleanup_jobs.append("bg_err_1")
    job = _finished_job("bg_err_1")

    await chat.submit("go")
    await _settle(chat)

    assert job.delivered is False
    assert not [
        message
        for message in runtime.agent.messages
        if getattr(message, "background", False)
    ]


async def test_wakeup_budget_is_spent_one_wakeup_at_a_time(
    runtime_factory, cleanup_jobs
):
    """Each wake delivers everything finished at that moment and spends one unit.

    A single batch of finished jobs is therefore delivered in one wake; the cap
    bounds how many *times* a turn may be restarted, not how many results one
    restart carries.
    """
    runtime = await runtime_factory(stream_fn=text_stream("done"))
    chat = ChatController(runtime)

    ids = [f"bg_cap_{i}" for i in range(runtime.agent.MAX_AUTO_WAKES + 2)]
    for job_id in ids:
        cleanup_jobs.append(job_id)
        _finished_job(job_id)

    await chat.submit("go")
    await _settle(chat, timeout=20.0)

    delivered = [i for i in ids if get_job_manager()._jobs[i].delivered]
    assert len(delivered) == len(ids)
    # One restart carried them all, so exactly one unit of budget was spent.
    assert runtime.agent._wake_spent == 1


async def test_the_injected_message_is_visible_in_the_transcript(
    runtime_factory, cleanup_jobs
):
    """The TUI and the session file are event-driven.

    A wakeup the user cannot see restarts the run with no visible cause, and a
    resumed session would replay an answer whose input is missing.
    """
    runtime = await runtime_factory(stream_fn=text_stream("done"))
    chat = ChatController(runtime)
    cleanup_jobs.append("bg_visible")
    _finished_job("bg_visible")

    await chat.submit("go")
    await _settle(chat)

    rendered = [view.text for view in chat.transcript if view.kind == "user"]
    assert any("<background-result" in text for text in rendered)


async def test_a_job_finishing_after_the_run_ended_wakes_the_session(
    runtime_factory, cleanup_jobs
):
    """The whole point of the feature: the run is already over.

    A run-end scan cannot see a job that is still running when the turn ends;
    the completion has to reach the controller.
    """
    runtime = await runtime_factory(stream_fn=text_stream("done"))
    chat = ChatController(runtime)
    cleanup_jobs.append("bg_late")
    job = _finished_job("bg_late")
    job.status = "running"  # started during the run, finishes only later

    await chat.submit("go")
    await _settle(chat)
    assert job.delivered is False  # nothing to collect yet

    job._buffer.add(b"late output\n")
    job.status = "ok"
    get_job_manager()._announce_finished(job)

    await _settle(chat)
    assert job.delivered is True
    injected = [
        message
        for message in runtime.agent.messages
        if getattr(message, "background", False)
    ]
    assert len(injected) == 1
    assert "late output" in injected[0].content


async def test_a_late_completion_is_ignored_while_a_run_is_in_flight(
    runtime_factory, cleanup_jobs
):
    runtime = await runtime_factory(stream_fn=gated_stream_late())
    chat = ChatController(runtime)
    cleanup_jobs.append("bg_busy")
    job = _finished_job("bg_busy")
    job.status = "running"

    task = asyncio.create_task(chat.submit("go"))
    await asyncio.sleep(0.05)
    assert chat.status.running is True

    job.status = "ok"
    get_job_manager()._announce_finished(job)
    await asyncio.sleep(0.05)

    assert job.delivered is False  # the live run owns it

    await task


async def test_an_errored_session_is_not_woken_by_a_late_completion(
    runtime_factory, cleanup_jobs
):
    """A 401 must not re-fire itself once per landing background job."""

    async def error_stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[TextContent(text="")],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="error",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        yield AssistantEvent(type="done", partial=partial, reason="error")

    runtime = await runtime_factory(stream_fn=error_stream)
    chat = ChatController(runtime)
    cleanup_jobs.append("bg_after_error")
    job = _finished_job("bg_after_error")
    job.status = "running"

    await chat.submit("go")
    await _settle(chat)
    assert runtime.agent.termination == "error"

    job.status = "ok"
    get_job_manager()._announce_finished(job)
    await _settle(chat)

    assert job.delivered is False
