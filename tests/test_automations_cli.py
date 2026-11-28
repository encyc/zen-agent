"""``zen automations`` over the machine-level store, and ``zen daemon``'s goodbye."""

import json
from pathlib import Path

from zenagent.app.automation_store import TaskStore
from zenagent.cli import automationscmd


def _project(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "proj"
    (root / ".git").mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(root)
    return root


def _run_out(argv, capsys) -> str:
    """Run one command and return its stdout (consuming the capture — every
    call must, or the next one inherits this command's output)."""
    code = automationscmd.main(argv)
    assert code == 0, f"automations {argv} exited {code}"
    return capsys.readouterr().out


def test_add_list_show_history(tmp_path, monkeypatch, capsys):
    root = _project(tmp_path, monkeypatch)
    _run_out(
        [
            "add",
            "--title",
            "日报",
            "--prompt",
            "跑脚本",
            "--daily",
            "08:30",
            "--timeout",
            "30m",
        ],
        capsys,
    )
    task = TaskStore().load()[0]
    assert task.title == "日报"
    assert task.project == str(root)
    assert task.schedule.at == "08:30"
    assert task.timeout_minutes == 30

    listing = json.loads(_run_out(["list", "--json"], capsys))
    assert listing["tasks"][0]["id"] == task.id

    text = _run_out(["list"], capsys)
    assert "desktop app" in text  # schedules need the desktop app (spec §7.11)

    detail = json.loads(_run_out(["show", "日报", "--json"], capsys))
    assert detail["task"]["id"] == task.id

    history = json.loads(_run_out(["history", "日报", "--json"], capsys))
    assert history["runs"] == []


def test_enable_disable_rm_edit(tmp_path, monkeypatch, capsys):
    _project(tmp_path, monkeypatch)
    _run_out(
        ["add", "--title", "周报", "--prompt", "整理", "--weekly", "mon@09:00"], capsys
    )
    key = "周报"
    _run_out(["disable", key], capsys)
    assert TaskStore().load()[0].status == "paused"
    _run_out(["enable", key], capsys)
    assert TaskStore().load()[0].status == "active"
    _run_out(["edit", key, "--prompt", "整理并汇报", "--daily", "07:00"], capsys)
    task = TaskStore().load()[0]
    assert task.prompt == "整理并汇报"
    assert task.schedule.kind == "daily"
    assert task.schedule.at == "07:00"
    _run_out(["rm", key], capsys)
    assert TaskStore().load() == []


def test_zen_daemon_says_goodbye_and_cleans_up(tmp_path, monkeypatch, capsys):
    _project(tmp_path, monkeypatch)
    unit_dir = tmp_path / "Library" / "LaunchAgents"
    unit_dir.mkdir(parents=True)
    unit = unit_dir / "com.zenagent.daemon.old.plist"
    unit.write_text("stub", encoding="utf-8")

    import zenagent.app.automation_migrate as migrate

    monkeypatch.setattr(migrate, "_home_override", tmp_path)
    monkeypatch.setattr(migrate, "_PLATFORM", lambda: "darwin")
    monkeypatch.setattr(migrate, "_unload_unit", lambda argv: None)

    from zenagent.cli.main import main

    assert main(["daemon"]) == 0
    out = capsys.readouterr().out
    assert "desktop app" in out
    assert not unit.exists()
