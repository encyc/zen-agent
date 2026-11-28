"""The one-shot v1 → v2 automations migration and legacy unit cleanup.

v1 kept each project's automations in ``<projects_root>/<key>/automations.json``
(version 1) and ran them from per-project launchd/systemd daemons. v2 keeps
one machine-level ``~/.zenagent/automations/tasks.json`` and schedules inside
the desktop app's backend. The first component that finds "no v2 file but a
v1 file" migrates once; the v1 files stay where they are, unread from then
on, so a downgrade branch still works.

The leftover daemons must not survive the migration: their ``KeepAlive``
would re-launch a scheduler-less process every few seconds forever.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from pathlib import Path

from zenagent import project
from zenagent.app.automation_schedule import Schedule
from zenagent.app.automation_store import Task, TaskStore, new_task_id

__all__ = [
    "legacy_units",
    "migrate_v1",
    "needs_migration",
    "remove_legacy_units",
]

_V1_VERSION = 1

#: Platform selector seam (tests pin it to exercise either unit dialect).
_PLATFORM = lambda: sys.platform

#: Home override for tests; ``None`` means the real home directory.
_home_override: Path | None = None


def _home() -> Path:
    return _home_override if _home_override is not None else Path.home()


def needs_migration() -> bool:
    """v2 store absent and at least one v1 definition file present."""
    if TaskStore().path.exists():
        return False
    projects = project.projects_root()
    if not projects.is_dir():
        return False
    return any(projects.glob("*/automations.json"))


def migrate_v1(now: float) -> list[Task]:
    """Turn every v1 job into a v2 task; returns what was created.

    An entry whose ``meta.json`` cannot be read (the project root lives
    there) is skipped: a task without a project cannot run, and inventing
    one would be worse than leaving the definition behind.
    """
    store = TaskStore()
    created: list[Task] = []
    stamp = int(now)
    for path in sorted(project.projects_root().glob("*/automations.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue  # unreadable v1 file: leave it, migrate the others
        if not isinstance(payload, dict) or payload.get("version") != _V1_VERSION:
            continue
        meta = _meta_root(path.parent)
        if meta is None:
            continue
        jobs = payload.get("jobs", [])
        if not isinstance(jobs, list):
            continue
        for job in jobs:
            task = _task_from_v1(job, root=meta, stamp=stamp)
            if task is None:
                continue
            try:
                created.append(store.add(task))
            except (ValueError, TypeError):
                continue  # a duplicate title from two v1 files: keep the first
    return created


def _meta_root(state_dir: Path) -> str | None:
    try:
        payload = json.loads((state_dir / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    root = payload.get("root") if isinstance(payload, dict) else None
    return root if isinstance(root, str) and root.strip() else None


def _task_from_v1(job: object, *, root: str, stamp: int) -> Task | None:
    if not isinstance(job, dict):
        return None
    name = job.get("name")
    prompt = job.get("prompt")
    if not (isinstance(name, str) and name.strip()):
        return None
    if not (isinstance(prompt, str) and prompt.strip()):
        return None
    schedule = _schedule_from_v1(job.get("schedule"))
    if schedule is None:
        return None
    timeout = job.get("timeout_s", 1800)
    timeout = timeout if isinstance(timeout, int) and timeout > 0 else 1800
    enabled = job.get("enabled", True)
    return Task(
        id=new_task_id(),
        title=name,
        prompt=prompt,
        project=root,
        schedule=schedule,
        status="active" if enabled else "paused",
        timeout_minutes=max(1, math.ceil(timeout / 60)),
        # The v1 history does not travel (per-round fixed sessions, a
        # different vocabulary): the first run is the next slot from now,
        # so an upgrade never spends money the moment it lands.
        anchor_at=stamp,
        created_at=stamp,
        updated_at=stamp,
    )


def _schedule_from_v1(raw: object) -> Schedule | None:
    """v1's two kinds → the v2 text forms, parsed by the new Schedule."""
    if not isinstance(raw, dict):
        return None
    kind = raw.get("kind")
    if kind == "every":
        seconds = raw.get("seconds")
        if not isinstance(seconds, int) or seconds <= 0:
            return None
        if seconds % 3600 == 0:
            return Schedule.parse(f"every {seconds // 3600}h@00")
        return Schedule.parse(f"every {seconds // 60}m")
    if kind == "daily":
        at = raw.get("at")
        if isinstance(at, str) and ":" in at:
            return Schedule.parse(f"daily {at}")
    return None


# -- the leftover daemons -----------------------------------------------------

_LAUNCHD_GLOB = "com.zenagent.daemon*.plist"
_SYSTEMD_GLOB = "zenagent-daemon-*.service"


def legacy_units(
    *, platform: str | None = None, home: Path | None = None
) -> list[Path]:
    """The installed v1 scheduler units on this machine, sorted."""
    platform = platform or _PLATFORM()
    home = home if home is not None else _home()
    if platform == "darwin":
        return sorted((home / "Library" / "LaunchAgents").glob(_LAUNCHD_GLOB))
    if platform.startswith("linux"):
        return sorted((home / ".config" / "systemd" / "user").glob(_SYSTEMD_GLOB))
    return []


def remove_legacy_units(units: list[Path], *, platform: str | None = None) -> list[str]:
    """Unload each unit from its supervisor, delete it; returns what went."""
    platform = platform or _PLATFORM()
    cleaned: list[str] = []
    for path in units:
        try:
            _unload_unit(_unload_command(path, platform))
            path.unlink(missing_ok=True)
        except OSError:
            continue  # a unit we cannot remove is reported by its survival
        cleaned.append(path.name)
    return cleaned


def _unload_command(path: Path, platform: str) -> list[str]:
    if platform == "darwin":
        return ["launchctl", "bootout", f"gui/{os.getuid()}", str(path)]
    return ["systemctl", "--user", "disable", "--now", path.stem]


def _unload_unit(argv: list[str]) -> None:
    """One supervisor call; failures are ignored (a stale unit id is fine)."""
    subprocess.run(argv, check=False, capture_output=True)
