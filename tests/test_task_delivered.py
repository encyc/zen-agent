from zenagent.agent.task_registry import TaskManager, TaskRun


def _run(task_id: str, *, status: str = "ok", started_at: float = 1.0) -> TaskRun:
    return TaskRun(
        task_id=task_id,
        call_id=f"call_{task_id}",
        name="worker",
        model_id="test/model",
        started_at=started_at,
        status=status,
        envelope="<task-result/>",
    )


def test_undelivered_lists_only_finished_runs():
    manager = TaskManager()
    manager._runs.update(
        {
            "task_1": _run("task_1", status="running"),
            "task_2": _run("task_2"),
        }
    )

    assert [run.task_id for run in manager.undelivered()] == ["task_2"]


def test_undelivered_is_sorted_by_start_time():
    manager = TaskManager()
    manager._runs["task_2"] = _run("task_2", started_at=20.0)
    manager._runs["task_1"] = _run("task_1", started_at=10.0)

    assert [run.task_id for run in manager.undelivered()] == ["task_1", "task_2"]


def test_mark_delivered_is_idempotent_and_ignores_unknown():
    manager = TaskManager()
    run = _run("task_1")
    manager._runs["task_1"] = run

    manager.mark_delivered("task_1")
    manager.mark_delivered("task_1")
    assert run.delivered is True
    assert manager.undelivered() == []
    manager.mark_delivered("nope")  # no raise


def test_delivered_is_independent_of_spend_reported():
    manager = TaskManager()
    run = _run("task_1")
    manager._runs["task_1"] = run
    run.spend_reported = True

    assert run.delivered is False
    assert [r.task_id for r in manager.undelivered()] == ["task_1"]


async def test_wait_marks_a_finished_run_delivered():
    manager = TaskManager()
    run = _run("task_1")
    manager._runs["task_1"] = run

    returned = await manager.wait("task_1", timeout_s=0.01)

    assert returned.delivered is True
    assert manager.undelivered() == []


async def test_wait_does_not_mark_a_running_run_delivered():
    manager = TaskManager()
    run = _run("task_1", status="running")
    manager._runs["task_1"] = run

    returned = await manager.wait("task_1", timeout_s=0.01)

    assert returned.status == "running"
    assert returned.delivered is False
