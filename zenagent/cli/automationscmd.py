"""``zen automations``: create, inspect and run tasks over the machine store.

Kept free of heavy imports at module level, like ``zen sessions``: adding an
automation must work without an API key and without opening a session,
because the point of an automation is to run later, not now.

The tasks are machine-level (``~/.zenagent/automations/tasks.json``), so the
desktop app and this CLI edit the same definitions under the same locks. What
the CLI cannot do is schedule: tasks fire only while the Zen desktop app is
open (spec §7.11). ``run`` executes one round here and now — headless, in a
fresh session — unless this process IS the desktop backend (then the ask goes
to its scheduler and shows up live in the UI).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import time
from pathlib import Path

from zenagent import project
from zenagent.app.automation_schedule import Schedule
from zenagent.app.automation_store import (
    RunLog,
    Task,
    TaskStore,
    find_task,
    new_task_id,
)

__all__ = ["build_parser", "main"]

#: The boundary `add` prints, so nobody thinks "unattended" means "unbounded".
PERMISSION_NOTICE = (
    "this automation runs unattended in auto mode (no approval prompts):\n"
    "  · writes anywhere on this machine, including credential paths\n"
    "  · destructive shell commands run as-is\n"
    "  · still refused: catastrophic commands that need --allow-dangerous,\n"
    "    anything matched by [tools] deny in your global config, and reads of\n"
    "    protected credential paths"
)

#: What `list` says about scheduling, verbatim (the desktop plan greps it).
DESKTOP_APP_NOTE = "tasks run on schedule only while the Zen desktop app is open"

_WHEN_FLAGS = ("every", "daily", "weekly", "monthly", "once", "cron")


def _when(value: str) -> str:
    return f"--{value} <schedule>"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zen automations", description="manage scheduled agent tasks"
    )
    subcommands = parser.add_subparsers(dest="action", required=True)

    listing = subcommands.add_parser("list", help="list tasks (this project, or --all)")
    listing.add_argument("--all", action="store_true", help="every project's tasks")
    listing.add_argument("--json", action="store_true", help="emit JSON")

    show = subcommands.add_parser("show", help="show one task")
    show.add_argument("task")
    show.add_argument("--json", action="store_true")

    add = subcommands.add_parser("add", help="create a task")
    add.add_argument("--title", required=True, help="short name, unique")
    add.add_argument("--prompt", required=True, help="what the agent should do")
    add.add_argument(
        "--project", default=None, help="project directory (default: this one)"
    )
    when = add.add_mutually_exclusive_group(required=True)
    when.add_argument("--every", help="run on an interval: 5m, 2h, 2h@30")
    when.add_argument("--daily", help="run once a day at HH:MM")
    when.add_argument("--weekly", help="run on weekdays: mon-fri@09:00")
    when.add_argument("--monthly", help="run on a month day: 1@10:00 or last@10:00")
    when.add_argument("--once", help='run once: "2026-12-01 09:00"')
    when.add_argument("--cron", help='run on a cron expression: "0 9 * * 1-5"')
    add.add_argument("--model", default=None, help="model override (provider/id)")
    add.add_argument("--thinking", default=None, help="thinking level (off..max)")
    add.add_argument(
        "--read-only",
        action="store_true",
        help="the run may read but not write",
    )
    add.add_argument(
        "--timeout",
        default="30m",
        help="wall-clock budget per run: 30m, 2h or plain minutes",
    )
    add.add_argument("--max-runs", type=int, default=None, help="stop after N runs")

    edit = subcommands.add_parser("edit", help="change one task")
    edit.add_argument("task")
    edit.add_argument("--title", default=None)
    edit.add_argument("--prompt", default=None)
    when_edit = edit.add_mutually_exclusive_group()
    for flag in _WHEN_FLAGS:
        when_edit.add_argument(f"--{flag}", default=None, help=argparse.SUPPRESS)
    edit.add_argument("--model", default=None)
    edit.add_argument("--thinking", default=None)
    edit.add_argument(
        "--read-only", dest="read_only", action="store_true", default=None
    )
    edit.add_argument("--timeout", default=None)
    edit.add_argument("--max-runs", type=int, default=None)

    for name, help_text in (
        ("rm", "delete a task (claimed run sessions are kept)"),
        ("enable", "let this task run on schedule again"),
        ("disable", "pause this task"),
        ("history", "this task's runs, newest first"),
        ("run", "run one round now (headless unless a scheduler lives here)"),
    ):
        command = subcommands.add_parser(name, help=help_text)
        command.add_argument("task")
        if name == "history":
            command.add_argument("--json", action="store_true")
    return parser


def _schedule_from_args(args) -> Schedule:
    """The one --when flag the command carries, parsed with honest errors."""
    raw = getattr(args, "every", None)
    if raw is not None:
        return Schedule.parse(f"every {raw}")
    raw = getattr(args, "daily", None)
    if raw is not None:
        return Schedule.parse(f"daily {raw}")
    raw = getattr(args, "weekly", None)
    if raw is not None:
        return Schedule.parse(f"weekly {raw}")
    raw = getattr(args, "monthly", None)
    if raw is not None:
        return Schedule.parse(f"monthly {raw}")
    raw = getattr(args, "once", None)
    if raw is not None:
        return Schedule.parse(f"once {raw}")
    raw = getattr(args, "cron", None)
    if raw is not None:
        return Schedule.parse(f"cron {raw}")
    raise ValueError("pick one schedule flag: " + ", ".join(_WHEN_FLAGS))


def _timeout_minutes(text: str) -> int:
    """``30m`` / ``2h`` / plain minutes → minutes (validated positive)."""
    text = (text or "").strip().lower()
    if text.endswith("h"):
        minutes = float(text[:-1]) * 60
    elif text.endswith("m"):
        minutes = float(text[:-1])
    else:
        minutes = float(text)
    if minutes <= 0 or not math.isfinite(minutes):
        raise ValueError("--timeout must be a positive duration like 30m or 2h")
    return max(1, math.ceil(minutes))


def _scope_root(args) -> Path:
    """The project this command's default view is scoped to."""
    named = getattr(args, "project", None)
    if named:
        return Path(named).expanduser().resolve()
    return project.find_project_root()


def _resolve(store: TaskStore, key: str) -> Task:
    task = find_task(store.load(), key)
    if task is None:
        raise LookupError(f"no automation task {key!r}")
    return task


def _row(task: Task, now: float) -> dict:
    """One task as the CLI's JSON view (the ops layer's shape, minus current)."""
    runs = RunLog()
    history = runs.history(task.id)
    from zenagent.app.automation_due import effective_anchor

    return {
        "id": task.id,
        "title": task.title,
        "project": task.project,
        "schedule": task.schedule.describe(),
        "status": task.status,
        "permission": task.permission,
        "model": task.model,
        "thinking": task.thinking,
        "timeout_minutes": task.timeout_minutes,
        "max_runs": task.max_runs,
        "keep_runs": task.keep_runs,
        "run_count": task.run_count,
        "next_due": (
            task.schedule.next_slot(effective_anchor(task, runs.load()))
            if task.status == "active"
            else None
        ),
        "last_status": history[0].status if history else None,
        "last_error": history[0].error if history else None,
        "last_run_at": history[0].ended_at if history and history[0].ended_at else None,
        "cost": history[0].cost if history else 0.0,
    }


def _print_row(row: dict) -> None:
    due = (
        "—"
        if row["next_due"] is None
        else time.strftime("%m-%d %H:%M", time.localtime(row["next_due"]))
    )
    last = row["last_status"] or "—"
    print(
        f"{row['title'][:20]:20} {row['schedule']:22} {row['status']:10} "
        f"{last:9} {row['cost']:<8.4f} {due}"
    )


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:  # argparse already printed usage
        return int(exc.code or 0)

    store = TaskStore()
    now = time.time()

    # Spec §7.12: any component that finds "no v2 store, v1 file present"
    # migrates once. The CLI is often the first thing an upgrading user runs.
    _migrate_once()

    try:
        if args.action == "list":
            return _list(store, args, now)
        if args.action == "add":
            return _add(store, args, now)
        if args.action == "show":
            task = _resolve(store, args.task)
            payload = {"task": _row(task, now), "runs": _history_rows(task.id, 50)}
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        if args.action == "history":
            task = _resolve(store, args.task)
            rows = _history_rows(task.id, 50)
            if args.json:
                print(json.dumps({"runs": rows}, ensure_ascii=False, indent=2))
            elif not rows:
                print("no runs yet")
            else:
                for row in rows:
                    ended = (
                        time.strftime("%m-%d %H:%M", time.localtime(row["endedAt"]))
                        if row["endedAt"]
                        else "—"
                    )
                    print(
                        f"#{row['runNumber']:<3} {row['status']:9} {ended:12} "
                        f"{row['cost']:<8.4f} {row['trigger']:8} "
                        f"{(row['summary'] or row['error'] or '')[:48]}"
                    )
            return 0
        if args.action == "rm":
            task = _resolve(store, args.task)
            from zenagent.app.automation_run import trash_run_sessions

            trashed = trash_run_sessions(task.id)
            store.remove(task.id)
            note = f", {len(trashed)} unclaimed run log(s) trashed" if trashed else ""
            print(f"removed {task.title} (claimed run sessions are kept{note})")
            return 0
        if args.action in ("enable", "disable"):
            task = _resolve(store, args.task)
            changes: dict = {
                "status": "active" if args.action == "enable" else "paused"
            }
            if args.action == "enable" and task.status == "paused":
                changes["anchor_at"] = int(now)
            store.update(task.id, **changes)
            print(f"{task.title}: {changes['status']}")
            return 0
        if args.action == "edit":
            return _edit(store, args, now)
        if args.action == "run":
            return _run_now(store, args)
        print(f"zen automations: unknown action {args.action!r}", file=sys.stderr)
        return 2
    except LookupError as exc:
        print(f"zen automations: {exc}", file=sys.stderr)
        return 1
    except (ValueError, TypeError) as exc:
        print(f"zen automations: {exc}", file=sys.stderr)
        return 2


def _migrate_once() -> None:
    from zenagent.app.automation_migrate import migrate_v1, needs_migration

    if needs_migration():
        migrate_v1(time.time())


def _history_rows(task_id: str, limit: int) -> list[dict]:
    return [row.to_json() for row in RunLog().history(task_id)[:limit]]


def _list(store: TaskStore, args, now: float) -> int:
    tasks = store.load()
    if not getattr(args, "all", False):
        root = str(_scope_root(args))
        mine = [task for task in tasks if task.project == root]
        tasks = mine
    if args.json:
        print(
            json.dumps(
                {
                    "tasks": [_row(task, now) for task in tasks],
                    "warnings": list(store.warnings),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if not tasks:
        print("no automations yet — add one with `zen automations add`")
    else:
        print(
            f"{'title':20} {'schedule':22} {'status':10} {'last':9} {'cost':8} next due"
        )
        for task in tasks:
            _print_row(_row(task, now))
    print(DESKTOP_APP_NOTE)
    for warning in store.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    return 0


def _add(store: TaskStore, args, now: float) -> int:
    try:
        schedule = _schedule_from_args(args)
    except (ValueError, TypeError) as exc:
        print(
            f"zen automations: {exc}\n"
            "  accepted: --every 5m | --daily 09:00 | --weekly mon-fri@09:00 | "
            '--monthly 1@10:00 | --once "2026-12-01 09:00" | --cron "0 9 * * 1-5"',
            file=sys.stderr,
        )
        return 2
    root = _scope_root(args)
    if not root.is_dir():
        print(
            f"zen automations: --project must be an existing directory: {root}",
            file=sys.stderr,
        )
        return 1
    timeout_minutes = _timeout_minutes(args.timeout)
    stamp = int(now)
    task = store.add(
        Task(
            id=new_task_id(),
            title=args.title,
            prompt=args.prompt,
            project=str(root),
            schedule=schedule,
            permission="read-only" if args.read_only else "auto",
            model=args.model,
            thinking=args.thinking,
            timeout_minutes=timeout_minutes,
            max_runs=args.max_runs,
            anchor_at=stamp,
            created_at=stamp,
            updated_at=stamp,
        )
    )
    print(f"added {task.title} ({task.schedule.describe()})")
    print(f"next due: {_due_text(task, now)}")
    if task.permission == "auto":
        print(PERMISSION_NOTICE)
    print(DESKTOP_APP_NOTE)
    return 0


def _edit(store: TaskStore, args, now: float) -> int:
    task = _resolve(store, args.task)
    changes: dict = {}
    if args.title is not None:
        changes["title"] = args.title
    if args.prompt is not None:
        changes["prompt"] = args.prompt
    if args.model is not None:
        changes["model"] = args.model
    if args.thinking is not None:
        changes["thinking"] = args.thinking
    if args.read_only:
        changes["permission"] = "read-only"
    if args.timeout is not None:
        changes["timeout_minutes"] = _timeout_minutes(args.timeout)
    if args.max_runs is not None:
        changes["max_runs"] = args.max_runs
    raw_when = next(
        (getattr(args, flag) for flag in _WHEN_FLAGS if getattr(args, flag, None)),
        None,
    )
    if raw_when is not None:
        changes["schedule"] = _schedule_from_args(args)
        changes["anchor_at"] = int(now)
    if task.schedule.kind in ("once",) and task.status in ("completed", "expired"):
        changes["status"] = "active"
    if not changes:
        print("zen automations: nothing to edit", file=sys.stderr)
        return 2
    store.update(task.id, **changes)
    updated = _resolve(store, task.id)
    print(f"edited {updated.title} ({Schedule.describe(updated.schedule)})")
    return 0


def _due_text(task: Task, now: float) -> str:
    from zenagent.app.automation_due import effective_anchor

    slot = task.schedule.next_slot(effective_anchor(task, RunLog().load()))
    return (
        "—" if slot is None else time.strftime("%Y-%m-%d %H:%M", time.localtime(slot))
    )


def _run_now(store: TaskStore, args) -> int:
    """One round now: the in-process scheduler when there is one, else here."""
    task = _resolve(store, args.task)
    if task.status != "active":
        print(
            f"zen automations: {task.title} is {task.status}; enable it first",
            file=sys.stderr,
        )
        return 1

    async def _go():
        from zenagent.app import bootstrap as _bootstrap  # noqa: F401
        from zenagent.app.automation_run import dispatch_run

        return await dispatch_run(task)

    from zenagent.app.automation_run import RunSetupError

    try:
        row = asyncio.run(_go())
    except (RunSetupError, RuntimeError, KeyError, ValueError, LookupError) as exc:
        print(f"zen automations: {exc}", file=sys.stderr)
        return 1
    if row.status == "running" and not row.session:
        print(f"{task.title}: the desktop app's scheduler took the ask (queued)")
        return 0
    print(
        f"{task.title} · #{row.run_number}: {row.status}"
        + (f" — {row.error}" if row.error else "")
    )
    if row.summary:
        print(row.summary)
    print(f"session: {row.session}")
    return 0 if row.status in ("done", "running") else 1
