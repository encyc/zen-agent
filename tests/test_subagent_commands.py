"""Tests for /subagents command and /jobs isolation from subagents."""

from __future__ import annotations

import asyncio

import pytest

from zenagent.app.background_commands import run_jobs_command
from zenagent.app.subagent_commands import run_subagents_command
from zenagent.subagent.registry import close_subagent_manager, get_subagent_manager


@pytest.fixture(autouse=True)
async def _cleanup_subagents():
    yield
    await close_subagent_manager()


async def test_subagents_list_steer_kill():
    manager = get_subagent_manager()
    gate = asyncio.Event()
    steered: list[str] = []
    stopped = False

    def factory(run):
        run._steer = lambda msg: steered.append(msg)

        def _stop():
            nonlocal stopped
            stopped = True
            gate.set()

        run._stop = _stop

        async def _coro():
            await gate.wait()
            return "done", {"status": "aborted" if stopped else "ok"}

        return _coro()

    assert "no running" in (await run_subagents_command("")).lower()

    run = manager.start("call-1", "researcher", "test-model", factory)
    listed = await run_subagents_command("")
    assert run.subagent_id in listed
    assert "researcher" in listed
    assert "running" in listed

    steer_out = await run_subagents_command(f"steer {run.subagent_id} focus on tests")
    assert run.subagent_id in steer_out
    assert steered == ["focus on tests"]

    kill_out = await run_subagents_command(f"kill {run.subagent_id}")
    assert run.subagent_id in kill_out
    assert stopped is True
    assert run.status == "aborted"

    # Finished subagents are no longer listed as running.
    assert "no running" in (await run_subagents_command("")).lower()


async def test_jobs_ignores_subagents():
    manager = get_subagent_manager()
    gate = asyncio.Event()

    def factory(_run):
        async def _coro():
            await gate.wait()
            return "done", {"status": "ok"}

        return _coro()

    run = manager.start("call-2", "worker", "test-model", factory)
    try:
        jobs_out = await run_jobs_command("")
        assert run.subagent_id not in jobs_out

        kill_out = await run_jobs_command(f"kill {run.subagent_id}")
        assert run.status == "running"
        assert "unknown" in kill_out.lower() or run.subagent_id in kill_out
    finally:
        gate.set()
        await manager.wait(run.subagent_id, timeout_s=2.0)
