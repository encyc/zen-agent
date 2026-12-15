"""Automation origin marks: start/claim records and their readers."""

import json

from zenagent.agent.session import Session
from zenagent.app.sessions import records


def _write_session(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines), encoding="utf-8")


def _start():
    return records.automation_start(task_id="a_1", title="日报", run_id="r_1", run_number=1, at=1000)


def test_origin_is_automation_until_claimed(tmp_path):
    start = _start()
    # start only → automation
    assert records.automation_origin([start]) == "automation"
    # no automation record → plain
    assert records.automation_origin([]) == ""
    assert records.automation_origin([{"type": "compaction"}]) == ""
    # claim after start → claimed (no longer an automation session)
    assert records.automation_origin([start, records.automation_claim(at=2000)]) == ""
    # start *after* a claim is still claimed (order matters, not presence)
    assert records.automation_origin([records.automation_claim(at=1000), _start()]) == ""


def test_is_automation_matches_only_the_automation_type():
    assert records.is_automation(_start())
    assert records.is_automation(records.automation_claim(at=1))
    assert not records.is_automation({"type": "branch"})


def test_session_origin_reads_a_file(tmp_path):
    path = tmp_path / "s.jsonl"
    _write_session(path, [{"type": "message", "role": "user"}])
    assert records.session_origin(path) == ""
    _write_session(path, [_start()])
    assert records.session_origin(path) == "automation"
    _write_session(path, [_start(), records.automation_claim(at=2000)])
    assert records.session_origin(path) == ""
    # A file that cannot be parsed is not an automation session.
    path.write_text("garbage\n", encoding="utf-8")
    assert records.session_origin(path) == ""
    assert not path.exists() or records.session_origin(tmp_path / "missing.jsonl") == ""


def test_claiming_appends_once(tmp_path):
    path = tmp_path / "run.jsonl"
    _write_session(path, [_start()])
    session = records.open_session(path)
    try:
        assert records.claim_if_automation(session) is True
        # The second call sees the claim already present.
        assert records.claim_if_automation(session) is False
        kinds = [json.loads(line)["kind"] for line in path.read_text(encoding="utf-8").splitlines()]
        assert kinds == ["start", "claim"]
    finally:
        import contextlib

        with contextlib.suppress(Exception):
            pass


def test_a_plain_session_is_never_claimed(tmp_path):
    path = tmp_path / "plain.jsonl"
    _write_session(path, [{"type": "message", "role": "user"}])
    session = records.open_session(path)
    assert records.claim_if_automation(session) is False


def test_the_run_session_reports_its_origin(tmp_path):
    """The runtime session an automation opened reads as automation."""
    path = tmp_path / "run2.jsonl"
    _write_session(path, [_start()])
    session = records.open_session(path)
    assert session.path == path
    assert records.session_origin(session.path) == "automation"


def test_a_listing_carries_origin(tmp_path, monkeypatch):
    """list_sessions → SessionEntry.as_wire() exposes the origin."""
    from zenagent import project as project_module
    from zenagent.app.sessions.manager import (
        SessionEntry,
        SessionManager,
        _cached_origin,
    )

    sessions_dir = tmp_path / "sessions"
    run_path = sessions_dir / "run.jsonl"
    plain_path = sessions_dir / "plain.jsonl"
    _write_session(run_path, [_start()])
    _write_session(plain_path, [{"type": "message", "role": "user"}])

    # Point the discovery helpers at this tmp sessions dir: `scope="all"`
    # merges every known project plus the legacy dir.
    monkeypatch.setattr(
        "zenagent.agent.session.sessions_dir", lambda *, root=None: sessions_dir
    )
    monkeypatch.setattr(
        "zenagent.agent.session.all_session_dirs", lambda: [sessions_dir]
    )

    entries = [
        SessionEntry(path=run_path, updated_at=1, messages=1, size=1, origin="automation"),
        SessionEntry(path=plain_path, updated_at=1, messages=1, size=1),
    ]
    assert [entry.as_wire()["origin"] for entry in entries] == ["automation", ""]
    assert _cached_origin(run_path) == "automation"
    assert _cached_origin(tmp_path / "missing.jsonl") == ""

    monkeypatch.setattr(
        project_module, "project_root_for_sessions_dir", lambda directory: str(tmp_path)
    )
    fake_runtime = type("R", (), {})()
    fake_runtime.root = str(tmp_path)
    fake_runtime.session = Session(path=plain_path, cwd=str(tmp_path))
    manager = SessionManager(fake_runtime)
    rows = manager.entries(scope="all", limit=None)
    wired = {entry.path.name: entry.as_wire()["origin"] for entry in rows}
    assert wired.get("run.jsonl") == "automation"
    assert wired.get("plain.jsonl") == ""
