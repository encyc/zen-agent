"""Agent.inject_background_results: finished background output enters context."""

import pytest

from zenagent.agent import Agent
from zenagent.providers.catalog import Model
from zenagent.providers.compat import CompatFlags
from zenagent.subagent.registry import SubagentRun, get_subagent_manager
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
    manager = get_subagent_manager()
    run = SubagentRun(
        subagent_id="sub_test_1",
        call_id="call_1",
        name="worker",
        model_id="test/model",
        started_at=1.0,
        status="ok",
        envelope="<subagent-result>done</subagent-result>",
    )
    manager._runs[run.subagent_id] = run
    yield run
    manager._runs.pop(run.subagent_id, None)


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


async def test_injects_a_finished_subagent_envelope(finished_run):
    agent = make_agent()

    assert await agent.inject_background_results() == 1

    injected = agent.messages[-1]
    assert injected.background is True
    assert '<background-result job="sub_test_1"' in injected.content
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


async def test_wake_budget_allows_16_parallel_completions_without_chaining():
    """10 staggered background results from the original user turn all wake cleanly (< 16)."""
    agent = make_agent()
    manager = get_job_manager()

    for i in range(10):
        job = Job(id=f"bg_stagger_{i}", command="echo hi", timeout_s=600.0)
        job.status = "ok"
        job.exit_code = 0
        job.duration_ms = 5
        job._buffer.add(b"hi\n")
        manager._jobs[job.id] = job
        try:
            assert await agent.wake_for_background_results() is True
        finally:
            manager._jobs.pop(job.id, None)

    assert agent._wake_spent == 10
    assert agent._chained_wakes == 0


async def test_chained_wake_budget_stops_after_3_nested_spawns():
    """Each auto-wake turn spawns a new background job; 4th chained wake returns False."""
    from conftest import text_stream

    from zenagent.agent.active_run import current_id

    manager = get_job_manager()
    spawn_counter = 0

    def spawning_stream(model, messages, tools, options):
        nonlocal spawn_counter
        spawn_counter += 1
        job = Job(
            id=f"bg_chain_{spawn_counter}",
            command="echo chain",
            timeout_s=600.0,
            run_id=current_id(),
        )
        job.status = "ok"
        job.exit_code = 0
        job.duration_ms = 5
        job._buffer.add(b"chain\n")
        manager._jobs[job.id] = job
        manager._spawn_counts[job.run_id] = manager._spawn_counts.get(job.run_id, 0) + 1
        return text_stream("spawned")(model, messages, tools, options)

    agent = make_agent()
    agent.stream_fn = spawning_stream
    agent.reset_wake_budget()

    try:
        # Initial user turn spawns bg_chain_1.
        await agent.prompt("start")
        assert agent._chained_wakes == 0

        # Auto-wake turns 1, 2, 3 each wake and spawn a new job.
        for expected_chain in (1, 2, 3):
            assert await agent.wake_for_background_results() is True
            await agent.continue_()
            assert agent._chained_wakes == expected_chain

        # 4th chained wake is blocked by MAX_CHAINED_WAKES == 3.
        assert await agent.wake_for_background_results() is False
    finally:
        for i in range(1, spawn_counter + 1):
            manager._jobs.pop(f"bg_chain_{i}", None)

