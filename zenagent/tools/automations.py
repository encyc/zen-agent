"""The two automations tools: let the agent manage scheduled tasks.

The common shape of the request is a conversation — "watch the daily report,
tell me when approval drops" — and then "do that every morning at nine". Making
the user leave that conversation to retype it as CLI arguments loses the context
the conversation just built, so the agent creates the automation instead.

Two tools, not one, because the approval tier is declared per tool:
:func:`build_automation_tools` returns ``automations`` (``read``: list/show)
and ``automation_edit`` (``write``: create/update/delete/run). A single tool
would either make ``list`` need a confirmation or let a write skip one. Both
are pinned to the conversation's project — the store is machine-level, but a
schedule is someone's working directory and the tool must never see (or
target) another project's tasks.

Tasks fire only while the Zen desktop app is open (spec §7.11). ``run``
reflects that honestly: with the desktop backend in this process the ask goes
to its scheduler (visible live in the UI); from a terminal it runs one
headless round here and now.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from zenagent.agent.protocol import AgentTool
from zenagent.automations.due import effective_anchor
from zenagent.automations.runner import (
    RunSetupError,
    dispatch_run,
    trash_run_sessions,
)
from zenagent.automations.schedule import Schedule
from zenagent.automations.store import (
    RunLog,
    RunRecord,
    Task,
    TaskStore,
    find_task,
    new_task_id,
)
from zenagent.prompts import tool_description
from zenagent.tools._result import text_result

__all__ = ["PERMISSION_NOTICE", "build_automation_tools"]

_EDIT_ACTIONS = frozenset({"create", "update", "delete", "run"})
_READ_ACTIONS = frozenset({"list", "show"})

#: The two unattended tiers, in spec §7.10's own words. A model that
#: paraphrases this as "you have full permission" would be lying to the user.
PERMISSION_NOTICE = (
    "permission auto (full access): writes inside and outside the working "
    "directory, destructive shell commands as-is, writes to credential paths; "
    "still refused: catastrophic deletions targeting / or ~ or *, tools "
    "matched by [tools] deny, and reads of protected credential files. "
    "permission read-only: read and analyse only — no file changes, no "
    "side-effecting commands."
)


def _parameters() -> tuple[dict[str, Any], dict[str, Any]]:
    read: dict[str, Any] = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["list", "show"]},
            "id": {"type": "string", "description": "task id or title"},
        },
        "required": ["action"],
        "additionalProperties": False,
    }
    edit: dict[str, Any] = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["create", "update", "delete", "run"]},
            "id": {"type": "string", "description": "task id or title (not create)"},
            "title": {"type": "string"},
            "prompt": {"type": "string"},
            "schedule": {
                "type": "string",
                "description": (
                    "every 5m | daily 09:00 | weekly mon@09:00 | "
                    'monthly 1@10:00 | once "YYYY-MM-DD HH:MM" | cron'
                ),
            },
            "permission": {"type": "string", "enum": ["auto", "read-only"]},
            "model": {"type": "string"},
            "thinking": {"type": "string"},
            "timeout_minutes": {"type": "integer", "description": "default 30"},
            "max_runs": {"type": "integer"},
            "enabled": {"type": "boolean"},
        },
        "required": ["action"],
        "additionalProperties": False,
    }
    return read, edit


_LIST_PARAMETERS, _EDIT_PARAMETERS = _parameters()


def _row(task: Task, now: float) -> dict:
    """One task as the model and the reader both need it."""
    runs = RunLog()
    history = runs.history(task.id)
    slot = (
        task.schedule.next_slot(effective_anchor(task, runs.load()))
        if task.status == "active"
        else None
    )
    return {
        "id": task.id,
        "title": task.title,
        "schedule": task.schedule.describe(),
        "status": task.status,
        "prompt": task.prompt,
        "permission": task.permission,
        "run_count": task.run_count,
        "next_due": slot,
        "last_status": history[0].status if history else None,
        "last_error": history[0].error if history else None,
        "last_summary": history[0].summary if history else None,
        "cost": history[0].cost if history else 0.0,
        "created_at": task.created_at,
    }


def _format_row(row: dict) -> str:
    slot = row["next_due"]
    when = (
        "—" if slot is None else time.strftime("%Y-%m-%d %H:%M", time.localtime(slot))
    )
    last = row["last_status"] or "never run"
    return (
        f"- {row['title']} ({row['id']}) · {row['schedule']} · {row['status']} · "
        f"{row['permission']} · last {last} · next {when} · ${row['cost']:.4f}"
    )


def _scoped(store: TaskStore, root: Path) -> list[Task]:
    """This project's tasks (the machine store holds every project's)."""
    return [task for task in store.load() if task.project == str(root)]


def _list(root: Path, now: float) -> str:
    store = TaskStore()
    tasks = _scoped(store, root)
    if not tasks:
        return (
            f"No automations in {root} yet. Use action=create with a prompt "
            "and a schedule to add one. Remember: tasks run on schedule only "
            "while the Zen desktop app is open."
        )
    lines = [f"{len(tasks)} automation(s) in {root}:"]
    lines.extend(_format_row(_row(task, now)) for task in tasks)
    lines.append("Tasks run on schedule only while the Zen desktop app is open.")
    return "\n".join(lines)


def _show(root: Path, key: str, now: float) -> str:
    store = TaskStore()
    task = find_task(_scoped(store, root), key)
    if task is None:
        return (
            f"No automation {key!r} in this project (list shows what is visible here)."
        )
    row = _row(task, now)
    lines = [
        _format_row(row),
        f"  prompt: {row['prompt']}",
        f"  runs so far: {task.run_count}",
    ]
    if row["last_error"]:
        lines.append(f"  last error: {row['last_error']}")
    if row["last_summary"]:
        lines.append(f"  last summary: {row['last_summary']}")
    return "\n".join(lines)


def _create(root: Path, args: dict, now: float) -> tuple[str, bool]:
    prompt = str(args.get("prompt") or "").strip()
    raw_schedule = str(args.get("schedule") or "").strip()
    title = str(args.get("title") or "").strip()
    if not prompt or not raw_schedule:
        return "create needs both prompt and schedule.", True
    if not title:
        title = time.strftime("automation-%H%M%S")
    try:
        schedule = Schedule.parse(raw_schedule)
    except (TypeError, ValueError) as exc:
        message = (
            f'{exc}; use "every 5m", "daily 09:00", "weekly mon-fri@09:00", '
            '"monthly 1@10:00", \'once "2026-12-01 09:00"\' or a cron expression.'
        )
        return message, True
    permission = str(args.get("permission") or "auto")
    if permission not in ("auto", "read-only"):
        return "permission must be auto or read-only.", True
    thinking = args.get("thinking")
    if thinking is not None:
        thinking = str(thinking)
    model = args.get("model")
    if model is not None:
        model = str(model)
    timeout = args.get("timeout_minutes", 30)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
        return "timeout_minutes must be a positive integer.", True
    max_runs = args.get("max_runs")
    if max_runs is not None and (
        not isinstance(max_runs, int) or isinstance(max_runs, bool) or max_runs < 1
    ):
        return "max_runs must be a positive integer.", True
    stamp = int(now)
    store = TaskStore()
    try:
        saved = store.add(
            Task(
                id=new_task_id(),
                title=title,
                prompt=prompt,
                project=str(root),
                schedule=schedule,
                permission=permission,
                model=model,
                thinking=thinking,
                timeout_minutes=timeout,
                max_runs=max_runs,
                anchor_at=stamp,
                created_at=stamp,
                updated_at=stamp,
            )
        )
    except ValueError as exc:
        return str(exc), True
    slot = saved.schedule.next_slot(effective_anchor(saved, {}))
    next_due = (
        "—" if slot is None else time.strftime("%Y-%m-%d %H:%M", time.localtime(slot))
    )
    return "\n".join(
        [
            f"Created {saved.title} ({saved.schedule.describe()}), next due {next_due}.",
            f"Permission boundary: {PERMISSION_NOTICE}",
            "It runs on schedule only while the Zen desktop app is open.",
        ]
    ), False


def _update(root: Path, args: dict, now: float) -> tuple[str, bool]:
    store = TaskStore()
    key = str(args.get("id") or "").strip()
    if not key:
        return "update needs the task id.", True
    task = find_task(_scoped(store, root), key)
    if task is None:
        return f"No automation {key!r} in this project.", True
    changes: dict[str, Any] = {}
    if "title" in args:
        changes["title"] = str(args["title"])
    if "prompt" in args:
        changes["prompt"] = str(args["prompt"])
    if "schedule" in args:
        try:
            changes["schedule"] = Schedule.parse(str(args["schedule"]))
            # A new timetable counts from now, like the rpc ops and the CLI.
            changes["anchor_at"] = int(now)
        except (TypeError, ValueError) as exc:
            return f'{exc}; use "every 5m", "daily 09:00" or a cron expression.', True
    if "permission" in args:
        permission = str(args["permission"])
        if permission not in ("auto", "read-only"):
            return "permission must be auto or read-only.", True
        changes["permission"] = permission
    if "model" in args:
        changes["model"] = str(args["model"]) if args["model"] is not None else None
    if "thinking" in args:
        changes["thinking"] = (
            str(args["thinking"]) if args["thinking"] is not None else None
        )
    if "timeout_minutes" in args:
        timeout = args["timeout_minutes"]
        if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
            return "timeout_minutes must be a positive integer.", True
        changes["timeout_minutes"] = timeout
    if "max_runs" in args:
        max_runs = args["max_runs"]
        if max_runs is not None and (
            not isinstance(max_runs, int) or isinstance(max_runs, bool) or max_runs < 1
        ):
            return "max_runs must be a positive integer.", True
        changes["max_runs"] = max_runs
    if "enabled" in args:
        enabled = bool(args["enabled"])
        changes["status"] = "active" if enabled else "paused"
        if enabled and task.status == "paused":
            changes["anchor_at"] = int(now)  # resume waits for a fresh slot
    if task.schedule.kind in ("once",) and task.status in ("completed", "expired"):
        # An edited finished reminder is a task the user wants again.
        changes["status"] = "active"
    if not changes:
        return "update needs at least one field to change.", True
    try:
        updated = store.update(task.id, **changes)
    except ValueError as exc:
        return str(exc), True
    return (
        f"Updated {updated.title} ({updated.schedule.describe()}, "
        f"{updated.status}, {updated.permission})."
    ), False


def _delete(
    root: Path,
    args: dict,
    *,
    trash_runs: Callable[[str], list[str]] = trash_run_sessions,
) -> tuple[str, bool]:
    key = str(args.get("id") or "").strip()
    if not key:
        return "delete needs the task id.", True
    store = TaskStore()
    task = find_task(_scoped(store, root), key)
    if task is None:
        return f"No automation {key!r} in this project.", True
    trashed = trash_runs(task.id)
    store.remove(task.id)
    detail = f" {len(trashed)} unclaimed run log(s) went to trash." if trashed else ""
    return (
        f"Deleted {task.title}. Sessions the user spoke in are kept as normal "
        f"conversations.{detail}"
    ), False


async def _run(
    root: Path,
    args: dict,
    *,
    run_task: Callable[[Task], Awaitable[RunRecord]] = dispatch_run,
) -> tuple[str, bool]:
    key = str(args.get("id") or "").strip()
    if not key:
        return "run needs the task id.", True
    store = TaskStore()
    task = find_task(_scoped(store, root), key)
    if task is None:
        return f"No automation {key!r} in this project.", True
    if task.status != "active":
        message = (
            f"{task.title} is {task.status}; update it with enabled=true before "
            "running it."
        )
        return message, True
    try:
        row = await run_task(task)
    except RunSetupError as exc:
        return f"Nothing was run: {exc.error}", True
    if row.status == "running" and not row.session:
        return (
            f"{task.title}: the desktop app's scheduler took the ask (it is "
            "queued or already running; watch it in the app)."
        ), False
    detail = row.summary or row.error or ""
    lines = [f"{task.title} · #{row.run_number}: {row.status}"]
    if detail:
        lines.append(f"  {detail[:300]}")
    if row.session:
        lines.append(f"  session: {row.session}")
    return "\n".join(lines), row.status not in ("done", "running")


def build_automation_tools(
    root: Path,
    *,
    dispatch_run: Callable[[Task], Awaitable[RunRecord]] | None = None,
    trash_runs: Callable[[str], list[str]] | None = None,
) -> list[AgentTool]:
    """The read and write automation tools, pinned to ``root``'s project."""
    pinned = Path(root)
    run_hook = dispatch_run or globals()["dispatch_run"]
    trash_hook = trash_runs or trash_run_sessions

    async def automations(
        tool_call_id: str, args: dict, abort: Any = None, on_update: Any = None
    ):
        action = str(args.get("action") or "")
        if action not in _READ_ACTIONS:
            return text_result(
                f"unknown action {action!r}; use list or show",
                is_error=True,
            )
        now = time.time()
        if action == "list":
            return text_result(_list(pinned, now))
        key = str(args.get("id") or "").strip()
        if not key:
            return text_result("show needs the task id.", is_error=True)
        text = _show(pinned, key, now)
        return text_result(text, is_error=text.startswith("No automation"))

    async def automation_edit(
        tool_call_id: str, args: dict, abort: Any = None, on_update: Any = None
    ):
        action = str(args.get("action") or "")
        if action not in _EDIT_ACTIONS:
            return text_result(
                f"unknown action {action!r}; use create, update, delete or run",
                is_error=True,
            )
        now = time.time()
        if action == "create":
            text, is_error = _create(pinned, args, now)
        elif action == "update":
            text, is_error = _update(pinned, args, now)
        elif action == "delete":
            text, is_error = _delete(pinned, args, trash_runs=trash_hook)
        else:
            text, is_error = await _run(pinned, args, run_task=run_hook)
        return text_result(text, is_error=is_error)

    return [
        AgentTool(
            name="automations",
            description=tool_description("automations"),
            parameters=_LIST_PARAMETERS,
            execute=automations,
            approval="read",
            timeout_s=30.0,
        ),
        AgentTool(
            name="automation_edit",
            description=tool_description("automation_edit"),
            parameters=_EDIT_PARAMETERS,
            execute=automation_edit,
            approval="write",
            timeout_s=120.0,  # a headless round can outlive a quick call
        ),
    ]
