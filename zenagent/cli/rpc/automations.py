"""The automation scheduler living inside the ``zen rpc`` host (spec §7.4).

The desktop app's backend owns scheduling *and* execution: when the app is
closed nothing fires, which is the spec's chosen contract. One loop ticks
every ``WAKE_CAP_S`` or sooner (``wake`` interrupts the nap), derives due
tasks from the shared store, and runs each round through
:mod:`zenagent.cli.rpc.automation_exec` on a private slot — at most
``MAX_CONCURRENT_RUNS`` at a time, the rest queued (manual first). The UI
learns about everything through ``automation_changed`` push frames; readers
outside this process (the CLI, agent tools) see the same ``tasks.json`` /
``runs.jsonl`` files.

``runs.jsonl`` only ever receives terminal rows from here: a live round is
visible through :meth:`AutomationScheduler.in_flight`. A ``running`` row that
survives a crash (a headless CLI run killed mid-flight, a v1 leftover) is
rewound to ``interrupted`` on the first tick after startup, and the task's
anchor goes back to that row's anchor so the missed slot is caught up.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass, replace
from pathlib import Path

from zenagent.agent.subagents import trash_task_dir
from zenagent.app.automation_due import due_tasks, effective_anchor, expired_once_tasks
from zenagent.app.automation_store import (
    RunLog,
    RunRecord,
    Task,
    TaskStore,
    find_task,
    new_run_id,
    scheduler_lock_path,
)
from zenagent.app.file_lock import try_lock, unlock
from zenagent.app.records import session_origin
from zenagent.cli.rpc.automation_exec import (
    LiveRun,
    begin,
    request_stop,
    settle,
    warm_window,
)
from zenagent.cli.rpc.errors import Refusal
from zenagent.cli.rpc.slot_pool import evict_cold_warm_slots

__all__ = [
    "MAX_CONCURRENT_RUNS",
    "STOP_GRACE_S",
    "WAKE_CAP_S",
    "AutomationScheduler",
    "Queued",
    "active_scheduler",
    "attach",
    "detach",
    "set_scheduler",
]

#: The loop never sleeps longer than this, so a finished round's queued
#: successor starts within seconds even without a wake.
WAKE_CAP_S = 5.0

#: One round at a time (spec: 串行).
MAX_CONCURRENT_RUNS = 1

#: How long ``stop`` waits for in-flight rounds to wind down before cancelling.
STOP_GRACE_S = 5.0


@dataclass
class Queued:
    """One due round waiting for a slot (or for the current one to end)."""

    task: Task
    trigger: str
    missed: int
    anchor: int
    slot: float
    reason: str = ""  # "" or "no-slot" (every slot was busy at try time)


_scheduler: AutomationScheduler | None = None


def active_scheduler() -> AutomationScheduler | None:
    """The host's scheduler, or ``None`` before ``attach`` (ops refuse then)."""
    return _scheduler


def set_scheduler(scheduler: AutomationScheduler | None) -> None:
    global _scheduler
    _scheduler = scheduler


async def attach(host, *, enabled: bool) -> None:
    """Build this host's scheduler and start it when automations are enabled.

    One-time v1 housekeeping runs first (spec §7.12): migrate definitions
    from the per-project v1 files when no v2 store exists yet, and remove
    any leftover launchd/systemd daemon units — their KeepAlive would
    re-launch a scheduler-less process forever.
    """
    import time as _time

    from zenagent.app.automation_migrate import (
        legacy_units,
        migrate_v1,
        needs_migration,
        remove_legacy_units,
    )

    if needs_migration():
        migrate_v1(_time.time())
    units = legacy_units()
    if units:
        remove_legacy_units(units)
    scheduler = AutomationScheduler(host)
    set_scheduler(scheduler)
    if enabled:
        await scheduler.start()
        from zenagent.app.automation_run import set_live_runner

        set_live_runner(_scheduler_live_runner)


async def _scheduler_live_runner(task: Task) -> RunRecord | None:
    """The live-runner hook: rounds asked from THIS process go through the
    scheduler (visible live in the UI). ``None`` = not ours to run."""
    scheduler = active_scheduler()
    if scheduler is None or not scheduler.active:
        return None
    _found, row, _queued = await scheduler.run_now(task.id)
    return row


async def detach() -> None:
    """Forget the scheduler and stop it (server shutdown).

    The live-runner hook goes with it: after detach this process must fall
    back to headless rounds instead of asking a dead scheduler.
    """
    from zenagent.app.automation_run import set_live_runner

    scheduler = active_scheduler()
    set_scheduler(None)
    set_live_runner(None)
    if scheduler is not None:
        await scheduler.stop()


class AutomationScheduler:
    """Ticks due tasks, queues what cannot run yet, records what happened."""

    def __init__(
        self,
        host,
        *,
        clock=time.time,
        sleep=asyncio.sleep,
        settle_grace_s: float = 60.0,
    ) -> None:
        self._host = host
        self._clock = clock
        self._sleep = sleep
        self._settle_grace_s = settle_grace_s
        self._store = TaskStore()
        self._runs = RunLog()
        self._store.load()  # baseline the external-change stamp
        self._active = False
        self._stopped = False
        self._first_tick = True
        self._lock_fd: int | None = None
        self._loop_task: asyncio.Task | None = None
        self._wake_event = asyncio.Event()
        self._live: dict[str, LiveRun] = {}
        self._live_by_task: dict[str, str] = {}
        self._end_tasks: dict[str, asyncio.Task] = {}
        self._queue: list[Queued] = []
        #: Task ids between "popped" and "begin returned" — the begin window
        #: where neither _live_by_task nor the queue knows about them yet.
        self._starting: set[str] = set()
        self._tick_lock = asyncio.Lock()
        self._errors: list[str] = []

    # -- lifecycle -------------------------------------------------------------

    @property
    def active(self) -> bool:
        return self._active

    async def start(self) -> bool:
        """Take the machine-level scheduler lock and start the loop.

        ``False`` means another scheduler owns the lock (a second rpc host,
        a wedged predecessor): this one stays inactive and refuses to run.
        """
        if self._active:
            return True
        try:
            self._lock_fd = try_lock(scheduler_lock_path())
        except OSError:
            self._lock_fd = None  # a filesystem without locking schedules nowhere
        if self._lock_fd is None:
            self._active = False
            return False
        self._stopped = False
        self._first_tick = True
        self._wake_event.clear()
        self._active = True
        self._loop_task = asyncio.create_task(self._loop())
        return True

    async def stop(self) -> None:
        """Ask live rounds to stop, wait briefly, cancel stragglers, unlock."""
        self._stopped = True
        self._wake_event.set()
        for live in list(self._live.values()):
            request_stop(live)
        waiting = [
            task
            for task in ({self._loop_task} | set(self._end_tasks.values()))
            if task is not None and not task.done()
        ]
        if waiting:
            await asyncio.wait(waiting, timeout=STOP_GRACE_S)
        for task in waiting:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        self._release_lock()

    def wake(self) -> None:
        """Interrupt the current nap so the next tick happens now."""
        self._wake_event.set()

    def _release_lock(self) -> None:
        unlock(self._lock_fd)
        self._lock_fd = None
        self._active = False

    async def _loop(self) -> None:
        try:
            while not self._stopped:
                try:
                    await self.tick()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - the loop outlives any tick
                    self._errors.append(f"{time.strftime('%H:%M:%S')}: {exc!r}")
                    del self._errors[:-20]
                if self._stopped:
                    break
                await self._nap(await self._next_wake_s())
        finally:
            self._release_lock()

    async def _nap(self, seconds: float) -> None:
        """Sleep up to ``seconds``, cut short by :meth:`wake` or :meth:`stop`."""
        sleeper = asyncio.create_task(self._sleep(seconds))
        waker = asyncio.create_task(self._wake_event.wait())
        try:
            await asyncio.wait({sleeper, waker}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (sleeper, waker):
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        self._wake_event.clear()  # consume the wake; a stale set must not spin

    async def _next_wake_s(self) -> float:
        now = self._clock()
        has_no_slot = any(item.reason == "no-slot" for item in self._queue)
        if has_no_slot:
            return WAKE_CAP_S  # retrying a busy host every zero seconds helps nobody

        def _compute() -> float:
            runs = self._runs.load()
            nearest: float | None = None
            for task in self._store.load():
                if task.status != "active":
                    continue
                slot = task.schedule.next_slot(effective_anchor(task, runs))
                if slot is None:
                    continue
                gap = max(0.0, float(slot) - now)
                nearest = gap if nearest is None else min(nearest, gap)
            if nearest is None:
                return WAKE_CAP_S
            return min(nearest, WAKE_CAP_S)

        return await asyncio.to_thread(_compute)

    # -- reads -------------------------------------------------------------------

    def in_flight(self) -> dict[str, RunRecord]:
        """Live rounds by ``run_id`` (a round has no ``runs.jsonl`` row yet)."""
        return {run_id: live.row for run_id, live in self._live.items()}

    def queued(self) -> list[Queued]:
        """The queue, head first."""
        return list(self._queue)

    def notify(
        self, reason: str, *, task_id: str = "", run_id: str = "", status: str = ""
    ) -> None:
        self._host._send(
            {
                "type": "event",
                "event": {
                    "type": "automation_changed",
                    "reason": reason,
                    "task_id": task_id,
                    "run_id": run_id,
                    "status": status,
                },
            }
        )

    # -- one tick ----------------------------------------------------------------

    async def tick(self, now: float | None = None) -> int:
        """Run what is due now; returns how many rounds this tick started."""
        async with self._tick_lock:
            return await self._tick_locked(now=now)

    async def _tick_locked(self, now: float | None = None) -> int:
        moment = self._clock() if now is None else float(now)

        def _prepare_tick():
            tasks, changed = self._refresh_tasks()
            if self._first_tick:
                self._rewind_interrupted()
                for stale in expired_once_tasks(tasks, self._runs.load(), moment):
                    with contextlib.suppress(KeyError):
                        self._store.update(stale.id, status="expired")
                self._first_tick = False
                tasks = self._store.load()
            runs = self._runs.load()
            due = due_tasks(tasks, runs, moment)
            return changed, runs, due

        changed, runs, due = await asyncio.to_thread(_prepare_tick)
        if changed:
            self.notify("tasks_changed")
        for item in due:
            if (
                item.task.id in self._live_by_task
                or item.task.id in self._starting
                or self._is_queued(item.task.id)
            ):
                continue  # already running, starting, or waiting its turn
            if not Path(item.task.project).is_dir():
                await asyncio.to_thread(
                    self._record_failure,
                    item.task,
                    trigger=item.trigger,
                    missed=item.missed,
                    anchor=int(effective_anchor(item.task, runs)),
                    error="project directory does not exist",
                    now=moment,
                )
                continue
            self._queue.append(
                Queued(
                    task=item.task,
                    trigger=item.trigger,
                    missed=item.missed,
                    anchor=int(effective_anchor(item.task, runs)),
                    slot=item.slot,
                )
            )
        started = 0
        while self._queue and len(self._live) < MAX_CONCURRENT_RUNS:
            picked = self._pop_next()
            self._starting.add(picked.task.id)
            try:
                live = await begin(
                    self._host,
                    picked.task,
                    trigger=picked.trigger,
                    missed=picked.missed,
                    anchor=picked.anchor,
                    now=moment,
                    store=self._store,
                )
            except Refusal as exc:
                self._starting.discard(picked.task.id)
                if exc.code == "project_busy":
                    picked.reason = "no-slot"
                    self._queue.insert(0, picked)
                    break  # the host is full; the wake or the cap retries later
                await asyncio.to_thread(
                    self._record_failure,
                    picked.task,
                    trigger=picked.trigger,
                    missed=picked.missed,
                    anchor=picked.anchor,
                    error=str(exc),
                    now=moment,
                )
                continue
            except Exception as exc:  # noqa: BLE001 - RunSetupError and friends
                self._starting.discard(picked.task.id)
                await asyncio.to_thread(
                    self._record_failure,
                    picked.task,
                    trigger=picked.trigger,
                    missed=picked.missed,
                    anchor=picked.anchor,
                    error=str(exc) or exc.__class__.__name__,
                    now=moment,
                )
                continue
            self._starting.discard(picked.task.id)
            self._live[live.row.run_id] = live
            self._live_by_task[picked.task.id] = live.row.run_id
            # The row goes to disk while it runs: an app killed mid-round
            # leaves a `running` line behind, which the next startup rewinds
            # to `interrupted` and rewinds the anchor from — the missed slot
            # is caught up instead of silently lost (spec §7.4). The terminal
            # row below shares the run_id, so the last line wins.
            await asyncio.to_thread(self._runs.append, live.row)
            self._end_tasks[live.row.run_id] = asyncio.create_task(
                self._run_to_end(picked, live)
            )
            self.notify(
                "run_started",
                task_id=picked.task.id,
                run_id=live.row.run_id,
                status="running",
            )
            started += 1
        await evict_cold_warm_slots(self._host)
        return started

    # -- manual control ------------------------------------------------------------

    async def run_now(self, key: str) -> tuple[Task, RunRecord | None, bool]:
        """Start this task's round immediately (manual trigger), or queue it.

        Returns the task, the started row (or ``None``) and whether the round
        was queued instead of started.
        """
        if not self._active:
            raise Refusal(
                "the automation scheduler is not running", code="scheduler_inactive"
            )
        task = await asyncio.to_thread(
            lambda: find_task(self._store.load(), key)
        )
        if task is None:
            raise Refusal(f"no automation task {key!r}", code="task_not_found")
        run_id = self._live_by_task.get(task.id)
        if run_id is not None:
            return task, self._live[run_id].row, False
        if task.id in self._starting:
            return task, None, True  # a round of this task is mid-begin
        if self._is_queued(task.id):
            return task, None, True
        now = self._clock()
        anchor = int(
            effective_anchor(task, await asyncio.to_thread(self._runs.load))
        )
        # 串行: a manual ask waits its turn like any due round — a full host
        # never grows a second concurrent full-access run (spec §7.4).
        if len(self._live) + len(self._starting) >= MAX_CONCURRENT_RUNS:
            self._queue.insert(
                0,
                Queued(
                    task=task,
                    trigger="manual",
                    missed=0,
                    anchor=anchor,
                    slot=now,
                ),
            )
            self.wake()
            return task, None, True
        item = Queued(task=task, trigger="manual", missed=0, anchor=anchor, slot=now)
        self._starting.add(task.id)
        try:
            live = await begin(
                self._host,
                task,
                trigger="manual",
                missed=0,
                anchor=anchor,
                now=now,
                store=self._store,
            )
        except Refusal as exc:
            self._starting.discard(task.id)
            if exc.code == "project_busy":
                item.reason = "no-slot"
                self._queue.insert(0, item)
                return task, None, True
            row = await asyncio.to_thread(
                self._record_failure,
                task,
                trigger="manual",
                missed=0,
                anchor=anchor,
                error=str(exc),
                now=now,
            )
            return task, row, False
        except Exception as exc:  # noqa: BLE001 - RunSetupError and friends
            self._starting.discard(task.id)
            row = await asyncio.to_thread(
                self._record_failure,
                task,
                trigger="manual",
                missed=0,
                anchor=anchor,
                error=str(exc) or exc.__class__.__name__,
                now=now,
            )
            return task, row, False
        self._starting.discard(task.id)
        self._live[live.row.run_id] = live
        self._live_by_task[task.id] = live.row.run_id
        await asyncio.to_thread(
            self._runs.append, live.row
        )  # same running-row contract as tick()
        self._end_tasks[live.row.run_id] = asyncio.create_task(
            self._run_to_end(item, live)
        )
        self.notify(
            "run_started", task_id=task.id, run_id=live.row.run_id, status="running"
        )
        return task, live.row, False

    async def stop_run(self, key: str) -> bool:
        """Stop this task's live round, or drop it from the queue; ``True`` then."""
        task = await asyncio.to_thread(
            lambda: find_task(self._store.load(), key)
        )
        if task is None:
            return False
        run_id = self._live_by_task.get(task.id)
        if run_id is not None:
            request_stop(self._live[run_id])
            return True
        for index, item in enumerate(self._queue):
            if item.task.id == task.id:
                self._queue.pop(index)
                return True
        return False

    # -- internals -------------------------------------------------------------

    def _refresh_tasks(self) -> tuple[list[Task], bool]:
        """Re-read ``tasks.json`` when someone else touched it, and report."""
        if self._store.changed_since(self._store.stamp()):
            return self._store.load(), True  # load() re-stamps
        return self._store.load(), False

    def _is_queued(self, task_id: str) -> bool:
        return any(item.task.id == task_id for item in self._queue)

    def _pop_next(self) -> Queued:
        """The head: manual rounds first, then earliest slot."""
        order = sorted(
            range(len(self._queue)),
            key=lambda index: (
                self._queue[index].trigger != "manual",
                self._queue[index].slot,
            ),
        )
        return self._queue.pop(order[0])

    def _rewind_interrupted(self) -> None:
        """First tick after startup: crash leftovers become ``interrupted``.

        The task's anchor returns to the row's anchor, so the slot the
        interrupted round was computed from comes due again and is caught up.
        """
        for row in self._runs.running():
            try:
                ended = int(Path(row.session).stat().st_mtime)
            except OSError:
                ended = row.started_at
            self._runs.append(replace(row, status="interrupted", ended_at=ended))
            with contextlib.suppress(KeyError):
                self._store.update(row.task_id, anchor_at=row.anchor)

    def _record_failure(
        self,
        task: Task,
        *,
        trigger: str,
        missed: int,
        anchor: int,
        error: str,
        now: float,
    ) -> RunRecord:
        """A round that never started: one ``failed`` row, anchor moved on."""
        row = RunRecord(
            run_id=new_run_id(),
            task_id=task.id,
            title=task.title,
            project=task.project,
            session="",
            run_number=task.run_count + 1,
            trigger=trigger,
            missed=missed,
            anchor=anchor,
            started_at=int(now),
            ended_at=int(now),
            status="failed",
            error=error,
        )
        self._runs.append(row)
        with contextlib.suppress(KeyError):
            self._store.update(task.id, anchor_at=int(now))
        return row

    async def _run_to_end(self, item: Queued, live: LiveRun) -> None:
        """Settle one round, record it, retire the task if it is finished."""
        row = live.row
        now_moment = self._clock()
        keep_warm_s = await asyncio.to_thread(
            lambda: warm_window(self._store.load(), item.task.project, now_moment)
        )
        try:
            row = await settle(
                self._host,
                live,
                timeout_s=item.task.timeout_minutes * 60,
                keep_warm_s=keep_warm_s,
                now=self._clock,
                settle_grace_s=self._settle_grace_s,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a broken settle still leaves a row
            row = replace(
                live.row,
                status="failed",
                error=str(exc) or exc.__class__.__name__,
                ended_at=int(self._clock()),
            )
        def _finish_disk() -> None:
            self._runs.append(row)
            task = find_task(self._store.load(), row.task_id)
            if task is not None:
                # Tuple membership, not equality: the wire-contract scanner reads
                # `kind == "..."` literals in this package as request kinds, and a
                # schedule kind is not one.
                finished = row.status == "done" and (
                    task.schedule.kind in ("once",)
                    or (task.max_runs is not None and task.run_count >= task.max_runs)
                )
                if finished:
                    self._store.update(task.id, status="completed")
                for gone in self._runs.prune(task.id, task.keep_runs):
                    # An unclaimed run session is a log nobody ever spoke in; a
                    # claimed one is a conversation and survives the pruning.
                    if session_origin(Path(gone.session)) == "automation":
                        self._trash_session(Path(gone.session))

        try:
            await asyncio.to_thread(_finish_disk)
        finally:
            self._live.pop(row.run_id, None)
            self._live_by_task.pop(row.task_id, None)
            self._end_tasks.pop(row.run_id, None)
        self.notify(
            "run_finished", task_id=row.task_id, run_id=row.run_id, status=row.status
        )
        self.wake()  # a queued successor can start now, not at the next cap

    def _trash_session(self, path: Path) -> None:
        """Same destination as ``SessionsStore.delete``: ``<dir>/.trash``."""
        try:
            if not path.exists():
                return
            trash = path.parent / ".trash"
            trash.mkdir(parents=True, exist_ok=True)
            destination = trash / path.name
            if destination.exists():
                destination = trash / f"{path.stem}-{time.strftime('%H%M%S')}.jsonl"
            path.replace(destination)
            trash_task_dir(path, trash)
        except OSError:
            pass
