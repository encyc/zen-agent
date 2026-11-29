import time

import pytest

from zenagent.app.automation_due import (
    due_tasks,
    effective_anchor,
    expired_once_tasks,
)
from zenagent.app.automation_schedule import Schedule
from zenagent.app.automation_store import RunRecord, Task, new_task_id


def _local(y, mo, d, h, mi):
    return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))


def _task(schedule, *, anchor_at=0, status="active", title="日报", project="/p"):
    return Task(
        id=new_task_id(),
        title=title,
        prompt="跑",
        project=project,
        schedule=schedule,
        status=status,
        anchor_at=int(anchor_at),
    )


def _run(task, *, started_at, ended_at=None, status="running", trigger="schedule", slot_time=0):
    return RunRecord(
        run_id=f"r_{started_at}",
        task_id=task.id,
        title=task.title,
        project=task.project,
        session="/p/s.jsonl",
        run_number=1,
        trigger=trigger,
        missed=0,
        anchor=int(slot_time),
        started_at=int(started_at),
        ended_at=int(ended_at) if ended_at is not None else None,
        status=status,
    )


def test_a_fresh_task_waits_for_its_first_slot():
    task = _task(Schedule.parse("daily 08:30"), anchor_at=_local(2026, 11, 28, 8, 31))
    assert due_tasks([task], {}, _local(2026, 11, 28, 9, 0)) == []


def test_an_overrunning_run_supersedes_its_next_slot():
    task = _task(Schedule.parse("every 5m"), anchor_at=_local(2026, 11, 28, 11, 55))
    # A round started 12:00 (slot 11:55 passed), still running at 12:08: the
    # 12:00 slot was consumed by a round that is still going — nothing due.
    run = _run(task, started_at=_local(2026, 11, 28, 12, 0), status="running")
    assert due_tasks([task], {run.run_id: run}, _local(2026, 11, 28, 12, 8)) == []
    # The same round finishing at 12:07 (ledger's terminal row wins): the
    # 12:05 slot is superseded; 12:10 is due at 12:11.
    done = _run(task, started_at=_local(2026, 11, 28, 12, 0), ended_at=_local(2026, 11, 28, 12, 7), status="done")
    assert due_tasks([task], {run.run_id: run, done.run_id: done}, _local(2026, 11, 28, 12, 11))[0].slot == _local(2026, 11, 28, 12, 10)


def test_a_slot_missed_while_closed_is_caught_up():
    task = _task(Schedule.parse("daily 08:30"), anchor_at=_local(2026, 11, 25, 8, 40))
    done = _run(task, started_at=_local(2026, 11, 25, 8, 30), ended_at=_local(2026, 11, 25, 8, 40), status="done")
    # The morning after: the 26th 08:30 slot was missed while closed → due now.
    due = due_tasks([task], {done.run_id: done}, _local(2026, 11, 26, 9, 0))
    assert len(due) == 1
    assert due[0].slot == _local(2026, 11, 26, 8, 30)
    assert due[0].missed == 0
    assert due[0].trigger == "catchup"
    # Three days later: only the most recent slot is caught up; the ones in
    # between are counted, not run.
    late = due_tasks([task], {done.run_id: done}, _local(2026, 11, 28, 9, 0))
    assert late[0].slot == _local(2026, 11, 28, 8, 30)
    assert late[0].missed == 2
    assert late[0].trigger == "catchup"


def test_a_fresh_trigger_is_schedule_when_on_time():
    task = _task(Schedule.parse("daily 08:30"), anchor_at=_local(2026, 11, 28, 7, 0))
    due = due_tasks([task], {}, _local(2026, 11, 28, 8, 30))
    assert due[0].trigger == "schedule"


def test_resuming_or_editing_never_runs_at_once():
    now = _local(2026, 11, 28, 10, 0)
    task = _task(Schedule.parse("daily 09:00"), anchor_at=now)
    assert due_tasks([task], {}, now) == []


def test_a_task_with_a_run_in_flight_is_never_due():
    task = _task(Schedule.parse("daily 08:30"), anchor_at=_local(2026, 11, 26, 8, 0))
    run = _run(task, started_at=_local(2026, 11, 26, 8, 30), status="running")
    due = due_tasks([task], {run.run_id: run}, _local(2026, 11, 28, 9, 0))
    assert due == []


@pytest.mark.parametrize("status", ["paused", "completed", "expired"])
def test_only_active_tasks_are_due(status):
    task = _task(Schedule.parse("daily 08:30"), anchor_at=_local(2026, 11, 1, 8, 0), status=status)
    assert due_tasks([task], {}, _local(2026, 11, 28, 9, 0)) == []


def test_once_is_caught_up_within_a_day_and_expires_after():
    at = _local(2026, 12, 1, 9, 0)
    task = _task(Schedule.parse("once 2026-12-01 09:00"), anchor_at=_local(2026, 11, 30, 9, 0))
    # 20h late: still worth running.
    due = due_tasks([task], {}, at + 20 * 3600)
    assert len(due) == 1
    assert due[0].slot == at
    assert due[0].trigger == "catchup"
    assert expired_once_tasks([task], {}, at + 20 * 3600) == []
    # 25h late: a stale reminder firing now is worse than not firing.
    assert due_tasks([task], {}, at + 25 * 3600) == []
    assert expired_once_tasks([task], {}, at + 25 * 3600) == [task]


def test_due_list_is_ordered_by_slot():
    early = _task(Schedule.parse("daily 09:00"), anchor_at=_local(2026, 11, 20, 8, 0), title="早")
    late = _task(Schedule.parse("daily 11:00"), anchor_at=_local(2026, 11, 20, 8, 0), title="晚")
    due = due_tasks([late, early], {}, _local(2026, 11, 28, 12, 0))
    assert [item.task.id for item in due] == [early.id, late.id]
    assert [item.slot for item in due] == sorted(item.slot for item in due)


def test_effective_anchor_prefers_the_newest_end():
    task = _task(Schedule.parse("daily 08:30"), anchor_at=1000)
    assert effective_anchor(task, {}) == 1000
    run = _run(task, started_at=2000, ended_at=3000, status="done")
    assert effective_anchor(task, {run.run_id: run}) == 3000
    run2 = _run(task, started_at=4000, ended_at=5000, status="done")
    assert effective_anchor(task, {run.run_id: run, run2.run_id: run2}) == 5000
    # An in-flight round (no ended_at) does not move the anchor: due_tasks
    # keeps the task non-due via the running check, not via the anchor.
    live = _run(task, started_at=6000, status="running")
    assert effective_anchor(task, {live.run_id: live}) == 1000
