"""Tests for zenagent.subagent.registry (SubagentManager, SubagentRun, envelope_text)."""

from __future__ import annotations

import asyncio

import pytest

from zenagent.agent import active_run, background_result
from zenagent.subagent.registry import (
    SUBAGENT_RUN_RETENTION,
    SubagentManager,
    SubagentRun,
    UnknownSubagentError,
    close_subagent_manager,
    envelope_text,
)


@pytest.mark.asyncio
async def test_sync_registration_never_triggers_wakeup_but_is_findable_by_sub_id():
    manager = SubagentManager()
    hook_calls: list[object] = []
    manager.add_finish_hook(hook_calls.append)

    with active_run.bind("owner-sync"):
        run = manager.register_sync(
            call_id="call_sync_1",
            name="inspect",
            model_id="test-model",
            profile_id="explorer",
            delegation_depth=1,
        )
        assert isinstance(run, SubagentRun)
        assert run.subagent_id == "sub_1"
        assert run.is_async is False
        assert run.delivered is True
        assert run.profile_id == "explorer"

        env = envelope_text(
            "inspect",
            "ok",
            12,
            0.001,
            10,
            "done",
            "",
            subagent_id=run.subagent_id,
            call_id=run.call_id,
        )
        manager.finish_sync(
            run,
            envelope=env,
            details={"name": "inspect", "status": "ok", "duration_ms": 12},
        )

    assert hook_calls == []
    assert manager.drain_undelivered("owner-sync") == []
    assert manager.spawn_count("owner-sync") == 0
    assert manager.find("sub_1") is run
    assert manager.find("call_sync_1") is run
    assert "<subagent-result id=\"sub_1\" call_id=\"call_sync_1\"" in run.envelope


@pytest.mark.asyncio
async def test_steer_running_child_succeeds_and_finished_child_raises():
    manager = SubagentManager()
    steered_messages: list[str] = []
    gate = asyncio.Event()

    async def worker(run: SubagentRun) -> tuple[str, dict]:
        run._steer = steered_messages.append
        await gate.wait()
        return "ok-env", {"status": "ok"}

    with active_run.bind("owner-steer"):
        run = manager.start("call_steer_1", "coder", "test-model", lambda r: worker(r))
        await asyncio.sleep(0)
        steered = manager.steer(run.subagent_id, "focus on tests")
        assert steered is run
        assert steered_messages == ["focus on tests"]

        gate.set()
        await manager.wait(run.subagent_id, timeout_s=2.0)

    with pytest.raises(ValueError, match="not running"):
        manager.steer(run.subagent_id, "too late")

    with pytest.raises(UnknownSubagentError):
        manager.steer("sub_999", "missing")


@pytest.mark.asyncio
async def test_wait_without_id_returns_first_finished_owner_child():
    manager = SubagentManager()
    slow_gate = asyncio.Event()
    fast_gate = asyncio.Event()

    async def slow_worker(_run: SubagentRun) -> tuple[str, dict]:
        await slow_gate.wait()
        return "slow-env", {"status": "ok"}

    async def fast_worker(_run: SubagentRun) -> tuple[str, dict]:
        await fast_gate.wait()
        return "fast-env", {"status": "ok"}

    with active_run.bind("owner-wait"):
        slow_run = manager.start("call_slow", "slow", "m", slow_worker)
        fast_run = manager.start("call_fast", "fast", "m", fast_worker)
        fast_gate.set()
        finished = await manager.wait(None, owner_id="owner-wait", timeout_s=2.0)

    assert finished is fast_run
    assert fast_run.delivered is True
    assert slow_run.status == "running"

    slow_gate.set()
    await manager.wait(slow_run.subagent_id, timeout_s=2.0)


@pytest.mark.asyncio
async def test_has_running_and_cancel_for_owner_scopes_strictly_by_owner_id():
    manager = SubagentManager()
    gate_a = asyncio.Event()
    gate_b = asyncio.Event()

    async def wait_a(_run: SubagentRun) -> tuple[str, dict]:
        await gate_a.wait()
        return "a", {"status": "ok"}

    async def wait_b(_run: SubagentRun) -> tuple[str, dict]:
        await gate_b.wait()
        return "b", {"status": "ok"}

    with active_run.bind("owner-a"):
        run_a = manager.start("call_a", "worker_a", "m", wait_a)
    with active_run.bind("owner-b"):
        run_b = manager.start("call_b", "worker_b", "m", wait_b)

    await asyncio.sleep(0)
    assert manager.has_running("owner-a") is True
    assert manager.has_running("owner-b") is True
    assert manager.has_running("owner-c") is False

    cancelled = await manager.cancel_for_owner("owner-a", grace_s=0.05)
    assert cancelled == 1
    assert manager.has_running("owner-a") is False
    assert run_a.status == "aborted"
    assert manager.has_running("owner-b") is True
    assert run_b.status == "running"

    gate_b.set()
    await manager.wait(run_b.subagent_id, timeout_s=2.0)
    assert "subagents" in set(background_result._SOURCES)
    await close_subagent_manager()


def test_envelope_text_includes_id_call_id_and_stop_notes():
    for reason in ("idle_timeout", "timeout_wind_down", "timeout", "killed"):
        text = envelope_text(
            "researcher",
            "truncated" if reason != "killed" else "aborted",
            250,
            0.01,
            100,
            "partial findings",
            "",
            subagent_id="sub_7",
            call_id="call_abc",
            reason=reason,
            turns=3,
        )
        assert 'id="sub_7"' in text
        assert 'call_id="call_abc"' in text
        assert f'reason="{reason}"' in text
        assert 'subagent(resume="sub_7"' in text


def _make_run(subagent_id: str, *, status: str = "ok", started_at: float = 1.0) -> SubagentRun:
    return SubagentRun(
        subagent_id=subagent_id,
        call_id=f"call_{subagent_id}",
        name="worker",
        model_id="test/model",
        started_at=started_at,
        status=status,
        envelope="<subagent-result/>",
    )


def test_undelivered_lists_only_finished_runs():
    manager = SubagentManager()
    manager._runs.update(
        {
            "sub_1": _make_run("sub_1", status="running"),
            "sub_2": _make_run("sub_2"),
        }
    )

    assert [run.subagent_id for run in manager.undelivered()] == ["sub_2"]


def test_undelivered_is_sorted_by_start_time():
    manager = SubagentManager()
    manager._runs["sub_2"] = _make_run("sub_2", started_at=20.0)
    manager._runs["sub_1"] = _make_run("sub_1", started_at=10.0)

    assert [run.subagent_id for run in manager.undelivered()] == ["sub_1", "sub_2"]


def test_mark_delivered_is_idempotent_and_ignores_unknown():
    manager = SubagentManager()
    run = _make_run("sub_1")
    manager._runs["sub_1"] = run

    manager.mark_delivered("sub_1")
    manager.mark_delivered("sub_1")
    assert run.delivered is True
    assert manager.undelivered() == []
    manager.mark_delivered("nope")  # no raise


def test_delivered_is_independent_of_spend_reported():
    manager = SubagentManager()
    run = _make_run("sub_1")
    manager._runs["sub_1"] = run
    run.spend_reported = True

    assert run.delivered is False
    assert [r.subagent_id for r in manager.undelivered()] == ["sub_1"]


@pytest.mark.asyncio
async def test_wait_marks_a_finished_run_delivered():
    manager = SubagentManager()
    run = _make_run("sub_1")
    manager._runs["sub_1"] = run

    returned = await manager.wait("sub_1", timeout_s=0.01)

    assert returned.delivered is True
    assert manager.undelivered() == []


@pytest.mark.asyncio
async def test_wait_does_not_mark_a_running_run_delivered():
    manager = SubagentManager()
    run = _make_run("sub_1", status="running")
    manager._runs["sub_1"] = run

    returned = await manager.wait("sub_1", timeout_s=0.01)

    assert returned.status == "running"
    assert returned.delivered is False


@pytest.mark.asyncio
async def test_kill_marks_a_terminal_run_delivered():
    """The envelope is the kill's tool result, so it must not be injected too."""
    manager = SubagentManager()
    run = _make_run("sub_1")
    manager._runs["sub_1"] = run

    killed = await manager.kill("sub_1", grace_s=0.0)

    assert killed.status != "running"
    assert killed.delivered is True
    assert manager.undelivered() == []


def test_finish_hooks_fire_on_a_subagent():
    manager = SubagentManager()
    run = _make_run("sub_1")
    manager._runs["sub_1"] = run
    seen: list[str] = []

    unsubscribe = manager.add_finish_hook(lambda finished: seen.append(finished.subagent_id))
    manager._announce_finished(run)
    assert seen == ["sub_1"]

    unsubscribe()
    manager._announce_finished(run)
    assert seen == ["sub_1"]


@pytest.mark.asyncio
async def test_start_stamps_the_owning_run():
    """Process-wide manager + two live sessions: the stamp is the only guard."""
    manager = SubagentManager()
    finished: list[SubagentRun] = []

    def factory(run: SubagentRun):
        async def body():
            finished.append(run)
            return ("<subagent-result/>", {"status": "ok"})

        return body()

    with active_run.bind("session-a"):
        run = manager.start("call_1", "w", "m", factory)

    assert run.run_id == "session-a"
    await manager.wait(run.subagent_id, timeout_s=5.0)


@pytest.mark.asyncio
async def test_subagent_manager_start_and_wait_roundtrip():
    manager = SubagentManager()

    def factory(_run):
        async def run():
            return "envelope-text", {"status": "ok"}

        return run()

    run = manager.start("call-1", "Research", "child-model", factory)
    assert run.subagent_id.startswith("sub_")
    assert run.status == "running"
    assert (run.call_id, run.name, run.model_id) == ("call-1", "Research", "child-model")

    done = await manager.wait(run.subagent_id, timeout_s=5)
    assert done is run
    assert done.status == "ok"
    assert done.envelope == "envelope-text"
    assert done.details == {"status": "ok"}


@pytest.mark.asyncio
async def test_subagent_manager_wait_is_idempotent_after_completion():
    manager = SubagentManager()

    def factory(_run):
        async def run():
            return "e", {}

        return run()

    run = manager.start("call-1", "T", "m", factory)
    first = await manager.wait(run.subagent_id, timeout_s=5)
    second = await manager.wait(run.subagent_id, timeout_s=5)
    assert first is second and first.envelope == "e"


@pytest.mark.asyncio
async def test_subagent_manager_unknown_id_raises_with_known_list():
    manager = SubagentManager()

    def factory(_run):
        async def run():
            return "e", {}

        return run()

    run = manager.start("call-1", "T", "m", factory)
    await manager.wait(run.subagent_id, timeout_s=5)
    with pytest.raises(UnknownSubagentError) as exc_info:
        await manager.wait("sub_nope", timeout_s=1)
    assert exc_info.value.subagent_id == "sub_nope"
    assert run.subagent_id in exc_info.value.known


@pytest.mark.asyncio
async def test_subagent_manager_running_call_ids_tracks_lifecycle():
    manager = SubagentManager()
    gate = asyncio.Event()

    def factory(_run):
        async def run():
            await gate.wait()
            return "e", {}

        return run()

    run = manager.start("call-1", "T", "m", factory)
    assert manager.running_call_ids() == {"call-1"}
    gate.set()
    await manager.wait(run.subagent_id, timeout_s=5)
    assert manager.running_call_ids() == set()


@pytest.mark.asyncio
async def test_subagent_manager_retention_keeps_last_32():
    manager = SubagentManager()

    def factory(_run):
        async def run():
            return "e", {}

        return run()

    first = manager.start("call-0", "T", "m", factory)
    await manager.wait(first.subagent_id, timeout_s=5)
    for i in range(1, SUBAGENT_RUN_RETENTION + 1):
        run = manager.start(f"call-{i}", "T", "m", factory)
        await manager.wait(run.subagent_id, timeout_s=5)

    assert len(manager.ids()) == SUBAGENT_RUN_RETENTION
    with pytest.raises(UnknownSubagentError):
        await manager.wait(first.subagent_id, timeout_s=1)


@pytest.mark.asyncio
async def test_subagent_manager_error_run_carries_status_details():
    manager = SubagentManager()

    def factory(_run):
        async def run():
            raise RuntimeError("boom")

        return run()

    run = manager.start("call-1", "T", "m", factory)
    done = await manager.wait(run.subagent_id, timeout_s=5)
    assert done.status == "error"
    assert done.details.get("status") == "error"
    assert "boom" in done.envelope


@pytest.mark.asyncio
async def test_kill_stops_a_running_run_cooperatively():
    """The stop hook lands first: the child winds down and reports honestly."""
    manager = SubagentManager()
    gate = asyncio.Event()

    def factory(run):
        run._stop = gate.set

        async def body():
            await gate.wait()
            return "<subagent-result status='aborted'>", {"status": "aborted"}

        return body()

    run = manager.start("call-1", "Worker", "m", factory)
    stopped = await manager.kill(run.subagent_id, grace_s=1)

    assert stopped is run
    assert gate.is_set()
    assert stopped.status == "aborted"
    assert stopped.envelope.startswith("<subagent-result")


@pytest.mark.asyncio
async def test_kill_without_a_stop_hook_cancels_hard_and_records_the_run():
    """A child that never registered a stop hook still ends with a record."""
    manager = SubagentManager()
    gate = asyncio.Event()

    def factory(_run):
        async def body():
            await gate.wait()
            return "never", {}

        return body()

    run = manager.start("call-1", "Stuck", "m", factory)
    stopped = await manager.kill(run.subagent_id, grace_s=0.01)

    assert stopped.status == "aborted"
    assert "<subagent-result" in stopped.envelope
    assert 'status="aborted"' in stopped.envelope
    assert 'reason="killed"' in stopped.envelope


@pytest.mark.asyncio
async def test_kill_records_stats_through_the_abort_sink():
    manager = SubagentManager()
    gate = asyncio.Event()

    def factory(run):
        def sink():
            return {"duration_ms": 1234, "cost": 0.5, "tokens": 77, "turns": 3}

        run._abort_sink = sink

        async def body():
            await gate.wait()
            return "never", {}

        return body()

    run = manager.start("call-1", "Stuck", "m", factory)
    stopped = await manager.kill(run.subagent_id, grace_s=0.01)

    assert stopped.details["tokens"] == 77
    assert stopped.details["turns"] == 3
    assert 'tokens="77"' in stopped.envelope
    assert 'turns="3"' in stopped.envelope


@pytest.mark.asyncio
async def test_kill_is_idempotent_once_the_run_ended():
    manager = SubagentManager()

    def factory(_run):
        async def body():
            return "e", {"status": "ok"}

        return body()

    run = manager.start("call-1", "T", "m", factory)
    await manager.wait(run.subagent_id, timeout_s=5)
    again = await manager.kill(run.subagent_id)

    assert again is run
    assert again.status == "ok"
    assert again.envelope == "e"


@pytest.mark.asyncio
async def test_kill_unknown_id_raises_with_the_known_list():
    manager = SubagentManager()

    with pytest.raises(UnknownSubagentError) as caught:
        await manager.kill("sub_404")
    assert caught.value.known == []


@pytest.mark.asyncio
async def test_owner_id_scopes_find_steer_kill_wait_and_ids():
    manager = SubagentManager()
    gate = asyncio.Event()

    async def worker(_run: SubagentRun) -> tuple[str, dict]:
        await gate.wait()
        return "ok", {"status": "ok"}

    with active_run.bind("owner-A"):
        run_a = manager.start("call-a", "A", "p/m", lambda r: worker(r))
    with active_run.bind("owner-B"):
        run_b = manager.start("call-b", "B", "p/m", lambda r: worker(r))

    try:
        assert manager.find("") is None
        assert manager.find(run_a.subagent_id, owner_id="owner-A") is run_a
        assert manager.find(run_a.subagent_id, owner_id="owner-B") is None
        assert manager.find("call-a", owner_id="owner-B") is None
        assert manager.ids(owner_id="owner-A") == [run_a.subagent_id]
        assert manager.ids(owner_id="owner-B") == [run_b.subagent_id]

        with pytest.raises(UnknownSubagentError) as steer_err:
            manager.steer(run_a.subagent_id, "hi", owner_id="owner-B")
        assert steer_err.value.known == [run_b.subagent_id]

        with pytest.raises(UnknownSubagentError) as wait_err:
            await manager.wait(run_a.subagent_id, owner_id="owner-B", timeout_s=0.05)
        assert wait_err.value.known == [run_b.subagent_id]

        with pytest.raises(UnknownSubagentError) as kill_err:
            await manager.kill(run_a.subagent_id, owner_id="owner-B")
        assert kill_err.value.known == [run_b.subagent_id]
    finally:
        gate.set()
        await asyncio.gather(
            manager.wait(run_a.subagent_id, timeout_s=2.0),
            manager.wait(run_b.subagent_id, timeout_s=2.0),
        )


