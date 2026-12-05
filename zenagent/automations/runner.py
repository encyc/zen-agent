"""Execution and cleanup dispatch hooks for automation tasks.

``zenagent.app.automation_run`` registers the headless runner and session
trash handler here so ``zenagent.tools.automations`` can dispatch runs without
importing the ``app`` layer.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import replace

from zenagent.automations.store import RunRecord, Task

__all__ = [
    "RunSetupError",
    "dispatch_run",
    "live_runner",
    "register_automation_hooks",
    "set_live_runner",
    "trash_run_sessions",
]


class RunSetupError(Exception):
    """The round cannot even start (no project, unwritable directory, bad model)."""

    def __init__(self, error: str) -> None:
        super().__init__(error)
        self.error = error


_live_runner: Callable[[Task], Awaitable[RunRecord | None]] | None = None
_headless_runner: Callable[[Task], Awaitable[RunRecord]] | None = None
_trash_handler: Callable[[str], list[str]] | None = None


def set_live_runner(
    hook: Callable[[Task], Awaitable[RunRecord | None]] | None,
) -> None:
    global _live_runner
    _live_runner = hook


def live_runner() -> Callable[[Task], Awaitable[RunRecord | None]] | None:
    return _live_runner


def register_automation_hooks(
    *,
    headless: Callable[[Task], Awaitable[RunRecord]] | None = None,
    trash: Callable[[str], list[str]] | None = None,
) -> None:
    """Install app-layer implementations for headless execution and cleanup."""
    global _headless_runner, _trash_handler
    if headless is not None:
        _headless_runner = headless
    if trash is not None:
        _trash_handler = trash


def _empty_row(task: Task) -> RunRecord:
    return RunRecord(
        run_id="",
        task_id=task.id,
        title=task.title,
        project=task.project,
        session="",
        run_number=task.run_count + 1,
        trigger="manual",
        missed=0,
        anchor=0,
        started_at=0,
        status="running",
    )


async def dispatch_run(task: Task) -> RunRecord:
    """Run ``task`` now: live runner when attached, else the registered headless runner."""
    hook = _live_runner
    if hook is not None:
        row = await hook(task)
        if row is None:
            return replace(
                _empty_row(task),
                status="running",
                started_at=int(time.time()),
            )
        return row
    if _headless_runner is None:
        raise RunSetupError("automation runner is not configured")
    return await _headless_runner(task)


def trash_run_sessions(task_id: str) -> list[str]:
    """Move unclaimed run sessions for ``task_id`` to trash via the registered hook."""
    if _trash_handler is None:
        return []
    return _trash_handler(task_id)
