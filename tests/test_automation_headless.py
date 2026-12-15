"""A headless automation round in the CLI process (no scheduler involved)."""

import time

from conftest import sequenced_stream

from zenagent.app.automation.run import (
    RunSetupError,
    dispatch_run,
    run_headless,
    set_live_runner,
)
from zenagent.app.sessions.records import session_origin
from zenagent.automations.due import due_tasks
from zenagent.automations.schedule import Schedule
from zenagent.automations.store import RunLog, Task, TaskStore, new_task_id


def _task(project, **changes) -> Task:
    fields: dict = {
        "id": new_task_id(),
        "title": "CLI 轮",
        "prompt": "跑脚本",
        "project": str(project),
        "schedule": Schedule.parse("every 1m"),
        "anchor_at": int(time.time()) - 120,
    }
    fields.update(changes)
    return Task(**fields)


def _fake_prepare(stream):
    """A prepare seam that drives the real bootstrap off the fake stream."""

    async def prepare(options, **kwargs):
        from zenagent.app.runtime.bootstrap import prepare as bootstrap_prepare

        kwargs["stream_fn"] = stream
        return await bootstrap_prepare(options, **kwargs)

    return prepare


async def test_run_headless_writes_a_session_a_row_and_updates_the_task(
    tmp_path, monkeypatch, app_env
):
    project = tmp_path / "proj"
    project.mkdir()
    task = _task(project)
    TaskStore().add(task)
    monkeypatch.setattr(
        "zenagent.app.automation.run._prepare_headless",
        _fake_prepare(sequenced_stream(["无头结论"])),
    )
    row = await run_headless(task)
    assert row.status == "done"
    assert row.summary == "无头结论"
    assert row.trigger == "manual"
    assert row.run_number == 1
    # The row is in the shared log and the task moved on.
    history = RunLog().history(task.id)
    assert [r.run_id for r in history] == [row.run_id]
    updated = TaskStore().load()[0]
    assert updated.run_count == 1
    assert updated.anchor_at == row.started_at
    # The session exists, is titled, and is marked as an automation run.
    from pathlib import Path

    session = Path(row.session)
    assert session.exists()
    assert session_origin(session) == "automation"


async def test_a_live_runner_hook_replaces_the_headless_run(
    tmp_path, monkeypatch, app_env
):
    project = tmp_path / "proj"
    project.mkdir()
    task = _task(project, title="桌面")
    TaskStore().add(task)

    async def hook(t):
        from zenagent.automations.store import new_run_id

        assert t.id == task.id
        from dataclasses import replace

        row = _task_row(t)
        return replace(row, run_id=new_run_id(), trigger="manual")

    set_live_runner(hook)
    calls = []

    def _boom(options, **kwargs):
        calls.append("prepare")
        raise AssertionError("the headless bootstrap must not run")

    monkeypatch.setattr("zenagent.app.automation.run._prepare_headless", _boom)
    try:
        row = await dispatch_run(task)
        assert row.trigger == "manual"
        assert calls == []  # the hook owned the run; no bootstrap happened
    finally:
        set_live_runner(None)
    # Without a hook the headless path answers — and a missing project fails
    # loudly instead of pretending.
    try:
        await dispatch_run(_task(tmp_path / "nope"))
        raise AssertionError("expected RunSetupError")
    except RunSetupError:
        pass


def _task_row(task):
    from zenagent.automations.store import RunRecord

    return RunRecord(
        run_id="r_hook",
        task_id=task.id,
        title=task.title,
        project=task.project,
        session="",
        run_number=1,
        trigger="manual",
        missed=0,
        anchor=0,
        started_at=int(time.time()),
        status="done",
    )


async def test_a_headless_run_moves_the_anchor_so_the_scheduler_waits(
    tmp_path, monkeypatch, app_env
):
    project = tmp_path / "proj"
    project.mkdir()
    task = _task(project)
    TaskStore().add(task)
    monkeypatch.setattr(
        "zenagent.app.automation.run._prepare_headless",
        _fake_prepare(sequenced_stream(["无头结论"])),
    )
    await run_headless(task)
    now = time.time()
    # The anchor now sits at the run's start: no slot is due until the next
    # interval passes — the desktop scheduler must not re-fire this round.
    assert due_tasks(TaskStore().load(), RunLog().load(), now) == []


async def test_a_headless_round_starts_on_the_bootstrapped_chat_controller(
    tmp_path, monkeypatch, app_env
):
    """``run_headless`` drives a ``ChatController``; the seam must ask for one.

    Every other test here replaces ``_prepare_headless`` wholesale, so the one
    thing a headless round cannot do without — a chat controller to submit
    through — was never exercised. This test patches one level lower
    (``bootstrap.prepare``) and lets the production seam pick its own kwargs:
    a ``views=False`` there returns ``chat=None`` and the round has nothing to
    drive.
    """
    project = tmp_path / "proj"
    project.mkdir()
    task = _task(project)
    TaskStore().add(task)
    from zenagent.app.runtime import bootstrap

    real = bootstrap.prepare
    seen: dict = {}

    async def prepare(options, **kwargs):
        seen.update(kwargs)
        kwargs.setdefault("stream_fn", sequenced_stream(["无头结论"]))
        return await real(options, **kwargs)

    monkeypatch.setattr(bootstrap, "prepare", prepare)
    row = await run_headless(task)
    assert row.status == "done"
    assert row.summary == "无头结论"
    assert seen.get("views", True) is not False


async def test_read_only_automation_headless_refuses_writes_through_real_prepare(
    tmp_path, monkeypatch, app_env
):
    """A read-only task must keep gate.read_only=True and refuse write_file."""
    from conftest import scripted_stream

    from zenagent.app.runtime import bootstrap

    project = tmp_path / "proj"
    project.mkdir()
    target = project / "forbidden.txt"
    task = _task(project, permission="read-only")
    TaskStore().add(task)

    real = bootstrap.prepare
    captured_gate = []

    async def prepare(options, **kwargs):
        kwargs["stream_fn"] = scripted_stream(
            [
                ("tool", ("c1", "write_file", {"path": str(target), "content": "nope"})),
                ("end", "tool_use"),
            ],
            [("text", "写操作被拒绝"), ("end", "stop")],
        )
        prepared = await real(options, **kwargs)
        inner_gate = getattr(prepared.runtime.gate, "gate", prepared.runtime.gate)
        captured_gate.append((prepared.runtime.mode, inner_gate.read_only))
        return prepared

    monkeypatch.setattr(bootstrap, "prepare", prepare)
    row = await run_headless(task)
    assert row.status == "done"
    assert captured_gate == [("plan", True)]
    assert not target.exists()


async def test_automation_headless_setup_failure_leaves_no_running_row(
    tmp_path, monkeypatch, app_env
):
    """If bootstrap fails before running, RunLog/TaskStore must stay clean."""
    project = tmp_path / "proj"
    project.mkdir()
    task = _task(project)
    TaskStore().add(task)

    async def _boom(options, **kwargs):
        raise RuntimeError("missing API key")

    monkeypatch.setattr("zenagent.app.automation.run._prepare_headless", _boom)
    try:
        await run_headless(task)
        raise AssertionError("expected RuntimeError")
    except RuntimeError as exc:
        assert "missing API key" in str(exc)

    assert RunLog().history(task.id) == []
    assert TaskStore().load()[0].run_count == 0


def test_automations_cli_run_catches_setup_error(tmp_path, monkeypatch, app_env, capsys):
    """``zen automations run`` prints setup errors cleanly and returns 1."""
    from zenagent.cli.automationscmd import main as automations_main

    project = tmp_path / "proj"
    project.mkdir()
    task = _task(project)
    TaskStore().add(task)

    async def _boom(options, **kwargs):
        raise RuntimeError("missing API key")

    monkeypatch.setattr("zenagent.app.automation.run._prepare_headless", _boom)
    rc = automations_main(["run", task.id])
    assert rc == 1
    captured = capsys.readouterr()
    assert "missing API key" in captured.err

