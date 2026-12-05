"""The ``automations`` wire domain over the in-host scheduler."""

import asyncio
import itertools
import json
import time
from types import SimpleNamespace

from conftest import sequenced_stream

from tests.automation_helpers import make_host, real_prepare
from zenagent.app.automation_schedule import Schedule
from zenagent.app.automation_store import (
    RunLog,
    RunRecord,
    Task,
    TaskStore,
    new_task_id,
)
from zenagent.cli.rpc.automations import set_scheduler


async def _host(tmp_path, monkeypatch, *, real=False):
    project = tmp_path / "proj"
    project.mkdir(parents=True, exist_ok=True)
    prepare = real_prepare(sequenced_stream(["结论"])) if real else None
    host, writes = await make_host(tmp_path, monkeypatch, prepare=prepare)
    return host, writes, project


async def _op(host, writes, op: str, **fields) -> dict:
    request = {"type": "automations", "id": f"q-{op}-{time.time_ns()}", "op": op}
    request.update(fields)
    return await call_automations(host, writes, request)


async def call_automations(host, writes: list[dict], request: dict) -> dict:
    from tests.automation_helpers import call

    return await call(host, writes, request)


def _assert_error(frame: dict, code: str | None = None) -> None:
    assert frame.get("type") == "error", frame
    if code is not None:
        assert frame.get("code") == code, frame


async def test_ops_work_with_no_project_open(tmp_path, monkeypatch, app_env):
    host, writes, _project = await _host(tmp_path, monkeypatch)
    frame = await _op(host, writes, "list")
    assert frame["ok"] is True
    assert frame["tasks"] == []
    assert frame["schedulerActive"] is False
    # get on an unknown task is an honest error, not a crash.
    frame = await _op(host, writes, "get", task_id="a_nope")
    _assert_error(frame)


async def test_automations_list_runs_store_load_off_loop(tmp_path, monkeypatch, app_env):
    import threading

    host, writes, _project = await _host(tmp_path, monkeypatch)
    seen: list[threading.Thread] = []
    main_thread = threading.current_thread()
    real_load = TaskStore.load

    def spy_load(self):
        seen.append(threading.current_thread())
        return real_load(self)

    monkeypatch.setattr(TaskStore, "load", spy_load)
    frame = await _op(host, writes, "list")
    assert frame["ok"] is True
    assert seen and all(t is not main_thread for t in seen)


async def test_create_validates_the_project_and_unique_title(
    tmp_path, monkeypatch, app_env
):
    host, writes, project = await _host(tmp_path, monkeypatch)
    made = await _op(
        host,
        writes,
        "create",
        title="日报",
        prompt="跑脚本",
        project=str(project),
        schedule="daily 08:30",
    )
    assert made["ok"] is True
    task = made["task"]
    assert task["title"] == "日报"
    assert task["status"] == "active"
    assert task["anchor_at"] > 0 and task["created_at"] > 0
    assert task["permission"] == "auto" and task["timeout_minutes"] == 30

    missing = await _op(
        host,
        writes,
        "create",
        title="别的",
        prompt="跑脚本",
        project=str(tmp_path / "never-made"),
        schedule="daily 08:30",
    )
    _assert_error(missing)
    duplicate = await _op(
        host,
        writes,
        "create",
        title="日报",
        prompt="跑脚本",
        project=str(project),
        schedule="daily 08:30",
    )
    _assert_error(duplicate)
    bad_schedule = await _op(
        host,
        writes,
        "create",
        title="第三个",
        prompt="跑脚本",
        project=str(project),
        schedule="weekly",
    )
    _assert_error(bad_schedule)


async def test_update_moves_the_anchor_only_when_the_schedule_changes(
    tmp_path, monkeypatch, app_env
):
    host, writes, project = await _host(tmp_path, monkeypatch)
    made = await _op(
        host,
        writes,
        "create",
        title="日报",
        prompt="跑脚本",
        project=str(project),
        schedule="daily 08:30",
    )
    task_id = made["task"]["id"]
    before = made["task"]["anchor_at"]
    await _op(host, writes, "update", task_id=task_id, prompt="改成别的")
    after_prompt = TaskStore().load()[0]
    assert after_prompt.prompt == "改成别的"
    assert after_prompt.anchor_at == before  # an edit is not a reschedule
    await _op(host, writes, "update", task_id=task_id, schedule="daily 09:00")
    after_schedule = TaskStore().load()[0]
    assert after_schedule.anchor_at >= before
    assert after_schedule.schedule.at == "09:00"
    # A completed `once` task comes back to active on an update.
    store = TaskStore()
    once_id = (
        await _op(
            host,
            writes,
            "create",
            title="一次性",
            prompt="跑一次",
            project=str(project),
            schedule=f"once {time.strftime('%Y-%m-%d %H:%M', time.localtime(time.time() - 7200))}",
        )
    )["task"]["id"]
    store.update(once_id, status="completed")
    await _op(host, writes, "update", task_id=once_id, prompt="再来")
    revived = next(t for t in TaskStore().load() if t.id == once_id)
    assert revived.status == "active"


async def test_set_enabled_pauses_and_resumes(tmp_path, monkeypatch, app_env):
    host, writes, project = await _host(tmp_path, monkeypatch)
    task_id = (
        await _op(
            host,
            writes,
            "create",
            title="日报",
            prompt="跑脚本",
            project=str(project),
            schedule="daily 08:30",
        )
    )["task"]["id"]
    anchor_before = TaskStore().load()[0].anchor_at
    # Put the anchor in the past so the resume's "anchor moves to now" is
    # visible at the one-second resolution of the timestamps.
    TaskStore().update(task_id, anchor_at=int(time.time()) - 300)
    anchor_before = TaskStore().load()[0].anchor_at
    off = await _op(host, writes, "set_enabled", task_id=task_id, enabled=False)
    assert off["task"]["status"] == "paused"
    paused = TaskStore().load()[0]
    assert paused.anchor_at == anchor_before
    await asyncio.sleep(0.05)
    on = await _op(host, writes, "set_enabled", task_id=task_id, enabled=True)
    assert on["task"]["status"] == "active"
    resumed = TaskStore().load()[0]
    assert resumed.anchor_at > anchor_before  # resume waits for a fresh slot


async def test_run_now_and_stop_need_a_scheduler(tmp_path, monkeypatch, app_env):
    host, writes, project = await _host(tmp_path, monkeypatch)
    task = _simple_task(project)
    TaskStore().add(task)
    # No scheduler: refuse with the wire code, never pretend.
    frame = await _op(host, writes, "run_now", task_id=task.id)
    _assert_error(frame, "scheduler_inactive")
    frame = await _op(host, writes, "stop", task_id=task.id)
    _assert_error(frame, "scheduler_inactive")

    calls: list[str] = []

    class StubScheduler:
        active = True

        def in_flight(self):
            return {}

        def queued(self):
            return []

        async def run_now(self, key):
            calls.append(f"run:{key}")
            return task, None, False

        async def stop_run(self, key):
            calls.append(f"stop:{key}")
            return True

    set_scheduler(StubScheduler())
    try:
        frame = await _op(host, writes, "run_now", task_id=task.id)
        assert frame["ok"] is True
        assert frame["task"]["id"] == task.id
        frame = await _op(host, writes, "stop", task_id=task.id)
        assert frame["ok"] is True and frame["stopped"] is True
        assert calls == [f"run:{task.id}", f"stop:{task.id}"]
    finally:
        set_scheduler(None)


def _simple_task(project, **changes) -> Task:
    fields: dict = {
        "id": new_task_id(),
        "title": "日报",
        "prompt": "跑脚本",
        "project": str(project),
        "schedule": Schedule.parse("daily 08:30"),
        "anchor_at": int(time.time()) + 3600,
    }
    fields.update(changes)
    return Task(**fields)


async def test_delete_trashes_unclaimed_run_sessions(tmp_path, monkeypatch, app_env):
    host, writes, project = await _host(tmp_path, monkeypatch)
    task = _simple_task(project, title="删我")
    TaskStore().add(task)
    unclaimed = tmp_path / "sessions" / "run-a.jsonl"
    claimed = tmp_path / "sessions" / "run-b.jsonl"
    for path, spoke in ((unclaimed, False), (claimed, True)):
        path.parent.mkdir(parents=True, exist_ok=True)
        marks = [{"type": "automation", "kind": "start", "taskId": task.id, "at": 1}]
        if spoke:
            marks.append({"type": "automation", "kind": "claim", "at": 2})
        path.write_text(
            "\n".join(json.dumps(m) for m in marks) + "\n", encoding="utf-8"
        )
    log = RunLog()
    for index, (run_id, path) in enumerate((("r_a", unclaimed), ("r_b", claimed))):
        log.append(
            RunRecord(
                run_id=run_id,
                task_id=task.id,
                title=task.title,
                project=task.project,
                session=str(path),
                run_number=index + 1,
                trigger="schedule",
                missed=0,
                anchor=0,
                started_at=int(time.time()) - 600,
                ended_at=int(time.time()) - 300,
                status="done",
            )
        )
    frame = await _op(host, writes, "delete", task_id=task.id)
    assert frame["ok"] is True and frame["removed"] is True
    assert TaskStore().load() == []
    assert not unclaimed.exists()
    assert (unclaimed.parent / ".trash" / unclaimed.name).exists()
    assert claimed.exists()  # the user spoke there


async def test_list_reports_next_due_and_last_run(tmp_path, monkeypatch, app_env):
    host, writes, project = await _host(tmp_path, monkeypatch)
    task = _simple_task(project, anchor_at=int(time.time()) + 120)
    TaskStore().add(task)
    RunLog().append(
        RunRecord(
            run_id="r_last",
            task_id=task.id,
            title=task.title,
            project=task.project,
            session=str(tmp_path / "s.jsonl"),
            run_number=1,
            trigger="schedule",
            missed=0,
            anchor=0,
            started_at=int(time.time()) - 600,
            ended_at=int(time.time()) - 300,
            status="done",
            summary="昨天的结论",
            cost=0.5,
        )
    )
    frame = await _op(host, writes, "list")
    view = frame["tasks"][0]
    assert view["id"] == task.id
    assert view["status"] == "active"
    assert view["nextDue"] is not None and view["nextDue"] > time.time()
    assert view["lastRun"]["runId"] == "r_last"
    assert view["lastRun"]["status"] == "done"
    assert view["lastRun"]["summary"] == "昨天的结论"
    assert view["current"] is None  # nothing in flight, nothing queued
    detail = await _op(host, writes, "get", task_id=task.id)
    assert detail["task"]["id"] == task.id
    assert [row["runId"] for row in detail["runs"]] == ["r_last"]


async def test_list_reports_a_live_round_and_the_queue(tmp_path, monkeypatch, app_env):
    host, writes, project = await _host(tmp_path, monkeypatch, real=True)
    task = _simple_task(project, anchor_at=int(time.time()) + 3600)
    TaskStore().add(task)
    live_row = RunRecord(
        run_id="r_live",
        task_id=task.id,
        title=task.title,
        project=task.project,
        session=str(tmp_path / "live.jsonl"),
        run_number=1,
        trigger="manual",
        missed=0,
        anchor=0,
        started_at=int(time.time()),
        status="running",
    )
    states = {
        "live": ({"r_live": live_row}, []),
        "queued": (
            {},
            [SimpleNamespace(task=task, trigger="manual", reason="no-slot")],
        ),
    }
    current = "live"

    scheduler = SimpleNamespace(
        active=True,
        in_flight=lambda: states[current][0],
        queued=lambda: states[current][1],
        wake=lambda: None,
    )
    set_scheduler(scheduler)
    try:
        frame = await _op(host, writes, "list")
        view = frame["tasks"][0]
        assert frame["schedulerActive"] is True
        assert view["current"]["run"]["runId"] == "r_live"
        assert view["current"]["queued"] is False
        current = "queued"
        frame = await _op(host, writes, "list")
        view = frame["tasks"][0]
        assert view["current"]["run"] is None
        assert view["current"]["queued"] is True
        assert view["current"]["reason"] == "no-slot"
    finally:
        set_scheduler(None)


async def test_preview_reports_three_slots_or_a_problem(tmp_path, monkeypatch, app_env):
    host, writes, _project = await _host(tmp_path, monkeypatch)
    frame = await _op(host, writes, "preview", schedule="daily 08:30")
    assert frame["ok"] is True
    assert frame["valid"] is True and frame["problem"] is None
    next_slots = frame["next"]
    assert len(next_slots) == 3
    assert all(a < b for a, b in itertools.pairwise(next_slots))
    assert all(s > time.time() - 1 for s in next_slots)
    frame = await _op(host, writes, "preview", schedule="weekly")
    assert frame["valid"] is False
    assert frame["problem"]
    assert frame["next"] == []
    # A past `once` legitimately has fewer than three slots left.
    frame = await _op(
        host,
        writes,
        "preview",
        schedule=f"once {time.strftime('%Y-%m-%d %H:%M', time.localtime(time.time() - 60))}",
    )
    assert frame["valid"] is True
    assert frame["next"] == []


async def test_every_write_wakes_the_scheduler(tmp_path, monkeypatch, app_env):
    host, writes, project = await _host(tmp_path, monkeypatch)
    wakes: list[str] = []

    class WakingScheduler:
        active = True

        def wake(self) -> None:
            wakes.append("wake")

        def in_flight(self):
            return {}

        def queued(self):
            return []

    set_scheduler(WakingScheduler())
    try:
        task_id = (
            await _op(
                host,
                writes,
                "create",
                title="日报",
                prompt="跑脚本",
                project=str(project),
                schedule="daily 08:30",
            )
        )["task"]["id"]
        await _op(host, writes, "update", task_id=task_id, prompt="改")
        await _op(host, writes, "set_enabled", task_id=task_id, enabled=False)
        await _op(host, writes, "set_enabled", task_id=task_id, enabled=True)
        await _op(host, writes, "delete", task_id=task_id)
        assert wakes == ["wake"] * 5
    finally:
        set_scheduler(None)
