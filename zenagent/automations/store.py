"""The automations store: machine-level task definitions and the run log.

Two files under ``~/.zenagent/automations/`` (tests re-point
``project.zenagent_home``):

* ``tasks.json`` — the task definitions. Written by the desktop backend, the
  CLI and the agent tools; read by everyone. Every write takes
  ``tasks.lock``, **re-reads from disk**, applies its change to that newest
  list and atomically replaces the file, so concurrent writers merge instead
  of clobbering. A corrupt file keeps the last good snapshot serving and
  warns — hand-editing it must never erase the user's tasks.
* ``runs.jsonl`` — one line per state transition of a run; the last line per
  ``runId`` wins, exactly like the project ledger. Appends take
  ``runs.lock``; a torn tail is skipped with a warning.

Nothing here reads the clock: callers pass timestamps in, so tests pin dates
without freezing time. Nothing imports the CLI layer or builds a Runtime.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from zenagent import project
from zenagent.automations.file_lock import exclusive_lock
from zenagent.automations.schedule import Schedule

__all__ = [
    "PERMISSIONS",
    "RUN_STATUSES",
    "TASK_STATUSES",
    "THINKING_LEVELS",
    "TRIGGERS",
    "RunLog",
    "RunRecord",
    "Task",
    "TaskStore",
    "automations_dir",
    "find_task",
    "new_run_id",
    "new_task_id",
    "runs_path",
    "scheduler_lock_path",
    "tasks_path",
]

_STORE_VERSION = 2

TASK_STATUSES = ("active", "paused", "completed", "expired")
PERMISSIONS = ("auto", "read-only")
RUN_STATUSES = ("running", "done", "failed", "stopped", "timeout", "interrupted")
TRIGGERS = ("schedule", "catchup", "manual")
#: Same vocabulary as the CLI flag (``zenagent.cli.flags.THINKING_CHOICES``);
#: re-declared because ``app/`` must not import ``cli/``.
THINKING_LEVELS = ("off", "low", "medium", "high", "max")

_LOCK = "tasks.lock"
_RUN_LOCK = "runs.lock"


def automations_dir() -> Path:
    """The machine-level automations directory."""
    return project.zenagent_home() / "automations"


def tasks_path() -> Path:
    return automations_dir() / "tasks.json"


def runs_path() -> Path:
    return automations_dir() / "runs.jsonl"


def scheduler_lock_path() -> Path:
    return automations_dir() / "scheduler.lock"


def new_task_id() -> str:
    return f"a_{secrets.token_hex(4)}"


def new_run_id() -> str:
    return f"r_{time.time_ns():x}{secrets.token_hex(4)}"


# -- task definitions ------------------------------------------------------


@dataclass(frozen=True)
class Task:
    """One automation task (spec §7.1).

    Next-due, the last result and any in-flight run are *not* stored — they
    are derived from ``anchor_at`` and ``runs.jsonl`` on demand.
    """

    id: str
    title: str
    prompt: str
    project: str
    schedule: Schedule
    status: str = "active"
    permission: str = "auto"
    model: str | None = None
    thinking: str | None = None
    timeout_minutes: int = 30
    max_runs: int | None = None
    keep_runs: int = 20
    run_count: int = 0
    anchor_at: int = 0
    created_at: int = 0
    updated_at: int = 0

    def __post_init__(self) -> None:
        """Validate at construction, not just at the JSON boundary: a task
        with a bad status or a zero timeout must not exist in memory either."""
        if self.status not in TASK_STATUSES:
            raise ValueError(f"unknown task status: {self.status!r}")
        if self.permission not in PERMISSIONS:
            raise ValueError(f"unknown permission: {self.permission!r}")
        if self.thinking is not None and self.thinking not in THINKING_LEVELS:
            raise ValueError(f"unknown thinking level: {self.thinking!r}")
        if self.timeout_minutes <= 0:
            raise ValueError("timeout_minutes must be a positive integer")
        if self.max_runs is not None and self.max_runs < 1:
            raise ValueError("max_runs must be a positive integer or null")
        if self.keep_runs < 0:
            raise ValueError("keep_runs must be a non-negative integer")

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "prompt": self.prompt,
            "project": self.project,
            "schedule": self.schedule.to_json(),
            "status": self.status,
            "permission": self.permission,
            "model": self.model,
            "thinking": self.thinking,
            "timeout_minutes": self.timeout_minutes,
            "max_runs": self.max_runs,
            "keep_runs": self.keep_runs,
            "run_count": self.run_count,
            "anchor_at": self.anchor_at,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_json(cls, raw: object) -> Task:
        if not isinstance(raw, dict):
            raise TypeError("task must be an object")
        title = raw.get("title")
        prompt = raw.get("prompt")
        project_dir = raw.get("project")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("task needs a title")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("task needs a prompt")
        if not isinstance(project_dir, str) or not project_dir.strip():
            raise ValueError("task needs a project directory")
        status = raw.get("status", "active")
        if status not in TASK_STATUSES:
            raise ValueError(f"unknown task status: {status!r}")
        permission = raw.get("permission", "auto")
        if permission not in PERMISSIONS:
            raise ValueError(f"unknown permission: {permission!r}")
        model = raw.get("model")
        if model is not None and not (isinstance(model, str) and model.strip()):
            raise ValueError("model must be a non-empty string or null")
        thinking = raw.get("thinking")
        if thinking is not None and thinking not in THINKING_LEVELS:
            raise ValueError(f"unknown thinking level: {thinking!r}")
        timeout = raw.get("timeout_minutes", 30)
        if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
            raise ValueError("timeout_minutes must be a positive integer")
        max_runs = raw.get("max_runs")
        if max_runs is not None and (
            not isinstance(max_runs, int) or isinstance(max_runs, bool) or max_runs < 1
        ):
            raise ValueError("max_runs must be a positive integer or null")
        keep_runs = raw.get("keep_runs", 20)
        if (
            not isinstance(keep_runs, int)
            or isinstance(keep_runs, bool)
            or keep_runs < 0
        ):
            raise ValueError("keep_runs must be a non-negative integer")
        ints: dict[str, int] = {}
        for field in ("run_count", "anchor_at", "created_at", "updated_at"):
            value = raw.get(field, 0)
            ints[field] = (
                value if isinstance(value, int) and not isinstance(value, bool) else 0
            )
        task_id = str(raw.get("id") or "")
        return cls(
            id=task_id,
            title=title,
            prompt=prompt,
            project=project_dir,
            schedule=Schedule.from_json(raw.get("schedule")),
            status=status,
            permission=permission,
            model=model,
            thinking=thinking,
            timeout_minutes=timeout,
            max_runs=max_runs,
            keep_runs=keep_runs,
            run_count=ints["run_count"],
            anchor_at=ints["anchor_at"],
            created_at=ints["created_at"],
            updated_at=ints["updated_at"],
        )


#: Fields ``TaskStore.update`` will change. Identity (``id``) and the
#: bookkeeping fields are settled elsewhere on purpose.
_UPDATABLE = frozenset(
    {
        "title",
        "prompt",
        "project",
        "schedule",
        "status",
        "permission",
        "model",
        "thinking",
        "timeout_minutes",
        "max_runs",
        "keep_runs",
        "run_count",
        "anchor_at",
    }
)


def find_task(tasks: list[Task], key: str) -> Task | None:
    """The task named by ``key`` (its id first, then a unique title).

    An ambiguous title returns ``None`` — "which one?" beats guessing.
    """
    for task in tasks:
        if task.id == key:
            return task
    by_title = [task for task in tasks if task.title == key]
    return by_title[0] if len(by_title) == 1 else None


def _atomic_write(path: Path, payload: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def _stamp_of(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


class TaskStore:
    """``tasks.json``: read, and write under the cross-process lock."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else tasks_path()
        self.lock_path = self.path.parent / _LOCK
        self.warnings: list[str] = []
        self._tasks: list[Task] | None = None
        self._stamp: int | None = None
        self._lock = threading.RLock()

    # -- reads ---------------------------------------------------------------

    def load(self) -> list[Task]:
        """Parse the file; a bad file keeps the last good snapshot and warns.

        On a store that has never read a good file there is no snapshot to
        keep — serve an empty list rather than raising: a hand-corrupted
        ``tasks.json`` must not take the whole host (or the CLI) down, it
        must only cost the tasks until it is fixed.
        """
        with self._lock:
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                tasks = self._parse(raw)
            except FileNotFoundError:
                self._tasks = []
                self._stamp = None
                return []
            except (OSError, ValueError, TypeError) as exc:
                self.warnings.append(f"{self.path}: {exc}")
                self._stamp = _stamp_of(self.path)
                if self._tasks is None:
                    return []
                return list(self._tasks)
            self._tasks = tasks
            self._stamp = _stamp_of(self.path)
            return list(tasks)

    def _parse(self, raw: object) -> list[Task]:
        if not isinstance(raw, dict) or raw.get("version") != _STORE_VERSION:
            raise TypeError("tasks file must be a version-2 object")
        entries = raw.get("tasks", [])
        if not isinstance(entries, list):
            raise TypeError("'tasks' must be a list")
        tasks: list[Task] = []
        for index, entry in enumerate(entries):
            try:
                tasks.append(Task.from_json(entry))
            except (TypeError, ValueError) as exc:
                name = entry.get("title") if isinstance(entry, dict) else index
                self.warnings.append(f"{self.path}: task {name!r}: {exc}")
        return tasks

    def stamp(self) -> int | None:
        """The file's mtime as of the last ``load``/``mutate`` (``None`` = absent)."""
        with self._lock:
            return self._stamp

    def changed_since(self, stamp: int | None) -> bool:
        """Whether the file changed on disk since ``stamp``."""
        return _stamp_of(self.path) != stamp

    # -- writes --------------------------------------------------------------

    def mutate(self, fn: Callable[[list[Task]], list[Task]]) -> list[Task]:
        """Apply ``fn`` to the newest on-disk list, under the lock, atomically.

        Re-reads from disk inside the lock even when this store holds a
        snapshot: another process (the CLI, the agent tools) may have written
        since. Validates the whole list before replacing the file.
        """
        with self._lock, exclusive_lock(self.lock_path, wait_s=5.0):
            tasks = self._read_strict()
            tasks = self._validate(fn(tasks))
            _atomic_write(
                self.path,
                json.dumps(
                    {"version": _STORE_VERSION, "tasks": [t.to_json() for t in tasks]},
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
            )
            self._tasks = tasks
            self._stamp = _stamp_of(self.path)
            return list(tasks)

    def _read_strict(self) -> list[Task]:
        """Read inside the lock; a corrupt file refuses the write (no silent
        replacement of a file someone hand-broke)."""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return self._parse(raw)
        except FileNotFoundError:
            return []
        except (OSError, ValueError, TypeError) as exc:
            raise ValueError(
                f"refusing to write over a corrupt {self.path.name}: {exc}"
            ) from exc

    @staticmethod
    def _validate(tasks: list[Task]) -> list[Task]:
        ids: set[str] = set()
        titles: dict[str, int] = {}
        for task in tasks:
            if task.id in ids:
                raise ValueError(f"duplicate task id {task.id!r}")
            ids.add(task.id)
            titles[task.title] = titles.get(task.title, 0) + 1
        duplicates = [name for name, count in titles.items() if count > 1]
        if duplicates:
            raise ValueError(f"duplicate task titles: {duplicates!r}")
        return tasks

    # -- convenience writes ---------------------------------------------------

    def add(self, task: Task) -> Task:
        def _add(tasks: list[Task]) -> list[Task]:
            if any(existing.id == task.id for existing in tasks):
                raise ValueError(f"a task with id {task.id!r} already exists")
            if any(existing.title == task.title for existing in tasks):
                raise ValueError(f"a task titled {task.title!r} already exists")
            stamped = replace(
                task,
                created_at=task.created_at or int(time.time()),
                updated_at=task.updated_at or int(time.time()),
            )
            return [*tasks, stamped]

        saved = self.mutate(_add)[-1]
        return saved

    def update(self, key: str, **changes) -> Task:
        unknown = set(changes) - _UPDATABLE
        if unknown:
            raise ValueError(f"cannot change {', '.join(sorted(unknown))}")
        if "status" in changes and changes["status"] not in TASK_STATUSES:
            raise ValueError(f"unknown task status: {changes['status']!r}")
        found = find_task(self.load(), key)
        if found is None:
            raise KeyError(key)
        tasks = self.mutate(
            lambda current: [
                replace(task, updated_at=int(time.time()), **changes)
                if task.id == found.id
                else task
                for task in current
            ]
        )
        return next(task for task in tasks if task.id == found.id)

    def remove(self, key: str) -> bool:
        def _remove(tasks: list[Task]) -> list[Task]:
            found = find_task(tasks, key)
            if found is None:
                return tasks
            return [task for task in tasks if task.id != found.id]

        before = find_task(self.load(), key)
        after = self.mutate(_remove)
        return before is not None and find_task(after, key) is None


# -- the run log -----------------------------------------------------------


@dataclass(frozen=True)
class RunRecord:
    """One run of a task, as stored in ``runs.jsonl`` (spec §7.3).

    ``anchor`` remembers the anchor this round was computed from: a round
    interrupted by the app closing rewinds the task's anchor to this value,
    so the missed slot is caught up instead of lost.
    """

    run_id: str
    task_id: str
    title: str
    project: str
    session: str
    run_number: int
    trigger: str
    missed: int
    anchor: int
    started_at: int
    ended_at: int | None = None
    status: str = "running"
    termination: str | None = None
    error: str | None = None
    summary: str | None = None
    cost: float = 0.0
    duration_ms: int | None = None

    def to_json(self) -> dict:
        """The wire shape: camelCase, like every other record on the wire."""
        return {
            "runId": self.run_id,
            "taskId": self.task_id,
            "title": self.title,
            "project": self.project,
            "session": self.session,
            "runNumber": self.run_number,
            "trigger": self.trigger,
            "missed": self.missed,
            "anchor": self.anchor,
            "startedAt": self.started_at,
            "endedAt": self.ended_at,
            "status": self.status,
            "termination": self.termination,
            "error": self.error,
            "summary": self.summary,
            "cost": self.cost,
            "durationMs": self.duration_ms,
        }

    @classmethod
    def from_json(cls, raw: dict) -> RunRecord:
        if not isinstance(raw, dict):
            raise TypeError("run record must be an object")
        run_id = str(raw.get("runId") or "")
        if not run_id:
            raise ValueError("run record needs a runId")
        status = raw.get("status", "running")
        if status not in RUN_STATUSES:
            raise ValueError(f"unknown run status: {status!r}")
        trigger = raw.get("trigger", "schedule")
        if trigger not in TRIGGERS:
            raise ValueError(f"unknown trigger: {trigger!r}")
        started = raw.get("startedAt")
        if not isinstance(started, int) or isinstance(started, bool):
            raise TypeError("run record needs an integer startedAt")

        def _int_or_none(key: str) -> int | None:
            value = raw.get(key)
            return (
                value
                if isinstance(value, int) and not isinstance(value, bool)
                else None
            )

        ended = _int_or_none("endedAt")
        return cls(
            run_id=run_id,
            task_id=str(raw.get("taskId") or ""),
            title=str(raw.get("title") or ""),
            project=str(raw.get("project") or ""),
            session=str(raw.get("session") or ""),
            run_number=_as_int(raw, "runNumber"),
            trigger=trigger,
            missed=_as_int(raw, "missed"),
            anchor=_as_int(raw, "anchor"),
            started_at=started,
            ended_at=ended,
            status=status,
            termination=raw.get("termination")
            if isinstance(raw.get("termination"), str)
            else None,
            error=raw.get("error") if isinstance(raw.get("error"), str) else None,
            summary=raw.get("summary") if isinstance(raw.get("summary"), str) else None,
            cost=_as_float(raw, "cost"),
            duration_ms=_int_or_none("durationMs"),
        )


def _as_int(raw: dict, key: str) -> int:
    value = raw.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _as_float(raw: dict, key: str) -> float:
    value = raw.get(key)
    return (
        float(value)
        if isinstance(value, (int, float)) and not isinstance(value, bool)
        else 0.0
    )


class RunLog:
    """``runs.jsonl``: append-only, last line per ``runId`` wins."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else runs_path()
        self.lock_path = self.path.parent / _RUN_LOCK
        self.warnings: list[str] = []

    def _lines(self) -> list[dict]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except OSError as exc:
            self.warnings.append(f"{self.path}: {exc}")
            return []
        rows: list[dict] = []
        all_lines = text.splitlines()
        for index, line in enumerate(all_lines):
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except ValueError:
                if index == len(all_lines) - 1:
                    # A torn tail means a writer died mid-append; every
                    # earlier line survived and stays authoritative.
                    self.warnings.append(f"{self.path}: torn tail skipped")
                    break
                self.warnings.append(f"{self.path}: line {index + 1} skipped")
                continue
            if isinstance(payload, dict):
                rows.append(payload)
        return rows

    def load(self) -> dict[str, RunRecord]:
        """Every run's latest record, keyed by ``runId``."""
        latest: dict[str, RunRecord] = {}
        for payload in self._lines():
            try:
                record = RunRecord.from_json(payload)
            except (TypeError, ValueError) as exc:
                self.warnings.append(f"{self.path}: {exc}")
                continue
            latest[record.run_id] = record
        return latest

    def append(self, record: RunRecord) -> None:
        """One state transition, appended under the lock."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with (
            exclusive_lock(self.lock_path, wait_s=5.0),
            open(self.path, "a", encoding="utf-8") as handle,
        ):
            handle.write(json.dumps(record.to_json(), ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def history(self, task_id: str) -> list[RunRecord]:
        """This task's runs, newest first (started_at, then insertion)."""
        rows = [row for row in self.load().values() if row.task_id == task_id]
        rows.sort(key=lambda row: row.started_at, reverse=True)
        return rows

    def running(self) -> list[RunRecord]:
        return [row for row in self.load().values() if row.status == "running"]

    def prune(self, task_id: str, keep: int) -> list[RunRecord]:
        """Drop this task's oldest runs beyond ``keep``; returns what was removed.

        An append-only file cannot delete lines, so pruning rewrites the whole
        file atomically — safe because writers hold the same lock and readers
        tolerate a torn tail.
        """
        with exclusive_lock(self.lock_path, wait_s=5.0):
            lines = self._lines()
            records: dict[str, RunRecord] = {}
            order: list[str] = []
            for payload in lines:
                try:
                    record = RunRecord.from_json(payload)
                except (TypeError, ValueError):
                    continue
                if record.run_id not in records:
                    order.append(record.run_id)
                records[record.run_id] = record
            mine = sorted(
                (r for r in records.values() if r.task_id == task_id),
                key=lambda r: r.started_at,
                reverse=True,
            )
            drop = {row.run_id for row in mine[keep:]}
            if not drop:
                return []
            removed = [records[run_id] for run_id in order if run_id in drop]
            kept = [
                p
                for p in lines
                if isinstance(p, dict) and str(p.get("runId") or "") not in drop
            ]
            _atomic_write(
                self.path,
                "".join(json.dumps(p, ensure_ascii=False) + "\n" for p in kept),
            )
            return removed
