"""The in-host scheduler: due tasks, the queue, push frames, startup rewind."""

import asyncio
import json
import os
import time

import pytest
from conftest import sequenced_stream

from tests.automation_helpers import (
    gated_hanging_stream,
    make_host,
    real_prepare,
)
from zenagent.app.automation_schedule import Schedule
from zenagent.app.automation_store import (
    RunLog,
    RunRecord,
    Task,
    TaskStore,
    new_task_id,
    scheduler_lock_path,
)
from zenagent.app.file_lock import try_lock, unlock
from zenagent.cli.rpc.automations import (
    AutomationScheduler,
    active_scheduler,
    attach,
    detach,
    set_scheduler,
)
from zenagent.cli.rpc.errors import Refusal


def _task(project, title="日报", schedule="every 1m", **changes):
    fields: dict = {
        "id": new_task_id(),
        "title": title,
        "prompt": "跑脚本",
        "project": str(project),
        "schedule": Schedule.parse(schedule),
        "anchor_at": int(time.time()) - 120,
    }
    fields.update(changes)
    return Task(**fields)


async def _ready_host(tmp_path, monkeypatch, *, stream=None, max_slots=4):
    project = tmp_path / "proj"
    project.mkdir(parents=True, exist_ok=True)
    host, writes = await make_host(
        tmp_path,
        monkeypatch,
        max_slots=max_slots,
        prepare=real_prepare(stream or sequenced_stream(["结论"])),
    )
    return host, writes, project


async def wait_until(fn, timeout=45.0, what="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if fn():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def gated_sleep():
    """A sleep that records every delay and never returns (nap parked)."""
    delays: list[float] = []

    async def sleep(seconds: float) -> None:
        delays.append(seconds)
        await asyncio.Event().wait()  # only _nap's cancel lets it go

    return sleep, delays


def _frames(writes: list[dict]) -> list[dict]:
    """Only the scheduler's push frames (the runtime's message events share
    the same wire shape and arrive on the same line writer)."""
    return [
        frame["event"]
        for frame in writes
        if frame.get("type") == "event"
        and isinstance(frame.get("event"), dict)
        and frame["event"].get("type") == "automation_changed"
    ]


async def test_a_due_task_runs_and_the_user_slots_stay_put(
    tmp_path, monkeypatch, app_env
):
    host, _writes, project = await _ready_host(tmp_path, monkeypatch)
    user_slot = host.active
    TaskStore().add(_task(project))
    scheduler = AutomationScheduler(host)
    try:
        started = await scheduler.tick()
        assert started == 1
        assert len(scheduler.in_flight()) == 1
        assert host.active is user_slot  # the private slot never got activated
        await wait_until(lambda: not scheduler.in_flight())
        rows = RunLog().history(_first_task_id())
        assert rows[0].status == "done"
        assert rows[0].summary == "结论"
        assert rows[0].run_number == 1
        assert TaskStore().load()[0].run_count == 1
    finally:
        await scheduler.stop()


def _first_task_id() -> str:
    return TaskStore().load()[0].id


async def test_run_now_starts_within_the_call(tmp_path, monkeypatch, app_env):
    host, _writes, project = await _ready_host(tmp_path, monkeypatch)
    # Not due on its own: the loop's first tick must start nothing.
    task = _task(project, anchor_at=int(time.time()) + 3600)
    TaskStore().add(task)
    scheduler = AutomationScheduler(host)
    try:
        assert await scheduler.start() is True
        found, row, queued = await scheduler.run_now(task.id)
        assert queued is False
        assert row is not None and row.status == "running"
        assert row.trigger == "manual"
        assert found.id == task.id
        assert task.id in {r.task_id for r in scheduler.in_flight().values()}
        await wait_until(lambda: not scheduler.in_flight())
        assert RunLog().history(task.id)[0].status == "done"
    finally:
        await scheduler.stop()


async def test_stop_run_records_stopped(tmp_path, monkeypatch, app_env):
    stream, gate = gated_hanging_stream()
    host, _writes, project = await _ready_host(tmp_path, monkeypatch, stream=stream)
    task = _task(project, anchor_at=int(time.time()) + 3600)
    TaskStore().add(task)
    # The abort token is cooperative: a stream parked on the gate never
    # yields, so settle's short grace is what actually ends the round.
    scheduler = AutomationScheduler(host, settle_grace_s=2.0)
    try:
        await scheduler.start()
        _found, _row, queued = await scheduler.run_now(task.id)
        assert queued is False
        assert await scheduler.stop_run(task.id) is True
        await wait_until(lambda: not scheduler.in_flight())
        assert RunLog().history(task.id)[0].status == "stopped"
        assert await scheduler.stop_run(task.id) is False  # nothing left to stop
    finally:
        gate.set()
        await scheduler.stop()


async def test_no_free_slot_queues_then_runs_when_one_frees(
    tmp_path, monkeypatch, app_env
):
    stream, gate = gated_hanging_stream()
    host, _writes, project = await _ready_host(
        tmp_path, monkeypatch, stream=stream, max_slots=1
    )
    # Pin the only slot with an interactive run parked on the gate.
    await host.active.chat.submit("占用")
    TaskStore().add(_task(project))
    scheduler = AutomationScheduler(host, settle_grace_s=2.0)
    try:
        started = await scheduler.tick()
        assert started == 0
        queue = scheduler.queued()
        assert len(queue) == 1 and queue[0].reason == "no-slot"
        # The user's run ends; the slot frees; the next tick launches the round.
        gate.set()
        await wait_until(lambda: not host.active.pinned, what="slot free")
        started = await scheduler.tick()
        assert started == 1
        assert scheduler.queued() == []
        await wait_until(lambda: not scheduler.in_flight())
        assert RunLog().history(_first_task_id())[0].status == "done"
    finally:
        gate.set()
        await scheduler.stop()


async def test_two_due_tasks_run_one_at_a_time(tmp_path, monkeypatch, app_env):
    host, _writes, project = await _ready_host(tmp_path, monkeypatch)
    store = TaskStore()
    first = store.add(_task(project, title="甲"))  # every 1m: every minute
    second = store.add(_task(project, title="乙", schedule="every 2m"))  # even minutes
    scheduler = AutomationScheduler(host)
    try:
        assert await scheduler.tick() == 1
        assert len(scheduler.in_flight()) == 1
        # One round leads and the other waits; WHICH one leads depends on
        # where the clock sits (乙's grid ⊆ 甲's grid, so its newest missed
        # slot can be the earlier one — earliest slot first, per the rule).
        started_ids = {row.task_id for row in scheduler.in_flight().values()}
        assert len(started_ids) == 1
        waiting = scheduler.queued()
        assert len(waiting) == 1
        assert waiting[0].task.id not in started_ids
        await wait_until(lambda: not scheduler.in_flight())
        # The queued task launches on the next tick, never alongside. Under
        # suite load a tick can land between two of this test's statements,
        # so retry until the second round is the one in flight.
        deadline = time.monotonic() + 45

        def both_done() -> bool:
            rows = RunLog().load()
            return any(
                r.task_id == first.id and r.status == "done" for r in rows.values()
            ) and any(
                r.task_id == second.id and r.status == "done" for r in rows.values()
            )

        while time.monotonic() < deadline and not both_done():
            if not scheduler.in_flight():
                assert await scheduler.tick() <= 1
            await asyncio.sleep(0.2)
        await wait_until(lambda: not scheduler.in_flight())
        assert RunLog().history(first.id)[0].status == "done"
        assert RunLog().history(second.id)[0].status == "done"
    finally:
        await scheduler.stop()


async def test_startup_marks_interrupted_and_catches_up(tmp_path, monkeypatch, app_env):
    host, _writes, project = await _ready_host(tmp_path, monkeypatch)
    task = _task(project)
    TaskStore().add(task)
    # A crashed previous life left a running row with a real session file.
    session = tmp_path / "sessions" / "crashed.jsonl"
    session.parent.mkdir(parents=True, exist_ok=True)
    session.write_text("{}", encoding="utf-8")
    crashed_at = int(time.time()) - 120
    os.utime(session, (crashed_at, crashed_at))
    anchor_before = 1_000_000_000
    RunLog().append(
        RunRecord(
            run_id="r_crash",
            task_id=task.id,
            title=task.title,
            project=task.project,
            session=str(session),
            run_number=2,
            trigger="schedule",
            missed=0,
            anchor=anchor_before,
            started_at=crashed_at,
            status="running",
        )
    )
    sleep, _delays = gated_sleep()
    scheduler = AutomationScheduler(host, sleep=sleep)
    try:
        assert await scheduler.start() is True
        await wait_until(
            lambda: any(r.status == "done" for r in RunLog().history(task.id)),
            what="catch-up round",
        )
        history = RunLog().history(task.id)
        interrupted = next(r for r in history if r.status == "interrupted")
        assert interrupted.run_id == "r_crash"
        assert interrupted.ended_at == crashed_at  # the session file's mtime
        done = history[0]
        assert done.status == "done"
        # The anchor was rewound before the catch-up: the done row remembers
        # the effective anchor it was computed from (mtime > rewound anchor).
        assert done.anchor == crashed_at
        assert session.exists()  # a real file is never deleted by a rewind
    finally:
        await scheduler.stop()


async def test_a_second_scheduler_stays_inactive(tmp_path, monkeypatch, app_env):
    host, _writes, _project = await _ready_host(tmp_path, monkeypatch)
    held = try_lock(scheduler_lock_path())
    assert held is not None
    try:
        scheduler = AutomationScheduler(host)
        assert await scheduler.start() is False
        assert scheduler.active is False
        with pytest.raises(Refusal):
            await scheduler.run_now("whatever")
    finally:
        unlock(held)


async def test_a_vanished_project_is_failed_and_the_loop_survives(
    tmp_path, monkeypatch, app_env
):
    host, _writes, project = await _ready_host(tmp_path, monkeypatch)
    store = TaskStore()
    # A past `once`: due exactly once — after the failure moves the anchor,
    # it never comes due again, no matter how far apart the ticks land.
    gone = store.add(
        _task(
            project / "never-made",
            title="失踪",
            schedule=f"once {time.strftime('%Y-%m-%d %H:%M', time.localtime(time.time() - 60))}",
            anchor_at=0,
        )
    )
    store.add(_task(project, title="健在"))
    scheduler = AutomationScheduler(host)
    try:
        assert await scheduler.tick() == 1  # the healthy one ran; the loop lives
        rows = RunLog().history(gone.id)
        assert rows[0].status == "failed"
        assert "project directory" in (rows[0].error or "")
        assert TaskStore().load()[0].anchor_at > 0  # moved to now: no tight retry
        # The next tick is quiet and does not raise.
        assert await scheduler.tick() == 0
        assert len(RunLog().history(gone.id)) == 1
    finally:
        await scheduler.stop()


async def test_an_external_edit_is_seen_on_the_next_tick(
    tmp_path, monkeypatch, app_env
):
    host, writes, project = await _ready_host(tmp_path, monkeypatch)
    TaskStore().add(_task(project, anchor_at=int(time.time()) + 3600))
    scheduler = AutomationScheduler(host)
    try:
        await scheduler.tick()  # baseline: no change, no frame
        assert _frames(writes) == []
        TaskStore().add(_task(project, title="后来", schedule="daily 07:00"))
        await scheduler.tick()
        events = _frames(writes)
        assert len(events) == 1
        assert events[0]["type"] == "automation_changed"
        assert events[0]["reason"] == "tasks_changed"
    finally:
        await scheduler.stop()


async def test_push_frames_on_start_finish_and_change(tmp_path, monkeypatch, app_env):
    host, writes, project = await _ready_host(tmp_path, monkeypatch)
    task = TaskStore().add(_task(project))
    scheduler = AutomationScheduler(host)
    try:
        await scheduler.tick()
        started_frame = next(f for f in _frames(writes) if f["reason"] == "run_started")
        assert started_frame == {
            "type": "automation_changed",
            "reason": "run_started",
            "task_id": task.id,
            "run_id": started_frame["run_id"],
            "status": "running",
        }
        live_row = scheduler.in_flight()[started_frame["run_id"]]
        assert live_row.status == "running"
        await wait_until(lambda: not scheduler.in_flight())
        finished = next(f for f in _frames(writes) if f["reason"] == "run_finished")
        assert finished["task_id"] == task.id
        assert finished["run_id"] == started_frame["run_id"]
        assert finished["status"] == "done"
        # An external edit still announces itself.
        TaskStore().add(_task(project, title="另外", schedule="daily 07:00"))
        await scheduler.tick()
        assert any(f["reason"] == "tasks_changed" for f in _frames(writes))
    finally:
        await scheduler.stop()


async def test_a_finished_once_task_completes_and_old_runs_are_pruned(
    tmp_path, monkeypatch, app_env
):
    host, _writes, project = await _ready_host(tmp_path, monkeypatch)
    fires_at = int(time.time()) + 2
    task = _task(
        project,
        schedule=f"once {time.strftime('%Y-%m-%d %H:%M', time.localtime(fires_at))}",
        run_count=2,
        keep_runs=2,
        anchor_at=0,
    )
    TaskStore().add(task)
    unclaimed = tmp_path / "sessions" / "old-unclaimed.jsonl"
    claimed = tmp_path / "sessions" / "old-claimed.jsonl"
    for path, claimed_now in ((unclaimed, False), (claimed, True)):
        path.parent.mkdir(parents=True, exist_ok=True)
        marks = [{"type": "automation", "kind": "start", "taskId": task.id, "at": 1}]
        if claimed_now:
            marks.append({"type": "automation", "kind": "claim", "at": 2})
        path.write_text(
            "\n".join(json.dumps(mark) for mark in marks) + "\n", encoding="utf-8"
        )
    log = RunLog()
    for index, (row_id, path, ended) in enumerate(
        (("r_old1", unclaimed, fires_at - 7200), ("r_old2", claimed, fires_at - 3600))
    ):
        log.append(
            RunRecord(
                run_id=row_id,
                task_id=task.id,
                title=task.title,
                project=task.project,
                session=str(path),
                run_number=index + 1,
                trigger="schedule",
                missed=0,
                anchor=0,
                started_at=ended - 60,
                ended_at=ended,
                status="done",
            )
        )
    scheduler = AutomationScheduler(host)
    try:
        assert await scheduler.tick(now=fires_at + 30) == 1
        await wait_until(lambda: not scheduler.in_flight())
        assert TaskStore().load()[0].status == "completed"  # once + done
        history = RunLog().history(task.id)
        assert len(history) == 2  # keep_runs=2: the oldest row was pruned
        assert all(row.run_id != "r_old1" for row in history)
        assert not unclaimed.exists()  # an unclaimed log session goes to trash
        assert (unclaimed.parent / ".trash" / unclaimed.name).exists()
        assert claimed.exists()  # the user spoke there: it survives
    finally:
        await scheduler.stop()


async def test_attach_registers_and_detach_stops(tmp_path, monkeypatch, app_env):
    host, _writes, project = await _ready_host(tmp_path, monkeypatch)
    # Not due: the loop's background ticks stay quiet while the test runs.
    TaskStore().add(_task(project, anchor_at=int(time.time()) + 3600))
    await attach(host, enabled=True)
    scheduler = active_scheduler()
    assert isinstance(scheduler, AutomationScheduler)
    assert scheduler is not None and scheduler.active is True
    await detach()
    assert active_scheduler() is None
    assert scheduler.active is False


@pytest.fixture(autouse=True)
def _restore_scheduler_registry():
    yield
    set_scheduler(None)


async def test_a_running_round_is_persisted_until_it_settles(
    tmp_path, monkeypatch, app_env
):
    """Review C2: the round's row goes to runs.jsonl while it runs, so an app
    killed mid-round leaves a rewindsable line; the terminal row supersedes
    it by run_id."""
    stream, gate = gated_hanging_stream()
    host, _writes, project = await _ready_host(tmp_path, monkeypatch, stream=stream)
    task = _task(project, anchor_at=int(time.time()) + 3600)
    TaskStore().add(task)
    scheduler = AutomationScheduler(host, settle_grace_s=2.0)
    try:
        await scheduler.start()
        _found, row, _queued = await scheduler.run_now(task.id)
        assert row is not None
        live_rows = RunLog().running()
        assert [r.run_id for r in live_rows] == [row.run_id]
        assert live_rows[0].status == "running"
        assert live_rows[0].session == row.session
        gate.set()  # let the round finish
        await wait_until(lambda: not scheduler.in_flight())
        history = RunLog().history(task.id)
        assert [r.run_id for r in history] == [row.run_id]  # same id, one row
        assert history[0].status == "done"
        assert RunLog().running() == []
    finally:
        gate.set()
        await scheduler.stop()


async def test_run_now_queues_when_a_round_is_in_flight(tmp_path, monkeypatch, app_env):
    """Review I2: the manual ask waits its turn like any due round — the
    serial-run constraint holds for run_now too."""
    stream, gate = gated_hanging_stream()
    host, _writes, project = await _ready_host(tmp_path, monkeypatch, stream=stream)
    store = TaskStore()
    first = store.add(_task(project, title="在跑"))
    second = store.add(_task(project, title="插队", schedule="daily 07:00"))
    scheduler = AutomationScheduler(host, settle_grace_s=2.0)
    try:
        assert await scheduler.start() is True
        assert await scheduler.tick() == 1  # first is in flight (parked)
        _found, row, queued = await scheduler.run_now(second.id)
        assert queued is True and row is None
        waiting = scheduler.queued()
        assert waiting[0].task.id == second.id
        assert waiting[0].trigger == "manual"
        # The manual ask leads the queue once the slot frees.
        gate.set()
        await wait_until(lambda: not scheduler.in_flight())
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline and second.id not in scheduler._live_by_task:
            if not scheduler.in_flight():
                assert await scheduler.tick() <= 1
            await asyncio.sleep(0.2)
        await wait_until(lambda: not scheduler.in_flight())
        assert RunLog().history(first.id)[0].status == "done"
        assert RunLog().history(second.id)[0].status == "done"
    finally:
        gate.set()
        await scheduler.stop()


async def test_a_task_beginning_is_not_runnable_again_mid_begin(
    tmp_path, monkeypatch, app_env
):
    """Review I3: between pop and begin's return the task is registered as
    starting, so a racing run_now cannot start a duplicate round."""
    stream, gate = gated_hanging_stream()
    host, _writes, project = await _ready_host(tmp_path, monkeypatch, stream=stream)
    task = _task(project, anchor_at=int(time.time()) - 120)
    TaskStore().add(task)
    scheduler = AutomationScheduler(host, settle_grace_s=2.0)
    begin_started = asyncio.Event()
    release_begin = asyncio.Event()
    real_begin = begin_impl()

    async def slow_begin(*args, **kwargs):
        begin_started.set()
        await release_begin.wait()
        return await real_begin(*args, **kwargs)

    monkeypatch.setattr("zenagent.cli.rpc.automations.begin", slow_begin)
    try:
        assert await scheduler.start() is True
        # The loop's own tick is what enters slow_begin.
        await begin_started.wait()
        _found, row, queued = await scheduler.run_now(task.id)
        assert queued is True and row is None  # the begin window is protected
        release_begin.set()
        # The real bootstrap's begin takes seconds; wait for the round to be
        # live (its persisted running row rides with it), then let it finish.
        await wait_until(lambda: bool(scheduler.in_flight()), what="begin to land")
        assert task.id in scheduler._live_by_task
        assert len(RunLog().running()) == 1
        gate.set()
        await wait_until(lambda: not scheduler.in_flight())
        assert task.id not in scheduler._live_by_task
        assert RunLog().history(task.id)[0].status == "done"
    finally:
        release_begin.set()
        gate.set()
        await scheduler.stop()


def begin_impl():
    from zenagent.cli.rpc.automations import begin as module_begin

    return module_begin
