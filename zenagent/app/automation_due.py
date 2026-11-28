"""When a task is due: one rule for every schedule kind (spec §7.2).

The rule: ``slot`` is the first schedule slot strictly after the *effective
anchor* — the task's ``anchor_at``, or the last round's ``ended_at``, whichever
is later. A past slot is due now; a future slot is not. From that one rule:

* a freshly created, resumed or re-scheduled task waits for its first slot
  (its anchor was just set to now);
* a round that overran its next slot supersedes it (the anchor is that
  round's end);
* a slot missed while the app was closed is caught up (the anchor still sits
  before it);
* the missed count is the slots *beyond* the one being run — those are
  counted, never replayed.

A run still in flight keeps its task out of the list entirely: the scheduler
runs one round at a time and never double-fires a task. A ``once`` slot more
than a day stale is not caught up — a reminder three days late firing now is
worse than not firing — it goes to :func:`expired_once_tasks` instead.
"""

from __future__ import annotations

from dataclasses import dataclass

from zenagent.app.automation_store import RunRecord, Task

__all__ = [
    "CATCHUP_LATE_S",
    "ONCE_EXPIRY_S",
    "Due",
    "due_tasks",
    "effective_anchor",
    "expired_once_tasks",
]

#: A slot this late is a catch-up (started well after its scheduled time).
CATCHUP_LATE_S = 60.0

#: A ``once`` slot this stale expires instead of firing.
ONCE_EXPIRY_S = 86400.0


@dataclass(frozen=True)
class Due:
    """One task that should run now, with what the round needs recorded."""

    task: Task
    slot: float
    missed: int
    trigger: str


def effective_anchor(task: Task, runs: dict[str, RunRecord]) -> float:
    """When the "next slot" countdown restarts from: the anchor or the end.

    The task's own ``anchor_at`` is the floor set at creation/resume/edit; a
    finished round moves the anchor to its ``ended_at``, which is what makes
    an overrunning round supersede its next slot. An in-flight round has no
    ``ended_at`` and does not move the anchor — the in-flight check in
    :func:`due_tasks` is what keeps that task quiet.
    """
    latest_end = max(
        (row.ended_at for row in runs.values() if row.task_id == task.id and row.ended_at is not None),
        default=0,
    )
    return max(float(task.anchor_at), float(latest_end))


def _has_run_in_flight(task: Task, runs: dict[str, RunRecord]) -> bool:
    return any(
        row.task_id == task.id and row.status == "running" for row in runs.values()
    )


#: Safety cap for the walk to the most recent missed slot: beyond this many
#: skipped periods the count is capped too (a 1-minute task closed for a
#: year is pathological; the number is informational, not money).
_MAX_MISSED_WALK = 10000


def _task_state(
    task: Task, runs: dict[str, RunRecord], now: float
) -> tuple[float, int, str] | None:
    """``(slot, missed, trigger)`` when the task is due, else ``None``."""
    slot = task.schedule.next_slot(effective_anchor(task, runs))
    if slot is None or slot > now:
        return None
    if task.schedule.kind == "once":
        if now - slot > ONCE_EXPIRY_S:
            return None  # handled by expired_once_tasks
        return slot, 0, "catchup" if now - slot > CATCHUP_LATE_S else "schedule"
    # The most recent missed slot is the one that runs (spec: catch up only
    # the newest); the slots between the anchor's next and it are counted.
    missed = 0
    while missed < _MAX_MISSED_WALK:
        nxt = task.schedule.next_slot(slot)
        if nxt is None or nxt > now:
            break
        slot = nxt
        missed += 1
    trigger = "catchup" if now - slot > CATCHUP_LATE_S else "schedule"
    return slot, missed, trigger


def due_tasks(
    tasks: list[Task], runs: dict[str, RunRecord], now: float
) -> list[Due]:
    """Every active task whose slot has passed, soonest first."""
    due: list[tuple[float, Due]] = []
    for task in tasks:
        if task.status != "active" or _has_run_in_flight(task, runs):
            continue
        state = _task_state(task, runs, now)
        if state is None:
            continue
        slot, missed, trigger = state
        due.append((slot, Due(task=task, slot=slot, missed=missed, trigger=trigger)))
    due.sort(key=lambda pair: pair[0])
    return [item for _, item in due]


def expired_once_tasks(
    tasks: list[Task], runs: dict[str, RunRecord], now: float
) -> list[Task]:
    """Active ``once`` tasks whose slot passed by more than a day: expire them."""
    expired: list[Task] = []
    for task in tasks:
        if task.status != "active" or task.schedule.kind != "once":
            continue
        if _has_run_in_flight(task, runs):
            continue
        slot = task.schedule.next_slot(effective_anchor(task, runs))
        if slot is not None and slot <= now and now - slot > ONCE_EXPIRY_S:
            expired.append(task)
    return expired
