"""The one-shot v1 → v2 migration and the legacy scheduler-unit cleanup."""

import json
import sys
from pathlib import Path

import pytest

from zenagent import project
from zenagent.app.automation_migrate import (
    legacy_units,
    migrate_v1,
    needs_migration,
    remove_legacy_units,
)
from zenagent.app.automation_store import TaskStore


def _v1_home(tmp_path: Path, *, jobs: list[dict], root: str) -> Path:
    """A projects_root entry the way v1 left it: meta + automations.json.

    The autouse ``isolated_project_home`` fixture points ``zenagent_home``
    at ``tmp_path/zenagent-home``, so v1's files land exactly where the
    migration looks for them.
    """
    key = project.project_key(Path(root))
    state = project.projects_root() / key
    state.mkdir(parents=True, exist_ok=True)
    (state / "meta.json").write_text(
        json.dumps({"root": root, "name": "proj"}), encoding="utf-8"
    )
    (state / "automations.json").write_text(
        json.dumps({"version": 1, "jobs": jobs}, ensure_ascii=False),
        encoding="utf-8",
    )
    return state


def monkey_home(home: Path) -> None:
    import zenagent.app.automation_migrate as module

    module._home_override = home


def _job(name: str, schedule: dict, *, timeout_s: int = 1800, enabled: bool = True):
    return {
        "id": f"j_{name}",
        "name": name,
        "prompt": f"跑 {name}",
        "schedule": schedule,
        "session": "s.jsonl",
        "timeout_s": timeout_s,
        "enabled": enabled,
        "created_at": 1700000000,
    }


def test_v1_jobs_become_tasks_and_old_files_stay(tmp_path):
    root = str(tmp_path / "proj")
    Path(root).mkdir()
    _v1_home(
        tmp_path,
        jobs=[
            _job("日报", {"kind": "daily", "at": "08:30"}),
            _job("五分钟", {"kind": "every", "seconds": 300}),
            _job("每小时", {"kind": "every", "seconds": 3600}),
            _job(
                "关着的",
                {"kind": "daily", "at": "23:00"},
                enabled=False,
                timeout_s=729,
            ),
        ],
        root=root,
    )
    assert needs_migration() is True
    tasks = migrate_v1(now=1_700_000_100)
    assert [t.title for t in tasks] == ["日报", "五分钟", "每小时", "关着的"]
    store = TaskStore()
    by_title = {t.title: t for t in store.load()}
    assert by_title["日报"].schedule.kind == "daily"
    assert by_title["日报"].schedule.at == "08:30"
    assert by_title["日报"].project == root
    # every 300s → every 5m; every 3600s → every 1h@00
    assert by_title["五分钟"].schedule.kind == "interval"
    assert by_title["五分钟"].schedule.unit == "minute"
    assert by_title["五分钟"].schedule.every == 5
    assert by_title["每小时"].schedule.unit == "hour"
    assert by_title["每小时"].schedule.every == 1
    assert by_title["每小时"].schedule.at_minute == 0
    # enabled=False → paused; timeout rounds up to minutes
    assert by_title["关着的"].status == "paused"
    assert by_title["关着的"].timeout_minutes == 13  # ceil(729 / 60)
    assert all(t.permission == "auto" for t in store.load())
    assert all(t.anchor_at == 1_700_000_100 for t in store.load())
    # The v1 file stays where it was, unread afterwards.
    v1 = json.loads(
        (project.zenagent_home() / "projects")
        .glob("*/automations.json")
        .__next__()
        .read_text(encoding="utf-8")
    )
    assert v1["version"] == 1


def test_migration_runs_once(tmp_path):
    root = str(tmp_path / "proj")
    Path(root).mkdir()
    _v1_home(tmp_path, jobs=[_job("日报", {"kind": "daily", "at": "08:30"})], root=root)
    migrate_v1(now=1)
    # tasks.json now exists: no second migration, and the v1 job is not
    # duplicated under a second id.
    assert needs_migration() is False
    assert len(TaskStore().load()) == 1


def test_legacy_units_are_unloaded_and_removed(tmp_path, monkeypatch):
    if sys.platform == "darwin":
        unit_dir = tmp_path / "Library" / "LaunchAgents"
        first = unit_dir / "com.zenagent.daemon.abc123.plist"
        second = unit_dir / "com.zenagent.daemon.def456.plist"
    else:
        unit_dir = tmp_path / ".config" / "systemd" / "user"
        first = unit_dir / "zenagent-daemon-abc123.service"
        second = unit_dir / "zenagent-daemon-def456.service"
    unit_dir.mkdir(parents=True)
    for unit in (first, second):
        unit.write_text("stub", encoding="utf-8")
    monkey_home(tmp_path)
    monkeypatch.setattr(
        "zenagent.app.automation_migrate._PLATFORM", lambda: sys.platform
    )

    calls: list[list[str]] = []
    monkeypatch.setattr("zenagent.app.automation_migrate._unload_unit", calls.append)
    cleaned = remove_legacy_units(legacy_units())
    assert sorted(cleaned) == sorted([first.name, second.name])
    assert not first.exists() and not second.exists()
    # One unload call per unit. The platform command decides what identifies a
    # unit: launchd takes the plist path, systemd takes the unit NAME
    # (``systemctl --user disable --now zenagent-daemon-abc123``), so asserting
    # the path on linux compares against something the real command never sends.
    expected = (
        [str(first), str(second)]
        if sys.platform == "darwin"
        else [first.stem, second.stem]
    )
    assert sorted(c[-1] for c in calls if c) == sorted(expected)
    assert legacy_units() == []  # nothing left to find


@pytest.mark.parametrize(
    "platform, filename, tail",
    [
        ("darwin", "com.zenagent.daemon.abc123.plist", "/tmp/x/com.zenagent.daemon.abc123.plist"),
        ("linux", "zenagent-daemon-abc123.service", "zenagent-daemon-abc123"),
    ],
)
def test_unload_identifies_a_unit_the_way_its_supervisor_does(
    platform: str, filename: str, tail: str
) -> None:
    """Pinned per platform, so the non-host branch is covered on every host.

    launchd addresses a plist by path; systemd addresses a unit by name (a path
    there is rejected), which is why the two branches end differently. Asserting
    this by running only on the host's platform is what let the linux branch
    ship broken.
    """
    from zenagent.app.automation_migrate import _unload_command

    path = Path("/tmp/x") / filename
    assert _unload_command(path, platform)[-1] == tail
