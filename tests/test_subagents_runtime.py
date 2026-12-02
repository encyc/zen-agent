"""TaskManager: the process-level registry for background child runs.

Moved verbatim from ``tests/test_task.py`` (2026-11-07 cleanup Task 12); the
registry now lives in ``zenagent.agent.task_registry`` and stays re-exported
from ``zenagent.agent.subagents_runtime``, which is what these tests import.
"""

import asyncio

# --- TaskManager: process-level registry for background children -------------


def test_task_manager_start_and_wait_roundtrip():
    async def main():
        from zenagent.agent.subagents_runtime import get_task_manager

        manager = get_task_manager()

        def factory(_run):
            async def run():
                return "envelope-text", {"status": "ok"}

            return run()

        run = manager.start("call-1", "Research", "child-model", factory)
        assert run.task_id.startswith("task_")
        assert run.status == "running"
        assert (run.call_id, run.name, run.model_id) == ("call-1", "Research", "child-model")

        done = await manager.wait(run.task_id, timeout_s=5)
        assert done is run
        assert done.status == "ok"
        assert done.envelope == "envelope-text"
        assert done.details == {"status": "ok"}

    asyncio.run(main())


def test_task_manager_wait_is_idempotent_after_completion():
    async def main():
        from zenagent.agent.subagents_runtime import get_task_manager

        manager = get_task_manager()

        def factory(_run):
            async def run():
                return "e", {}

            return run()

        run = manager.start("call-1", "T", "m", factory)
        first = await manager.wait(run.task_id, timeout_s=5)
        second = await manager.wait(run.task_id, timeout_s=5)
        assert first is second and first.envelope == "e"

    asyncio.run(main())


def test_task_manager_unknown_id_raises_with_known_list():
    async def main():
        from zenagent.agent.subagents_runtime import UnknownTaskError, get_task_manager

        manager = get_task_manager()

        def factory(_run):
            async def run():
                return "e", {}

            return run()

        run = manager.start("call-1", "T", "m", factory)
        await manager.wait(run.task_id, timeout_s=5)
        try:
            await manager.wait("task_nope", timeout_s=1)
        except UnknownTaskError as exc:
            assert exc.task_id == "task_nope"
            assert run.task_id in exc.known
        else:
            raise AssertionError("expected UnknownTaskError")

    asyncio.run(main())


def test_task_manager_running_call_ids_tracks_lifecycle():
    async def main():
        import asyncio as aio

        from zenagent.agent.subagents_runtime import get_task_manager

        manager = get_task_manager()
        gate = aio.Event()

        def factory(_run):
            async def run():
                await gate.wait()
                return "e", {}

            return run()

        run = manager.start("call-1", "T", "m", factory)
        assert manager.running_call_ids() == {"call-1"}
        gate.set()
        await manager.wait(run.task_id, timeout_s=5)
        assert manager.running_call_ids() == set()

    asyncio.run(main())


def test_task_manager_retention_keeps_last_32():
    async def main():
        from zenagent.agent.subagents_runtime import (
            TASK_RUN_RETENTION,
            UnknownTaskError,
            get_task_manager,
        )

        manager = get_task_manager()

        def factory(_run):
            async def run():
                return "e", {}

            return run()

        first = manager.start("call-0", "T", "m", factory)
        await manager.wait(first.task_id, timeout_s=5)
        for i in range(1, TASK_RUN_RETENTION + 1):
            run = manager.start(f"call-{i}", "T", "m", factory)
            await manager.wait(run.task_id, timeout_s=5)

        assert len(manager.ids()) == TASK_RUN_RETENTION
        try:
            await manager.wait(first.task_id, timeout_s=1)
        except UnknownTaskError:
            pass
        else:
            raise AssertionError("oldest completed run should have been pruned")

    asyncio.run(main())


def test_task_manager_error_run_carries_status_details():
    async def main():
        from zenagent.agent.subagents_runtime import get_task_manager

        manager = get_task_manager()

        def factory(_run):
            async def run():
                raise RuntimeError("boom")

            return run()

        run = manager.start("call-1", "T", "m", factory)
        done = await manager.wait(run.task_id, timeout_s=5)
        assert done.status == "error"
        assert done.details.get("status") == "error"
        assert "boom" in done.envelope

    asyncio.run(main())


# --- kill: per-task stop -----------------------------------------------------


def test_kill_stops_a_running_run_cooperatively():
    """The stop hook lands first: the child winds down and reports honestly."""
    import asyncio

    from zenagent.agent.subagents_runtime import TaskManager

    async def main():
        manager = TaskManager()
        gate = asyncio.Event()

        def factory(run):
            run._stop = gate.set

            async def body():
                await gate.wait()
                return "<task-result status='aborted'>", {"status": "aborted"}

            return body()

        run = manager.start("call-1", "Worker", "m", factory)
        stopped = await manager.kill(run.task_id, grace_s=1)

        assert stopped is run
        assert gate.is_set()
        assert stopped.status == "aborted"  # the child's outcome, not "ok"
        assert stopped.envelope.startswith("<task-result")

    asyncio.run(main())


def test_kill_without_a_stop_hook_cancels_hard_and_records_the_run():
    """A child that never registered a stop hook still ends with a record."""
    import asyncio

    from zenagent.agent.subagents_runtime import TaskManager

    async def main():
        manager = TaskManager()
        gate = asyncio.Event()

        def factory(_run):
            async def body():
                await gate.wait()
                return "never", {}

            return body()

        run = manager.start("call-1", "Stuck", "m", factory)
        stopped = await manager.kill(run.task_id, grace_s=0.01)

        assert stopped.status == "aborted"
        # The cancellation path synthesises the envelope the dying coroutine
        # never got to build.
        assert "<task-result" in stopped.envelope
        assert 'status="aborted"' in stopped.envelope
        assert 'reason="killed"' in stopped.envelope

    asyncio.run(main())


def test_kill_records_stats_through_the_abort_sink():
    import asyncio

    from zenagent.agent.subagents_runtime import TaskManager

    async def main():
        manager = TaskManager()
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
        stopped = await manager.kill(run.task_id, grace_s=0.01)

        assert stopped.details["tokens"] == 77
        assert stopped.details["turns"] == 3
        assert 'tokens="77"' in stopped.envelope
        assert 'turns="3"' in stopped.envelope

    asyncio.run(main())


def test_kill_is_idempotent_once_the_run_ended():
    import asyncio

    from zenagent.agent.subagents_runtime import TaskManager

    async def main():
        manager = TaskManager()

        def factory(_run):
            async def body():
                return "e", {"status": "ok"}

            return body()

        run = manager.start("call-1", "T", "m", factory)
        await manager.wait(run.task_id, timeout_s=5)
        again = await manager.kill(run.task_id)

        assert again is run
        assert again.status == "ok"
        assert again.envelope == "e"

    asyncio.run(main())


def test_kill_unknown_id_raises_with_the_known_list():
    import asyncio

    import pytest as _pytest

    from zenagent.agent.subagents_runtime import TaskManager, UnknownTaskError

    async def main():
        manager = TaskManager()

        with _pytest.raises(UnknownTaskError) as caught:
            await manager.kill("task_404")
        assert caught.value.known == []

    asyncio.run(main())
