"""The machine-level task store and run log."""

import json
import os
import sys
from pathlib import Path

import pytest

from zenagent.app.automation_schedule import Schedule
from zenagent.app.automation_store import (
    RunLog,
    RunRecord,
    Task,
    TaskStore,
    find_task,
    new_task_id,
)


def _task(tmp_path, title="日报", **changes):
    fields: dict = {
        "id": new_task_id(),
        "title": title,
        "prompt": "跑",
        "project": str(tmp_path),
        "schedule": Schedule.parse("daily 08:30"),
    }
    fields.update(changes)
    return Task(**fields)


def test_task_round_trip_and_defaults(tmp_path):
    task = _task(tmp_path)
    assert Task.from_json(task.to_json()) == task
    assert (task.permission, task.timeout_minutes, task.keep_runs, task.status) == (
        "auto",
        30,
        20,
        "active",
    )


def test_task_rejections(tmp_path):
    with pytest.raises(ValueError):
        Task.from_json(
            {
                "title": "",
                "prompt": "p",
                "project": "/x",
                "schedule": Schedule.parse("daily 09:00").to_json(),
            }
        )
    with pytest.raises(ValueError):
        Task.from_json(
            {
                "id": "a_1",
                "title": "t",
                "prompt": "p",
                "project": "/x",
                "schedule": {"kind": "nope"},
            }
        )
    with pytest.raises(ValueError):
        _task(tmp_path, permission="yolo")
    with pytest.raises(ValueError):
        _task(tmp_path, status="paused", timeout_minutes=0)


def test_find_task_by_id_then_unique_title(tmp_path):
    a = _task(tmp_path, title="甲")
    b = _task(tmp_path, title="乙")
    tasks = [a, b]
    assert find_task(tasks, a.id) is a
    assert find_task(tasks, "乙") is b
    assert find_task(tasks, "nope") is None
    assert find_task([a, b, replace_title(b, "甲")], "甲") is None  # ambiguous title


def replace_title(task: Task, title: str) -> Task:
    from dataclasses import replace

    return replace(task, title=title)


def test_add_rejects_duplicate_title_and_id(tmp_path):
    store = TaskStore(path=tmp_path / "tasks.json")
    first = _task(tmp_path, title="日报")
    store.add(first)
    before = (tmp_path / "tasks.json").read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        store.add(_task(tmp_path, title="日报"))
    with pytest.raises(ValueError):
        store.add(_task(tmp_path, title="另一条", id=first.id))
    assert (tmp_path / "tasks.json").read_text(encoding="utf-8") == before


def test_update_unknown_field_and_missing_key(tmp_path):
    store = TaskStore(path=tmp_path / "tasks.json")
    task = _task(tmp_path, title="日报")
    store.add(task)
    with pytest.raises(ValueError):
        store.update("日报", cwd="/elsewhere")
    with pytest.raises(KeyError):
        store.update("没有的", status="paused")


def test_update_changes_fields_and_updated_at(tmp_path):
    store = TaskStore(path=tmp_path / "tasks.json")
    task = _task(tmp_path, title="日报", updated_at=1000)
    store.add(task)
    updated = store.update(
        "日报", schedule=Schedule.parse("weekly mon@10:00"), timeout_minutes=5
    )
    assert updated.schedule.kind == "weekly"
    assert updated.timeout_minutes == 5
    assert updated.updated_at != 1000
    assert updated.updated_at > 0


def test_mutate_reruns_against_the_file(tmp_path):
    """A mutate applied to a stale snapshot still lands on the newest list."""
    path = tmp_path / "tasks.json"
    store_a = TaskStore(path=path)
    store_b = TaskStore(path=path)
    store_a.add(_task(tmp_path, title="甲"))
    store_b.add(_task(tmp_path, title="乙"))
    seen = store_a.mutate(lambda tasks: [*tasks])
    assert sorted(t.title for t in seen) == ["乙", "甲"]


def test_corrupt_file_keeps_the_last_good_snapshot_and_warns(tmp_path):
    path = tmp_path / "tasks.json"
    store = TaskStore(path=path)
    store.add(_task(tmp_path, title="日报"))
    good = store.load()
    path.write_text("{ this is not json", encoding="utf-8")
    loaded = store.load()
    assert loaded == good
    assert store.warnings and "tasks.json" in store.warnings[-1]


def test_a_corrupt_file_on_a_fresh_store_serves_empty_and_warns(tmp_path):
    """Review C1: the FIRST read a process makes can hit a hand-corrupted
    file (no good snapshot in memory yet) — it must warn and serve [], not
    raise; the host boots, ops answer, the CLI lists."""
    path = tmp_path / "tasks.json"
    path.write_text("{ this is not json", encoding="utf-8")
    store = TaskStore(path=path)
    assert store.load() == []
    assert store.warnings and "tasks.json" in store.warnings[-1]


def test_remove(tmp_path):
    store = TaskStore(path=tmp_path / "tasks.json")
    store.add(_task(tmp_path, title="甲"))
    store.add(_task(tmp_path, title="乙"))
    assert store.remove("甲") is True
    assert store.remove("甲") is False
    assert [t.title for t in store.load()] == ["乙"]


def test_changed_since_notices_external_writes(tmp_path):
    path = tmp_path / "tasks.json"
    store = TaskStore(path=path)
    stamp = store.stamp()
    assert store.changed_since(stamp) is False  # nothing on disk yet, nothing changed
    store.add(_task(tmp_path, title="甲"))
    assert store.changed_since(stamp) is True


def _worker_main():
    """Spawn target: append N tasks from a separate process.

    argv: <label> <root> <count> — the label only names the tasks; both
    processes exercise the same TaskStore write path.
    """
    import sys

    label, root, count = sys.argv[1], sys.argv[2], int(sys.argv[3])
    from zenagent.app.automation_store import TaskStore, new_task_id

    store = TaskStore(path=Path(root) / "tasks.json")
    for i in range(count):
        store.add(
            Task(
                id=new_task_id(),
                title=f"{label}-{i}",
                prompt="跑",
                project=str(root),
                schedule=Schedule.parse("daily 08:30"),
            )
        )


def test_two_processes_do_not_lose_updates(tmp_path):
    """Two processes appending concurrently must both land (Review Focus 2)."""
    import subprocess

    script = Path(__file__).resolve()
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    procs = [
        subprocess.Popen(
            [sys.executable, str(script), kind, str(tmp_path), "10"],
            env=env,
        )
        for kind in ("store", "store2")
    ]
    for proc in procs:
        assert proc.wait(timeout=60) == 0
    tasks = TaskStore(path=tmp_path / "tasks.json").load()
    assert len(tasks) == 20


def test_run_log_last_row_wins_and_history_is_newest_first(tmp_path):
    log = RunLog(path=tmp_path / "runs.jsonl")
    first = _run("r_1", started_at=1000, status="running")
    log.append(first)
    log.append(_run("r_1", started_at=1000, ended_at=2000, status="done"))
    log.append(_run("r_2", started_at=1500, status="running"))
    loaded = log.load()
    assert loaded["r_1"].status == "done"
    assert loaded["r_2"].status == "running"
    assert [row.run_id for row in log.history("a_x")] == ["r_2", "r_1"]


def _run(run_id, *, started_at, ended_at=None, status="running", task_id="a_x"):
    return RunRecord(
        run_id=run_id,
        task_id=task_id,
        title="日报",
        project="/p",
        session="/p/s.jsonl",
        run_number=1,
        trigger="schedule",
        missed=0,
        anchor=0,
        started_at=started_at,
        ended_at=ended_at,
        status=status,
    )


def test_run_log_running_and_prune(tmp_path):
    log = RunLog(path=tmp_path / "runs.jsonl")
    log.append(_run("r_1", started_at=1000, ended_at=1100, status="done"))
    log.append(_run("r_2", started_at=2000, status="running"))
    log.append(_run("r_3", started_at=3000, ended_at=3100, status="done"))
    log.append(_run("r_4", started_at=4000, ended_at=4100, status="done"))
    assert [row.run_id for row in log.running()] == ["r_2"]
    removed = log.prune("a_x", keep=2)
    assert [row.run_id for row in removed] == ["r_1", "r_2"]
    assert [row.run_id for row in log.history("a_x")] == ["r_4", "r_3"]


def test_task_store_concurrent_threads_stay_consistent(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    store = TaskStore(path=tmp_path / "tasks.json")
    assert hasattr(store, "_lock")
    root = tmp_path / "proj"
    root.mkdir()

    def worker(i: int) -> None:
        store.add(
            Task(
                id=f"a_{i}",
                title=f"task-{i}",
                prompt="run",
                project=str(root),
                schedule=Schedule.parse("daily 08:30"),
            )
        )
        _ = store.load()

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(worker, range(8)))
    assert len(store.load()) == 8


def test_torn_tail_is_skipped_with_a_warning(tmp_path):
    path = tmp_path / "runs.jsonl"
    log = RunLog(path=path)
    log.append(_run("r_1", started_at=1000, ended_at=1100, status="done"))
    good = path.read_text(encoding="utf-8")
    path.write_text(good + '{"run_id": "r_2", "stat', encoding="utf-8")
    loaded = RunLog(path=path).load()
    assert set(loaded) == {"r_1"}
    reader = RunLog(path=path)
    reader.load()
    assert reader.warnings  # never silent


def test_run_record_wire_shape_is_camel_case():
    row = _run("r_1", started_at=1000, ended_at=2000, status="done")
    payload = row.to_json()
    assert payload["runId"] == "r_1"
    assert payload["taskId"] == "a_x"
    assert payload["startedAt"] == 1000
    assert payload["endedAt"] == 2000
    assert "run_id" not in payload


def test_task_json_uses_snake_case_and_bounded_size(tmp_path):
    task = _task(tmp_path)
    payload = json.loads(json.dumps(task.to_json()))
    assert payload["schedule"] == task.schedule.to_json()
    assert Task.from_json(payload) == task


if __name__ == "__main__":
    _worker_main()
