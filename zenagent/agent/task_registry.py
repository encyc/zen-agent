"""The background-run registry: ``task_N`` runs, their lifecycle, and kill.

Homes what a *dispatched-but-background* child looks like from the outside:
its live progress, the envelope a stop produces, and :meth:`TaskManager.kill`.
The execution machinery (how a child is built, prompted and recorded) stays in
:mod:`zenagent.agent.subagents_runtime`, which re-exports this module's public
names so callers keep importing from one place.

No process group here: a child is a coroutine, so stopping it is a cooperative
abort followed by a bounded hard cancel, not a signal.
"""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import count

from zenagent.agent.background_result import (
    BackgroundResultItem,
    BackgroundResultSource,
    register_source,
)

__all__ = [
    "KILL_GRACE_S",
    "TASK_RUN_RETENTION",
    "TaskManager",
    "TaskRun",
    "UnknownTaskError",
    "close_task_manager",
    "envelope_text",
    "get_task_manager",
]


#: How the envelope explains a stop to the parent model. The parent only sees
#: this text, so a stop without a reason gets invented into one ("the child
#: blew its context"). ``{reason}``/``{turns}`` are filled per stop.
_STOP_NOTES = {
    "timeout": (
        "the child stopped at its timeout budget after {turns}; narrow "
        "the task and delegate again to continue."
    ),
    "killed": (
        "the parent killed the child after {turns}; what it had produced "
        "is above. Delegate again with a narrower task if you still need it."
    ),
}
_DEFAULT_STOP_NOTE = "the child stopped early ({reason}) after {turns}."


def _turns_label(turns: int) -> str:
    return f"{turns} turn" if turns == 1 else f"{turns} turns"


def envelope_text(
    name: str,
    status: str,
    duration_ms: int,
    cost: float,
    tokens: int,
    output: str,
    error: str,
    *,
    reason: str = "",
    turns: int = 0,
) -> str:
    body = (output or error or "(no output)").replace(
        "</task-result>", "&lt;/task-result&gt;"
    )
    if reason:
        # The parent model only sees this envelope: say *why* the run stopped,
        # or it invents an explanation (e.g. "the child blew its context").
        template = _STOP_NOTES.get(reason, _DEFAULT_STOP_NOTE)
        note = template.format(reason=reason, turns=_turns_label(turns))
        body += f"\n\n(partial output: {note})"
    attrs = f'name="{name}" status="{status}"'
    if reason:
        attrs += f' reason="{reason}" turns="{turns}"'
    return (
        f"<task-result {attrs} "
        f'duration_ms="{duration_ms}" cost="${cost:.6f}" tokens="{tokens}">\n'
        f"{body}\n</task-result>"
    )


class UnknownTaskError(KeyError):
    """A wait named a task id the manager does not know."""

    def __init__(self, task_id: str, known: list[str]) -> None:
        super().__init__(task_id)
        self.task_id = task_id
        #: Ids still known to the manager, in start order.
        self.known = known

    def __str__(self) -> str:
        return f"unknown task id {self.task_id!r}"


#: Completed runs retained per manager; older ones are pruned on completion.
TASK_RUN_RETENTION = 32

#: Seconds a killed child gets to finish its turn before it is cancelled hard.
#: A cooperative abort only lands at a turn boundary, so the grace is what
#: keeps a kill responsive when the child is streaming a long answer.
KILL_GRACE_S = 5.0


@dataclass
class TaskRun:
    """One background child known to the TaskManager.

    ``status`` is ``"running"`` until the monitor records the outcome; the
    envelope contract is the same tuple the sync path builds
    (``_run_child`` returns ``(envelope_text, details)``).
    """

    task_id: str
    call_id: str
    name: str
    model_id: str
    started_at: float
    status: str = "running"
    envelope: str = ""
    details: dict = field(default_factory=dict)
    #: Spend keys (subagent_cost/subagent_tokens) are forwarded to the hooks
    #: on the FIRST collection only; a re-wait re-reads the envelope text but
    #: must not double-count the run into the HUD.
    spend_reported: bool = False
    #: True once the envelope reached the transcript (injected or waited for).
    #: Distinct from ``spend_reported``: that guards accounting, this guards
    #: delivery — a result must enter the context exactly once.
    delivered: bool = False
    #: Set by :meth:`TaskManager.kill` so the terminal record can say why.
    stop_requested: bool = False
    #: Owning run, so one session never collects another's envelope (the
    #: manager is process-wide; sessions are not).
    run_id: str = ""
    _done: asyncio.Event = field(default_factory=asyncio.Event)
    _task: asyncio.Task | None = None
    _started_monotonic: float = field(default_factory=time.monotonic)
    #: Cooperative stop, registered by ``run_child`` (``child.abort``). The
    #: child winds down and reports ``aborted`` instead of dying mid-write.
    _stop: Callable[[], None] | None = None
    #: Terminal record for a hard cancel: writes the transcript end line and
    #: returns the stats the envelope needs. Registered by ``run_child``.
    _abort_sink: Callable[[], dict] | None = None
    #: Live progress for ``wait`` while the run is still in flight.
    _snapshot: Callable[[], dict] | None = None

    def progress(self) -> dict:
        """The running child's live progress (empty once it has no snapshot)."""
        snapshot = self._snapshot
        if snapshot is None:
            return {}
        try:
            return snapshot()
        except Exception:  # noqa: BLE001 - progress must never break a wait
            return {}


class TaskManager:
    """Registry of background child runs (mirrors ``jobs.JobManager``'s shape).

    Deliberately a parallel implementation, not a subclass: collection is
    retention-based — a completed envelope stays waitable until retention
    prunes it — where jobs are cleanup-on-wait, and there is no process
    group to kill. Runs belong to the loop that spawned them; a new loop
    abandons the old manager's runs (cancel best-effort, then drop).
    """

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._runs: dict[str, TaskRun] = {}
        self._retired: deque[str] = deque()
        #: Called once per finished run, so a host can wake an idle session
        #: whose background child nobody is waiting on.
        self._finish_hooks: list[Callable[[TaskRun], None]] = []
        self._counter = count(1)
        self._spawn_counts: dict[str, int] = {}

    # -- lifecycle ---------------------------------------------------------

    def start(self, call_id, name, model_id, coro_factory) -> TaskRun:
        """Register one run and spawn ``coro_factory(run)`` as a background task.

        The factory receives the run it belongs to: that is how the dispatch
        coroutine registers its cooperative stop hook and its progress
        snapshot without reaching back into the registry.
        """
        from zenagent.agent.active_run import current_id

        self._loop = asyncio.get_running_loop()
        task_id = f"task_{next(self._counter)}"
        run = TaskRun(
            task_id=task_id,
            call_id=call_id,
            name=name,
            model_id=model_id,
            started_at=time.time(),
            run_id=current_id(),
        )
        self._runs[task_id] = run
        self._spawn_counts[run.run_id] = self._spawn_counts.get(run.run_id, 0) + 1
        run._task = asyncio.create_task(self._monitor(run, coro_factory(run)))
        return run

    async def kill(self, task_id: str, *, grace_s: float = KILL_GRACE_S) -> TaskRun:
        """Stop a running child by id; idempotent once the run has ended.

        Cooperative first: ``child.abort()`` lets the run finish the turn it
        is in, write its transcript end line and report ``aborted`` honestly,
        instead of dying between two writes. A child that has not stopped
        after ``grace_s`` is cancelled outright — that path records the same
        terminal state from the cancellation handler. It never raises for an
        already-finished run: killing is a statement about the future, and a
        finished run has none.
        """
        self._loop = asyncio.get_running_loop()
        run = self._runs.get(task_id)
        if run is None:
            raise UnknownTaskError(task_id, self.ids())
        if run.status != "running":
            # kill returns this envelope as the tool result, same as a wait.
            run.delivered = True
            return run
        run.stop_requested = True
        # Let a just-dispatched monitor run once before touching it: a kill in
        # the same tick as the dispatch would otherwise cancel a task that
        # never started, losing the child's whole record.
        await asyncio.sleep(0)
        if run._stop is not None:
            with contextlib.suppress(Exception):
                run._stop()
        # Always give the run one grace window, even with no stop hook: the
        # dispatch coroutine registers its hook on its first step.
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(run._done.wait(), max(float(grace_s), 0.0))
        if run.status == "running" and run._task is not None:
            run._task.cancel()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(run._done.wait(), 2.0)
        if run.status != "running":
            # The envelope becomes this tool call's result, exactly like a
            # wait's — injecting it again would deliver the report twice.
            run.delivered = True
        return run

    async def wait(self, task_id: str, timeout_s: float = 120.0) -> TaskRun:
        """Block until ``task_id`` finishes (or the timeout), idempotently.

        A timeout returns the still-running run without killing it. Raises
        :class:`UnknownTaskError` for an id the manager does not know.
        """
        self._loop = asyncio.get_running_loop()
        run = self._runs.get(task_id)
        if run is None:
            raise UnknownTaskError(task_id, self.ids())
        if run.status == "running":
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(
                    run._done.wait(), timeout=max(float(timeout_s), 0.0)
                )
        if run.status != "running":
            # The envelope just entered the transcript as this tool result, so
            # a later run end must not inject it again as a background message.
            run.delivered = True
        return run

    async def close(self) -> None:
        """Cancel every in-flight run and drop the registry (shutdown/tests)."""
        runs = list(self._runs.values())
        self._runs.clear()
        for run in runs:
            if run._task is not None and not run._task.done():
                run._task.cancel()
        for run in runs:
            if run._task is not None:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await run._task

    def _abandon(self) -> None:
        """The loop is going away: cancel in-flight tasks, report the truth."""
        for run in self._runs.values():
            if run._task is not None and not run._task.done():
                run._task.cancel()
            if run.status == "running":
                run.status = "aborted"
                run._done.set()
        self._runs.clear()

    # -- introspection -----------------------------------------------------

    def running_call_ids(self) -> set[str]:
        """Call ids of runs still in flight (carry_task_dir skips these)."""
        return {
            run.call_id for run in self._runs.values() if run.status == "running"
        }

    def ids(self) -> list[str]:
        return list(self._runs)

    def list(self) -> list[TaskRun]:
        """Every retained run, in start order (finished ones until pruned)."""
        return list(self._runs.values())

    def add_finish_hook(
        self, hook: Callable[[TaskRun], None]
    ) -> Callable[[], None]:
        """Register a callback fired once per finished run; returns a remover."""
        self._finish_hooks.append(hook)

        def unsubscribe() -> None:
            if hook in self._finish_hooks:
                self._finish_hooks.remove(hook)

        return unsubscribe

    def _announce_finished(self, run: TaskRun) -> None:
        """Tell every hook a run reached a terminal state; isolate failures."""
        for hook in list(self._finish_hooks):
            # A bad hook must not kill the run that just finished.
            with contextlib.suppress(Exception):
                hook(run)

    def undelivered(self, run_id: str | None = None) -> builtins.list[TaskRun]:
        """Finished runs whose envelope has not reached the transcript yet.

        With ``run_id``, only that run's children (plus untagged ones) are
        returned: a second live session must not collect this one's envelope.
        """
        return sorted(
            (
                run
                for run in self._runs.values()
                if run.status != "running"
                and not run.delivered
                and (run_id is None or run.run_id in (run_id, ""))
            ),
            key=lambda run: (run.started_at, run.task_id),
        )

    def mark_delivered(self, task_id: str) -> None:
        """Record that an envelope reached the transcript; unknown ids ignored."""
        run = self._runs.get(str(task_id))
        if run is not None:
            run.delivered = True

    def drain_undelivered(self, owner_id: str) -> builtins.list[BackgroundResultItem]:
        """Return and mark delivered all finished runs for ``owner_id``."""
        items: builtins.list[BackgroundResultItem] = []
        for run in self.undelivered(owner_id):
            self.mark_delivered(run.task_id)
            items.append(
                BackgroundResultItem(
                    job_id=run.task_id,
                    status=run.status,
                    body=run.envelope,
                )
            )
        return items

    def spawn_count(self, owner_id: str) -> int:
        """Monotonic count of tasks spawned for ``owner_id``."""
        return self._spawn_counts.get(owner_id, 0)

    # -- internals ---------------------------------------------------------

    async def _monitor(self, run: TaskRun, coro) -> None:
        try:
            envelope, details = await coro
        except asyncio.CancelledError:
            run.status = "aborted"
            self._record_cancel(run)
        except Exception as exc:  # noqa: BLE001 - a child crash must not kill the manager
            run.status = "error"
            run.envelope = f"{type(exc).__name__}: {exc}"
            run.details = {"status": "error"}
        else:
            # The lifecycle is over; the *outcome* is the child's own status
            # (a cooperative kill returns normally with ``aborted``). Keeping
            # "ok" here would make a stopped child read like a success.
            run.status = str(details.get("status") or "ok")
            run.envelope = envelope
            run.details = details
        run._done.set()
        self._announce_finished(run)
        self._retire(run.task_id)

    @staticmethod
    def _record_cancel(run: TaskRun) -> None:
        """Write the terminal record a hard-cancelled run would otherwise lose.

        Cancelling a child skips the tail of ``run_child``, so the transcript
        end line, the ledger row and the envelope would all go missing while
        the run still reads ``aborted``. The abort sink is synchronous on
        purpose: this handler runs inside a cancellation.
        """
        stats: dict = {}
        if run._abort_sink is not None:
            with contextlib.suppress(Exception):
                stats = run._abort_sink() or {}
        if run.details:
            return
        turns = int(stats.get("turns", 0) or 0)
        run.envelope = envelope_text(
            run.name,
            "aborted",
            int(stats.get("duration_ms", 0) or 0),
            float(stats.get("cost", 0.0) or 0.0),
            int(stats.get("tokens", 0) or 0),
            "",
            "aborted",
            # A shutdown cancel is not a kill: only name the stop when the
            # parent actually asked for one.
            reason="killed" if run.stop_requested else "",
            turns=turns,
        )
        run.details = {"name": run.name, "status": "aborted", **stats}

    def _retire(self, task_id: str) -> None:
        self._retired.append(task_id)
        while len(self._retired) > TASK_RUN_RETENTION:
            victim = self._retired.popleft()
            self._runs.pop(victim, None)


#: The interactive frontend shares this module-level manager with ``wait``;
#: like :func:`zenagent.tools.jobs.get_job_manager`, a changed event loop
#: abandons the previous manager instead of leaking its tasks.
_task_manager: TaskManager | None = None


def get_task_manager() -> TaskManager:
    """Process-wide task manager bound to the current event loop."""
    global _task_manager
    loop = asyncio.get_running_loop()
    if _task_manager is None or _task_manager._loop is not loop:
        if _task_manager is not None:
            _task_manager._abandon()
        _task_manager = TaskManager()
        _task_manager._loop = loop
    return _task_manager


async def close_task_manager() -> None:
    """Close and forget the current manager (shutdown, test teardown)."""
    global _task_manager
    if _task_manager is not None:
        await _task_manager.close()
        _task_manager = None


def _current_task_manager() -> BackgroundResultSource | None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return None
    return get_task_manager()


register_source("tasks", _current_task_manager)

