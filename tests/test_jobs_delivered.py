from zenagent.tools.jobs import Job, JobManager


def _job(job_id: str, *, status: str = "ok", started_at: float = 1.0) -> Job:
    job = Job(id=job_id, command="true", timeout_s=600.0)
    job.status = status
    job.started_at = started_at
    return job


def test_undelivered_lists_only_finished_and_unmarked_jobs():
    manager = JobManager()
    running = _job("bg_1", status="running")
    finished = _job("bg_2", started_at=2.0)
    already = _job("bg_3", started_at=3.0)
    already.delivered = True
    manager._jobs.update({"bg_1": running, "bg_2": finished, "bg_3": already})

    assert [job.id for job in manager.undelivered()] == ["bg_2"]


def test_undelivered_is_sorted_by_start_time():
    manager = JobManager()
    manager._jobs["bg_2"] = _job("bg_2", started_at=20.0)
    manager._jobs["bg_1"] = _job("bg_1", started_at=10.0)

    assert [job.id for job in manager.undelivered()] == ["bg_1", "bg_2"]


def test_mark_delivered_clears_it_and_ignores_unknown_ids():
    manager = JobManager()
    job = _job("bg_1")
    manager._jobs["bg_1"] = job

    manager.mark_delivered("bg_1")
    assert job.delivered is True
    assert manager.undelivered() == []
    manager.mark_delivered("nope")  # no raise
