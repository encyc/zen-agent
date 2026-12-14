"""Tests for zenagent.subagent.registry (SubagentManager, SubagentRun, envelope_text)."""

from __future__ import annotations

import asyncio

import pytest

from zenagent.agent import active_run, background_result
from zenagent.subagent.registry import (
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
