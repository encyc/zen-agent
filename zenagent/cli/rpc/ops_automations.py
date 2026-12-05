"""The ``automations`` wire domain: manage scheduled tasks from the desktop.

Host-level, like ``runs``: the desktop has to manage automations in projects
it has never opened, so **no op here constructs a Runtime**. Everything is a
file (``tasks.json`` / ``runs.jsonl``) plus, when it is alive, this host's
scheduler (:func:`~.automations.active_scheduler`). Without a scheduler the
read ops still work — a UI that hid its tasks because scheduling was off
would be lying about what is configured — and the control ops
(``run_now`` / ``stop``) refuse honestly: another Zen instance owns the
schedule lock, so starting a round from here would fight it.

Every write ends with ``scheduler.wake()`` when a scheduler is attached, so
the loop reacts to an edit within the same second instead of at its next
5-second tick.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from zenagent.app.automation_due import effective_anchor
from zenagent.app.automation_run import trash_run_sessions
from zenagent.app.automation_schedule import Schedule
from zenagent.app.automation_store import (
    PERMISSIONS,
    THINKING_LEVELS,
    RunLog,
    RunRecord,
    Task,
    TaskStore,
    find_task,
    new_task_id,
)
from zenagent.cli.rpc.automations import active_scheduler
from zenagent.cli.rpc.errors import Refusal, error_frame, failure_frame

__all__ = ["AutomationsOps"]

_RUN_VIEW_LIMIT = 50


def _schedule_argument(request: dict) -> Schedule:
    """The ``schedule`` field: the editor's raw text or a structured value."""
    raw = request.get("schedule")
    if isinstance(raw, dict):
        return Schedule.from_json(raw)
    if isinstance(raw, str) and raw.strip():
        return Schedule.parse(raw)
    raise Refusal("schedule is required")


def _optional_text(request: dict, key: str) -> str | None:
    value = request.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise Refusal(f"{key} must be a string")
    return value


def _optional_int(request: dict, key: str, *, minimum: int) -> int | None:
    value = request.get(key)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise Refusal(f"{key} must be an integer ≥ {minimum}")
    return value


def _load_list_state(store: TaskStore) -> tuple[list[Task], dict[str, RunRecord]]:
    return store.load(), RunLog().load()


def _load_task_with_runs(
    store: TaskStore, task_id: str
) -> tuple[Task, dict[str, RunRecord]]:
    found = find_task(store.load(), task_id)
    if found is None:
        raise Refusal(f"no automation task {task_id!r}", code="task_not_found")
    return found, RunLog().load()


def _task_history(runs_map: dict[str, RunRecord], task_id: str) -> list[RunRecord]:
    return sorted(
        (row for row in runs_map.values() if row.task_id == task_id),
        key=lambda row: row.started_at,
        reverse=True,
    )


class AutomationsOps:
    """Mixin: see :class:`~.host.RpcHost` for the composed dispatcher.

    ``_send`` comes from the composed host; it is declared here so this
    module type-checks on its own.
    """

    #: Provided by the composed :class:`~.host.RpcHost`; declared for mypy.
    def _send(self, payload: dict) -> None:  # type: ignore[empty-body]
        """Send one frame down the host's write line."""

    async def _automations_op(self, request: dict, request_id) -> None:
        op = str(request.get("op") or "")
        try:
            payload = await self._automations_payload(request, op)
        except Refusal as exc:
            self._send(
                error_frame(
                    request_id,
                    str(exc),
                    exc.code or "automations_refused",
                    {"op": op},
                )
            )
            return
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self._send(
                failure_frame(
                    request_id,
                    code="automations_failed",
                    message="automations failed",
                    exc=exc,
                    op=op,
                )
            )
            return
        self._send({"type": "result", "id": request_id, "ok": True, **payload})

    # -- the work ------------------------------------------------------------

    async def _automations_payload(self, request: dict, op: str) -> dict:
        scheduler = active_scheduler()
        if op == "list":
            store = TaskStore()
            tasks, runs_map = await asyncio.to_thread(_load_list_state, store)
            return {
                "tasks": [
                    self._task_view(task, scheduler, store, runs_map=runs_map)
                    for task in tasks
                ],
                "warnings": list(store.warnings),
                "schedulerActive": bool(scheduler is not None and scheduler.active),
            }
        if op == "preview":
            return self._preview(request)

        if op in ("create", "update", "delete", "set_enabled"):
            store = TaskStore()
            if op == "create":
                task = await asyncio.to_thread(self._create, store, request)
            elif op == "update":
                task = await asyncio.to_thread(self._update, store, request)
            elif op == "delete":
                await asyncio.to_thread(self._delete, store, request)
                self._wake(scheduler)
                return {"removed": True}
            else:
                task = await asyncio.to_thread(self._set_enabled, store, request)
            self._wake(scheduler)
            runs_map = await asyncio.to_thread(RunLog().load)
            return {"task": self._task_view(task, scheduler, store, runs_map=runs_map)}
        if op == "get":
            task_id = str(request.get("task_id") or "")
            store = TaskStore()
            found, runs_map = await asyncio.to_thread(
                _load_task_with_runs, store, task_id
            )
            history = _task_history(runs_map, found.id)[:_RUN_VIEW_LIMIT]
            return {
                "task": self._task_view(found, scheduler, store, runs_map=runs_map),
                "runs": [row.to_json() for row in history],
            }
        if op == "run_now":
            if scheduler is None or not scheduler.active:
                raise Refusal(
                    "another Zen instance is scheduling",
                    code="scheduler_inactive",
                )
            task, _row, _queued = await scheduler.run_now(
                str(request.get("task_id") or "")
            )
            runs_map = await asyncio.to_thread(RunLog().load)
            return {
                "task": self._task_view(
                    task, scheduler, TaskStore(), runs_map=runs_map
                )
            }
        if op == "stop":
            if scheduler is None or not scheduler.active:
                raise Refusal(
                    "another Zen instance is scheduling",
                    code="scheduler_inactive",
                )
            stopped = await scheduler.stop_run(str(request.get("task_id") or ""))
            return {"stopped": bool(stopped)}
        raise Refusal(f"unknown automations op: {op!r}")

    # -- writes ---------------------------------------------------------------

    def _create(self, store: TaskStore, request: dict) -> Task:
        title = _optional_text(request, "title") or ""
        prompt = _optional_text(request, "prompt") or ""
        project_dir = _optional_text(request, "project") or ""
        if not title.strip():
            raise Refusal("title is required")
        if not prompt.strip():
            raise Refusal("prompt is required")
        root = Path(project_dir).expanduser()
        if not project_dir.strip() or not root.is_dir():
            raise Refusal(f"project must be an existing directory: {project_dir!r}")
        schedule = _schedule_argument(request)
        permission = _optional_text(request, "permission")
        if permission is not None and permission not in PERMISSIONS:
            raise Refusal(f"permission must be one of {PERMISSIONS}")
        thinking = _optional_text(request, "thinking")
        if thinking is not None and thinking not in THINKING_LEVELS:
            raise Refusal(f"thinking must be one of {THINKING_LEVELS}")
        timeout = _optional_int(request, "timeout_minutes", minimum=1)
        keep_runs = _optional_int(request, "keep_runs", minimum=0)
        max_runs = _optional_int(request, "max_runs", minimum=1)
        model = _optional_text(request, "model")
        now = int(time.time())
        return store.add(
            Task(
                id=new_task_id(),
                title=title,
                prompt=prompt,
                project=str(root),
                schedule=schedule,
                model=model,
                permission=permission or "auto",
                thinking=thinking,
                timeout_minutes=timeout or 30,
                max_runs=max_runs,
                keep_runs=keep_runs if keep_runs is not None else 20,
                anchor_at=now,
                created_at=now,
                updated_at=now,
            )
        )

    def _update(self, store: TaskStore, request: dict) -> Task:
        task_id = str(request.get("task_id") or "")
        current = find_task(store.load(), task_id)
        if current is None:
            raise Refusal(f"no automation task {task_id!r}", code="task_not_found")
        changes: dict = {}
        for key in ("title", "prompt", "model", "permission", "thinking"):
            value = _optional_text(request, key)
            if value is not None:
                changes[key] = value or None if key in ("model", "thinking") else value
        schedule = request.get("schedule")
        if schedule is not None:
            changes["schedule"] = _schedule_argument(request)
        for key, minimum in (
            ("timeout_minutes", 1),
            ("keep_runs", 0),
            ("max_runs", 1),
        ):
            number = _optional_int(request, key, minimum=minimum)
            if request.get(key) is not None:
                changes[key] = number
        if "permission" in changes and changes["permission"] not in PERMISSIONS:
            raise Refusal(f"permission must be one of {PERMISSIONS}")
        if "thinking" in changes:
            thinking = changes["thinking"]
            if thinking is not None and thinking not in THINKING_LEVELS:
                raise Refusal(f"thinking must be one of {THINKING_LEVELS}")
        rescheduled = "schedule" in changes
        if rescheduled:
            # A new timetable counts from now — an edited 09:00 task must not
            # fire the moment the edit lands because its old anchor said so.
            changes["anchor_at"] = int(time.time())
        # NOTE: written as a tuple membership so the wire-contract scanner
        # (which reads `kind == "..."` literals in this package as request
        # kinds) does not mistake a schedule kind for one.
        if current.schedule.kind in ("once",) and current.status in (
            "completed",
            "expired",
        ):
            # A finished or expired reminder the user still edits is a task
            # they want again, not a museum piece.
            changes["status"] = "active"
        if not changes:
            raise Refusal("nothing to update")
        return store.update(task_id, **changes)

    def _set_enabled(self, store: TaskStore, request: dict) -> Task:
        task_id = str(request.get("task_id") or "")
        enabled = request.get("enabled")
        if not isinstance(enabled, bool):
            raise Refusal("enabled must be a boolean")
        current = find_task(store.load(), task_id)
        if current is None:
            raise Refusal(f"no automation task {task_id!r}", code="task_not_found")
        # Only paused ↔ active flips here. A completed or expired `once` task
        # stays finished — enabling is not editing it (update revives one
        # explicitly). Resuming from a pause restarts the countdown: nobody
        # wants the slot it slept through.
        changes: dict = {}
        if enabled and current.status == "paused":
            changes = {"status": "active", "anchor_at": int(time.time())}
        elif not enabled and current.status == "active":
            changes = {"status": "paused"}
        if not changes:
            return current
        return store.update(task_id, **changes)

    def _delete(self, store: TaskStore, request: dict) -> Task:
        task_id = str(request.get("task_id") or "")
        current = find_task(store.load(), task_id)
        if current is None:
            raise Refusal(f"no automation task {task_id!r}", code="task_not_found")
        # The claimed run sessions survive (they are conversations now); the
        # unclaimed ones are logs nobody ever spoke in — the one rule shared
        # with the scheduler's pruning, the CLI's rm and the agent tool.
        trash_run_sessions(current.id)
        store.remove(current.id)
        return current

    # -- reads ---------------------------------------------------------------

    def _task_view(
        self,
        task: Task,
        scheduler,
        store: TaskStore,
        *,
        runs_map: dict[str, RunRecord] | None = None,
    ) -> dict:
        """The wire shape of one task: its fields plus the derived trio."""
        loaded_runs = RunLog().load() if runs_map is None else runs_map
        view: dict = task.to_json()
        view["nextDue"] = (
            task.schedule.next_slot(effective_anchor(task, loaded_runs))
            if task.status == "active"
            else None
        )
        history = _task_history(loaded_runs, task.id)
        view["lastRun"] = history[0].to_json() if history else None
        view["current"] = self._current_view(task, scheduler)
        _ = store  # callers pass the store they loaded with; warnings ride on `list`
        return view

    def _current_view(self, task: Task, scheduler) -> dict | None:
        if scheduler is None:
            return None
        live = next(
            (
                row.to_json()
                for row in scheduler.in_flight().values()
                if row.task_id == task.id
            ),
            None,
        )
        queued = next(
            (item for item in scheduler.queued() if item.task.id == task.id), None
        )
        if live is None and queued is None:
            return None
        return {
            "run": live,
            "queued": queued is not None and live is None,
            "reason": queued.reason if queued is not None else "",
        }

    def _preview(self, request: dict) -> dict:
        try:
            schedule = _schedule_argument(request)
        except (ValueError, TypeError) as exc:
            return {"valid": False, "problem": str(exc), "next": []}
        cursor = time.time()
        slots: list[float] = []
        while len(slots) < 3:
            slot = schedule.next_slot(cursor)
            if slot is None:
                break
            slots.append(slot)
            cursor = slot
        return {"valid": True, "problem": None, "next": slots}

    # -- helpers ---------------------------------------------------------------

    def _wake(self, scheduler) -> None:
        if scheduler is not None:
            scheduler.wake()
