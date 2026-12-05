"""The automations tools over the machine-level store."""

from __future__ import annotations

import time

from zenagent.app.automation_schedule import Schedule
from zenagent.app.automation_store import RunRecord, Task, TaskStore, new_task_id
from zenagent.tools.automations import PERMISSION_NOTICE, build_automation_tools


def _tools(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    (root / ".git").mkdir(parents=True, exist_ok=True)
    read_tool, edit_tool = build_automation_tools(root)
    return root, read_tool, edit_tool


async def _call(tool, **args):
    result = await tool.execute("call-1", args, None, None)
    return result.content[0].text, result.is_error


def _task(project, title="日报", **changes) -> Task:
    fields: dict = {
        "id": new_task_id(),
        "title": title,
        "prompt": "跑脚本",
        "project": str(project),
        "schedule": Schedule.parse("daily 08:30"),
        "anchor_at": int(time.time()) + 3600,
    }
    fields.update(changes)
    return Task(**fields)


async def test_list_and_show_are_scoped_to_the_project(tmp_path, monkeypatch, app_env):
    mine = tmp_path / "proj"
    other = tmp_path / "elsewhere"
    for directory in (mine, other):
        (directory / ".git").mkdir(parents=True, exist_ok=True)
    store = TaskStore()
    store.add(_task(mine))
    store.add(_task(other, title="别处的"))
    root, read_tool, _edit = _tools(tmp_path, monkeypatch)
    assert root == mine
    text, is_error = await _call(read_tool, action="list")
    assert is_error is False
    assert "日报" in text
    assert "别处的" not in text  # another project's task is not this tool's business
    text, is_error = await _call(read_tool, action="show", id="日报")
    assert is_error is False
    assert "跑脚本" in text
    text, is_error = await _call(read_tool, action="show", id="别处的")
    assert is_error is True  # not visible from here: say so, don't leak it


async def test_create_update_delete(tmp_path, monkeypatch, app_env):
    root, _read, edit_tool = _tools(tmp_path, monkeypatch)
    _text, is_error = await _call(
        edit_tool,
        action="create",
        title="日报",
        prompt="跑脚本",
        schedule="daily 08:30",
    )
    assert is_error is False
    created = TaskStore().load()[0]
    assert created.title == "日报"
    assert created.project == str(root)
    assert created.permission == "auto"

    _text, is_error = await _call(
        edit_tool, action="update", id=created.id, prompt="改一下", enabled=False
    )
    assert is_error is False
    updated = TaskStore().load()[0]
    assert updated.prompt == "改一下"
    assert updated.status == "paused"

    _text, is_error = await _call(edit_tool, action="delete", id=created.id)
    assert is_error is False
    assert TaskStore().load() == []


async def test_run_uses_the_live_runner_when_present(tmp_path, monkeypatch, app_env):
    root, _read, edit_tool = _tools(tmp_path, monkeypatch)
    store = TaskStore()
    task = store.add(_task(root))
    ran: list[str] = []

    async def hook(t):
        ran.append(t.id)
        return RunRecord(
            run_id="r_live",
            task_id=t.id,
            title=t.title,
            project=t.project,
            session=str(root / "live.jsonl"),
            run_number=1,
            trigger="manual",
            missed=0,
            anchor=0,
            started_at=int(time.time()),
            status="done",
        )

    from zenagent.app.automation_run import set_live_runner

    set_live_runner(hook)
    try:
        text, is_error = await _call(edit_tool, action="run", id=task.id)
        assert is_error is False
        assert ran == [task.id]
        assert "done" in text
    finally:
        set_live_runner(None)
    # Without a hook the ask falls back to the headless round — which fails
    # loudly on a bad model setup instead of pretending; the honest surface
    # here is that it tried (a missing project errors before any run).
    missing = store.add(_task(tmp_path / "nope", title="无项目", prompt="x"))
    text, is_error = await _call(edit_tool, action="run", id=missing.id)
    assert is_error is True
    assert "nope" in text or "project" in text


async def test_create_reports_a_bad_schedule(tmp_path, monkeypatch, app_env):
    _root, _read, edit_tool = _tools(tmp_path, monkeypatch)
    _text, is_error = await _call(
        edit_tool, action="create", title="坏", prompt="x", schedule="weekly"
    )
    assert is_error is True
    assert TaskStore().load() == []
    _text, is_error = await _call(
        edit_tool, action="create", title="坏2", prompt="x", schedule="hourly 5"
    )
    assert is_error is True


def test_descriptions_say_the_desktop_app_schedules():
    from zenagent.prompts import tool_description

    read_doc = tool_description("automations")
    edit_doc = tool_description("automation_edit")
    for doc in (read_doc, edit_doc):
        assert "desktop app" in doc
        assert len(doc) <= 600
    assert "headless" in edit_doc or "run" in edit_doc
    # The two-tier boundary, in spec §7.10's own words.
    for tier in ("auto", "read-only"):
        assert tier in PERMISSION_NOTICE
    assert "credential" in PERMISSION_NOTICE


async def test_build_automation_tools_accepts_explicit_hooks(tmp_path, app_env):
    root = tmp_path / "proj"
    (root / ".git").mkdir(parents=True, exist_ok=True)
    task = TaskStore().add(_task(root))
    trashed: list[str] = []
    dispatched: list[str] = []

    async def fake_dispatch(t):
        dispatched.append(t.id)
        return RunRecord(
            run_id="r_inj",
            task_id=t.id,
            title=t.title,
            project=t.project,
            session="",
            run_number=1,
            trigger="manual",
            missed=0,
            anchor=0,
            started_at=int(time.time()),
            status="done",
        )

    def fake_trash(task_id: str) -> list[str]:
        trashed.append(task_id)
        return ["old.jsonl"]

    _read, edit_tool = build_automation_tools(
        root, dispatch_run=fake_dispatch, trash_runs=fake_trash
    )
    text, is_error = await _call(edit_tool, action="run", id=task.id)
    assert is_error is False
    assert dispatched == [task.id]
    assert "done" in text

    text, is_error = await _call(edit_tool, action="delete", id=task.id)
    assert is_error is False
    assert trashed == [task.id]
    assert "1 unclaimed run log(s)" in text
