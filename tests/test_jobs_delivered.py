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


def test_finish_hooks_fire_and_can_be_removed():
    manager = JobManager()
    job = _job("bg_1")
    manager._jobs["bg_1"] = job
    seen: list[str] = []

    unsubscribe = manager.add_finish_hook(lambda finished: seen.append(finished.id))
    manager._announce_finished(job)
    assert seen == ["bg_1"]

    unsubscribe()
    manager._announce_finished(job)
    assert seen == ["bg_1"]


def test_a_raising_finish_hook_does_not_break_the_manager():
    manager = JobManager()
    job = _job("bg_1")
    manager._jobs["bg_1"] = job
    seen: list[str] = []

    def boom(_job):
        raise RuntimeError("hook failed")

    manager.add_finish_hook(boom)
    manager.add_finish_hook(lambda finished: seen.append(finished.id))

    manager._announce_finished(job)  # must not raise

    assert seen == ["bg_1"]


def test_undelivered_filters_by_owner():
    """Two live sessions share one manager; neither may see the other's output."""
    from zenagent.agent import active_run

    manager = JobManager()
    own = _job("bg_a")
    other = _job("bg_b")
    # ``JobManager.start`` stamps the owning run; the helper builds the same
    # shape without spawning, so the stamp is set here.
    with active_run.bind("session-a"):
        own.run_id = active_run.current_id()
    with active_run.bind("session-b"):
        other.run_id = active_run.current_id()
    manager._jobs.update({"bg_a": own, "bg_b": other})

    assert [job.id for job in manager.undelivered("session-a")] == ["bg_a"]
    assert [job.id for job in manager.undelivered("session-b")] == ["bg_b"]
    assert len(manager.undelivered()) == 2


def test_snapshot_returns_a_job_by_id_including_its_output():
    manager = JobManager()
    job = _job("bg_1")
    job._buffer.add(b"hello from the job\n")
    manager._jobs["bg_1"] = job

    found = manager.snapshot("bg_1")
    assert found is not None
    assert found.output == "hello from the job\n"
    assert manager.snapshot("nope") is None
