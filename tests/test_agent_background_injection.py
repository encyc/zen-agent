"""Agent.inject_background_results: finished background output enters context."""

import pytest

from zenagent.agent import Agent
from zenagent.agent.task_registry import TaskRun, get_task_manager
from zenagent.providers.catalog import Model
from zenagent.providers.compat import CompatFlags
from zenagent.tools.jobs import Job, get_job_manager
from zenagent.types import Cost


def model() -> Model:
    return Model(
        id="test-model",
        provider="test",
        api="openai-completions",
        base_url="https://api.test/v1",
        context_window=1000,
        max_tokens=100,
        reasoning=False,
        cost=Cost(),
        compat=CompatFlags(),
    )


def make_agent() -> Agent:
    return Agent(
        model=model(),
        system_prompt="You are a test agent.",
        api_key="k",
    )


@pytest.fixture
async def finished_job():
    manager = get_job_manager()
    job = Job(id="bg_test_1", command="echo hi", timeout_s=600.0)
    job.status = "ok"
    job.exit_code = 0
    job.duration_ms = 10
    job._buffer.add(b"hi\n")
    manager._jobs[job.id] = job
    yield job
    manager._jobs.pop(job.id, None)


@pytest.fixture
async def finished_run():
    manager = get_task_manager()
    run = TaskRun(
        task_id="task_test_1",
        call_id="call_1",
        name="worker",
        model_id="test/model",
        started_at=1.0,
        status="ok",
        envelope="<task-result>done</task-result>",
    )
    manager._runs[run.task_id] = run
    yield run
    manager._runs.pop(run.task_id, None)


async def test_injects_one_message_and_marks_delivered(finished_job):
    agent = make_agent()

    assert await agent.inject_background_results() == 1

    injected = agent.messages[-1]
    assert injected.background is True
    assert injected.steering is False
    assert '<background-result job="bg_test_1"' in injected.content
    assert "hi" in injected.content
    assert finished_job.delivered is True
    # A second call must not deliver the same result again.
    assert await agent.inject_background_results() == 0
    assert len(agent.messages) == 1


async def test_injects_a_finished_task_envelope(finished_run):
    agent = make_agent()

    assert await agent.inject_background_results() == 1

    injected = agent.messages[-1]
    assert injected.background is True
    assert '<background-result job="task_test_1"' in injected.content
    assert "done" in injected.content
    assert finished_run.delivered is True


async def test_injects_nothing_while_a_run_is_active(finished_job):
    agent = make_agent()
    agent._run = object()  # stand-in for the private run handle

    try:
        assert await agent.inject_background_results() == 0
        assert finished_job.delivered is False
        assert agent.messages == []
    finally:
        agent._run = None


async def test_a_still_running_job_is_not_injected():
    manager = get_job_manager()
    job = Job(id="bg_running", command="sleep 10", timeout_s=600.0)
    manager._jobs[job.id] = job
    try:
        agent = make_agent()
        assert await agent.inject_background_results() == 0
        assert agent.messages == []
    finally:
        manager._jobs.pop(job.id, None)


async def test_injection_announces_the_message_to_listeners(finished_job):
    """The transcript view and the session file are event-driven.

    A message appended without ``message_start``/``message_end`` is invisible
    in the TUI and never reaches the JSONL, so a resumed session replays an
    answer whose cause is missing.
    """
    agent = make_agent()
    seen: list[tuple[str, str]] = []
    agent.subscribe(
        lambda event: seen.append((event.type, type(event.message).__name__))
        if event.type in ("message_start", "message_end")
        else None
    )

    await agent.inject_background_results()

    assert seen == [
        ("message_start", "UserMessage"),
        ("message_end", "UserMessage"),
    ]
