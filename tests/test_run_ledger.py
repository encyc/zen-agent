"""RunLedger: durable, replayable, best-effort run records."""

from __future__ import annotations

import json
from pathlib import Path

from zenagent.app.sessions.runs import RunLedger, status_for_termination


def _ledger(tmp_path: Path) -> RunLedger:
    return RunLedger(tmp_path / "runs.jsonl")


def test_missing_file_reads_empty(tmp_path):
    assert _ledger(tmp_path).load() == []


def test_start_and_finish_round_trip(tmp_path):
    ledger = _ledger(tmp_path)
    run = ledger.start(
        kind="coding",
        agent_id="main",
        session="/p/sessions/a.jsonl",
        label="a",
    )
    assert run.status == "running"
    assert run.ended_at is None

    finished = ledger.finish(
        run,
        status="done",
        termination="stop",
        turns=3,
        cost=0.0123,
        duration_ms=42,
    )
    assert finished.ended_at is not None
    assert finished.cost == 0.0123

    [loaded] = ledger.load()
    assert loaded.id == run.id
    assert loaded.status == "done"
    assert loaded.termination == "stop"
    assert loaded.turns == 3
    assert loaded.cost == 0.0123
    assert loaded.duration_ms == 42
    assert loaded.session == "/p/sessions/a.jsonl"
    assert loaded.label == "a"


def test_last_record_per_id_wins(tmp_path):
    ledger = _ledger(tmp_path)
    run = ledger.start(kind="swarm", agent_id="research", work_item_id="w1")
    ledger.finish(run, status="failed", termination="error", error="boom")
    ledger.finish(run, status="done", termination="stop")

    [loaded] = ledger.load()
    assert loaded.status == "done"
    assert loaded.error is None


def test_bad_lines_are_skipped_with_warnings(tmp_path):
    path = tmp_path / "runs.jsonl"
    ledger = _ledger(tmp_path)
    run = ledger.start(kind="coding")
    with path.open("a", encoding="utf-8") as handle:
        handle.write("{not json\n")
        handle.write(json.dumps({"type": "other"}) + "\n")

    rows = ledger.load()
    assert [row.id for row in rows] == [run.id]
    assert any("not JSON" in warning for warning in ledger.warnings)
    assert any("not a run" in warning for warning in ledger.warnings)


def test_list_filters_and_caps_newest_first(tmp_path):
    ledger = _ledger(tmp_path)
    first = ledger.start(kind="coding", agent_id="main")
    ledger.finish(first, status="done", termination="stop")
    second = ledger.start(kind="zen_worker", agent_id="worker-a")
    ledger.finish(second, status="done", termination="stop")
    third = ledger.start(kind="swarm", agent_id="research", work_item_id="w1")
    ledger.finish(third, status="failed", termination="max_turns")

    assert [row.id for row in ledger.list(kind="swarm")] == [third.id]
    assert [row.id for row in ledger.list(agent="worker-a")] == [second.id]
    assert [row.id for row in ledger.list(work_item="w1")] == [third.id]
    assert [row.id for row in ledger.list(status="failed")] == [third.id]
    assert len(ledger.list(since=0)) == 3
    assert ledger.list(since=third.started_at + 1) == []
    assert len(ledger.list(limit=2)) == 2
    assert ledger.list(limit=0) == []


def test_get_by_id(tmp_path):
    ledger = _ledger(tmp_path)
    run = ledger.start(kind="coding")
    assert ledger.get(run.id) == run
    assert ledger.get("missing") is None


def test_record_shape_is_camel_case(tmp_path):
    ledger = _ledger(tmp_path)
    run = ledger.start(
        kind="zen_worker",
        agent_id="worker",
        session="/p/s.jsonl",
        parent_run_id="r_parent",
        label="focus",
    )
    raw = json.loads((tmp_path / "runs.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert raw["type"] == "run"
    assert raw["id"] == run.id
    assert raw["agentId"] == "worker"
    assert raw["parentRunId"] == "r_parent"
    assert raw["startedAt"] == run.started_at


def test_status_mapping():
    assert status_for_termination("stop") == "done"
    assert status_for_termination("tool_terminate") == "done"
    assert status_for_termination("aborted") == "aborted"
    assert status_for_termination("max_cost") == "failed"
    assert status_for_termination("error") == "failed"
    assert status_for_termination(None) == "done"


async def test_prepare_records_a_coding_run(app_env, monkeypatch):
    from conftest import text_stream

    from zenagent.app.runtime.agent_profile import AgentProfile
    from zenagent.app.runtime.bootstrap import prepare
    from zenagent.app.runtime.core import RuntimeOptions
    from zenagent.config import UserConfig
    from zenagent.project import project_dir

    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config",
        lambda *args, **kwargs: UserConfig(default_model="deepseek/deepseek-flash"),
    )
    prepared = await prepare(
        RuntimeOptions(
            root=app_env,
            profile=AgentProfile(mcp=False, skills=False, templates=False),
        ),
        stream_fn=text_stream("ok"),
        views=False,
    )
    try:
        await prepared.runtime.agent.prompt("hello")
        rows = RunLedger(project_dir(root=app_env) / "runs.jsonl").list(kind="coding")
        assert len(rows) == 1
        row = rows[0]
        assert row.status == "done"
        assert row.termination == "stop"
        assert row.agent_id == "main"
        assert row.session.endswith(".jsonl")
        assert row.turns == 1
        assert row.ended_at is not None
        assert row.duration_ms is not None
    finally:
        await prepared.runtime.close()


def test_reconcile_session_closes_only_its_open_runs(tmp_path):
    ledger = _ledger(tmp_path)
    open_a = ledger.start(kind="coding", session="/p/a.jsonl")
    done_a = ledger.start(kind="coding", session="/p/a.jsonl")
    ledger.finish(done_a, status="done", termination="stop")
    open_b = ledger.start(kind="coding", session="/p/b.jsonl")
    sessionless = ledger.start(kind="subagent")

    closed = ledger.reconcile_session("/p/a.jsonl")

    assert [row.id for row in closed] == [open_a.id]
    [row] = closed
    assert row.status == "interrupted"
    assert row.termination == "interrupted"
    assert row.ended_at is not None
    assert "previous agent process" in row.error
    rows = {item.id: item for item in ledger.load()}
    assert rows[done_a.id].status == "done"
    assert rows[open_b.id].status == "running"
    assert rows[sessionless.id].status == "running"


def test_reconcile_session_is_empty_without_a_session(tmp_path):
    ledger = _ledger(tmp_path)
    ledger.start(kind="subagent")
    assert ledger.reconcile_session("") == []


def test_reconcile_stale_skips_a_live_session(tmp_path):
    ledger = _ledger(tmp_path)
    live = ledger.start(kind="coding", session="/p/live.jsonl")
    dead = ledger.start(kind="coding", session="/p/dead.jsonl")
    sessionless = ledger.start(kind="subagent")

    closed = ledger.reconcile_stale(lambda session: session == "/p/live.jsonl")

    assert [row.id for row in closed] == [dead.id]
    rows = {item.id: item for item in ledger.load()}
    assert rows[live.id].status == "running"
    assert rows[dead.id].status == "interrupted"
    assert rows[sessionless.id].status == "running"


def test_a_failing_liveness_probe_never_closes_a_run(tmp_path):
    ledger = _ledger(tmp_path)
    run = ledger.start(kind="coding", session="/p/a.jsonl")

    def broken(_session):
        raise OSError("probe failed")

    assert ledger.reconcile_stale(broken) == []
    assert ledger.get(run.id).status == "running"


def test_attach_run_recorder_reconciles_crash_debris(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from zenagent.app.runtime.run_wiring import attach_run_recorder
    from zenagent.project import project_dir

    monkeypatch.setattr("zenagent.project.zenagent_home", lambda: tmp_path / "home")
    root = tmp_path / "project"
    session = tmp_path / "s.jsonl"
    ledger = RunLedger(project_dir(root=root) / "runs.jsonl")
    own = ledger.start(kind="coding", session=str(session))
    other = ledger.start(kind="swarm", session=str(tmp_path / "other.jsonl"))

    class _Agent:
        def subscribe(self, listener):
            self.listener = listener

    runtime = SimpleNamespace(
        root=root,
        agent=_Agent(),
        session=SimpleNamespace(path=session),
    )
    attach_run_recorder(runtime)

    rows = {row.id: row for row in ledger.load()}
    assert rows[own.id].status == "interrupted"
    assert rows[other.id].status == "interrupted"
    assert runtime.run_ledger.path == ledger.path


def test_sweep_failure_is_retryable(tmp_path, monkeypatch):
    """P2: a crashed sweep must not poison _SWEPT for the process lifetime.

    A long-lived host that swept once at startup never retried: crash debris
    from a later CLI process showed zombie running rows forever (audit P2).
    """
    from types import SimpleNamespace

    from zenagent.app.runtime import run_wiring
    from zenagent.app.runtime.run_wiring import attach_run_recorder

    monkeypatch.setattr("zenagent.project.zenagent_home", lambda: tmp_path / "home")
    run_wiring._SWEPT.clear()
    root = tmp_path / "project"
    session = tmp_path / "s.jsonl"

    class _Agent:
        def __init__(self):
            self.listeners = []

        def subscribe(self, listener):
            self.listeners.append(listener)

    calls = []
    real_stale = RunLedger.reconcile_stale

    def flaky(self, probe):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("transient")
        return real_stale(self, probe)

    monkeypatch.setattr(RunLedger, "reconcile_stale", flaky)

    first = SimpleNamespace(root=root, agent=_Agent(), session=SimpleNamespace(path=session))
    attach_run_recorder(first)
    second = SimpleNamespace(root=root, agent=_Agent(), session=SimpleNamespace(path=session))
    attach_run_recorder(second)
    assert len(calls) == 2  # the sweep ran again


def test_append_failure_counts_and_warns(tmp_path, monkeypatch):
    """P2: a failed ledger write must be visible, not a silent best-effort."""
    ledger = _ledger(tmp_path)

    def broken(path, line):
        raise OSError("disk full")

    monkeypatch.setattr("zenagent.app.sessions.runs.append_line", broken)
    ledger.start(kind="coding", session=str(tmp_path / "s.jsonl"))
    assert ledger.write_failures == 1
    assert any("write failed" in w for w in ledger.warnings)


def test_historical_orchestration_kinds_still_list(tmp_path):
    ledger = _ledger(tmp_path)
    for kind in ("swarm", "zen_router", "zen_worker"):
        record = ledger.start(kind=kind, agent_id="old", session="/p/s.jsonl", label=kind)
        ledger.finish(record, status="done", termination="stop", turns=1, cost=0.0)

    assert [row.kind for row in ledger.list(kind="swarm")] == ["swarm"]
    assert len(ledger.list()) == 3


async def test_relabel_rewrites_the_terminal_row(app_env, monkeypatch):
    """The owner of a run can re-label how it ended.

    `RunRecorder` only knows the kernel's termination vocabulary, where an
    unknown value becomes "done". A layer that knows better (the automation
    daemon: it aborted a run because the wall-clock budget ran out) restates the
    terminal row for the same run id.
    """
    from conftest import text_stream

    from zenagent.app.runtime.agent_profile import AgentProfile
    from zenagent.app.runtime.bootstrap import prepare
    from zenagent.app.runtime.core import RuntimeOptions
    from zenagent.app.runtime.run_wiring import RunRecorder
    from zenagent.config import UserConfig
    from zenagent.project import project_dir

    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config",
        lambda *args, **kwargs: UserConfig(default_model="deepseek/deepseek-flash"),
    )
    prepared = await prepare(
        RuntimeOptions(
            root=app_env,
            profile=AgentProfile(mcp=False, skills=False, templates=False),
        ),
        stream_fn=text_stream("ok"),
        views=False,
    )
    try:
        await prepared.runtime.agent.prompt("hello")
        ledger = RunLedger(project_dir(root=app_env) / "runs.jsonl")
        [row] = ledger.list(kind="coding")
        assert row.status == "done"

        recorder = RunRecorder(prepared.runtime)
        recorder.relabel(status="failed", termination="timeout", run_id=row.id)

        updated = ledger.get(row.id)
        assert (updated.status, updated.termination) == ("failed", "timeout")
        assert updated.ended_at is not None
        # The relabel corrected the row in place: still one row for this run.
        assert [r.id for r in ledger.load()] == [row.id]
    finally:
        await prepared.runtime.close()


def test_relabel_of_an_unknown_run_is_a_no_op(tmp_path):
    from types import SimpleNamespace

    from zenagent.app.runtime.run_wiring import RunRecorder

    runtime = SimpleNamespace(
        root=tmp_path,
        session=SimpleNamespace(path=tmp_path / "s.jsonl"),
        agent=SimpleNamespace(),
        run_ledger=RunLedger(tmp_path / "runs.jsonl"),
        current_run_id=None,
    )
    RunRecorder(runtime).relabel(status="failed", run_id="r_nope")


async def test_relabel_preserves_cost_and_turns(app_env, monkeypatch):
    """A corrective row must not discard what the recorder already measured.

    The runaway rounds are exactly the ones relabelled, so zeroing their cost
    would make the expensive case look free — the spec's anti-goal.
    """
    from conftest import text_stream

    from zenagent.app.runtime.agent_profile import AgentProfile
    from zenagent.app.runtime.bootstrap import prepare
    from zenagent.app.runtime.core import RuntimeOptions
    from zenagent.app.runtime.run_wiring import RunRecorder
    from zenagent.config import UserConfig
    from zenagent.project import project_dir

    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config",
        lambda *args, **kwargs: UserConfig(default_model="deepseek/deepseek-flash"),
    )
    prepared = await prepare(
        RuntimeOptions(
            root=app_env,
            profile=AgentProfile(mcp=False, skills=False, templates=False),
        ),
        stream_fn=text_stream("ok"),
        views=False,
    )
    try:
        await prepared.runtime.agent.prompt("hello")
        ledger = RunLedger(project_dir(root=app_env) / "runs.jsonl")
        [row] = ledger.list(kind="coding")
        ledger.finish(row, status="done", termination="stop", turns=7, cost=1.5)
        assert ledger.get(row.id).turns == 7

        RunRecorder(prepared.runtime).relabel(
            status="failed", termination="timeout", run_id=row.id
        )

        updated = ledger.get(row.id)
        assert (updated.status, updated.termination) == ("failed", "timeout")
        assert updated.cost == 1.5            # not zeroed
        assert updated.turns == 7             # not dropped
    finally:
        await prepared.runtime.close()


async def test_relabel_preserves_the_error_message(app_env, monkeypatch):
    """A corrective relabel must not erase why the run failed.

    The runner restates a failed round as `failed/<termination>` without
    carrying an error string; the recorder had already written the provider's
    message, and losing it leaves the ledger silent about the cause.
    """
    from conftest import text_stream

    from zenagent.app.runtime.agent_profile import AgentProfile
    from zenagent.app.runtime.bootstrap import prepare
    from zenagent.app.runtime.core import RuntimeOptions
    from zenagent.app.runtime.run_wiring import RunRecorder
    from zenagent.config import UserConfig
    from zenagent.project import project_dir

    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config",
        lambda *args, **kwargs: UserConfig(default_model="deepseek/deepseek-flash"),
    )
    prepared = await prepare(
        RuntimeOptions(
            root=app_env,
            profile=AgentProfile(mcp=False, skills=False, templates=False),
        ),
        stream_fn=text_stream("ok"),
        views=False,
    )
    try:
        await prepared.runtime.agent.prompt("hello")
        ledger = RunLedger(project_dir(root=app_env) / "runs.jsonl")
        [row] = ledger.list(kind="coding")
        ledger.finish(
            row, status="failed", termination="error", error="HTTPStatusError: 401"
        )

        RunRecorder(prepared.runtime).relabel(
            status="failed", termination="error", run_id=row.id
        )

        assert ledger.get(row.id).error == "HTTPStatusError: 401"
    finally:
        await prepared.runtime.close()
