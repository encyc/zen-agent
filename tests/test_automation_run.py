"""The shared run machinery: session prep, prompt wrap, outcome classification."""

import time

import pytest

from zenagent.app.automation_run import (
    RunSetupError,
    classify_outcome,
    prepare_run_session,
    wrap_prompt,
)
from zenagent.app.automation_schedule import Schedule
from zenagent.app.automation_store import Task, new_task_id


def _task(tmp_path, **changes):
    fields: dict = {
        "id": new_task_id(),
        "title": "日报",
        "prompt": "跑脚本",
        "project": str(tmp_path / "proj"),
        "schedule": Schedule.parse("daily 08:30"),
    }
    fields.update(changes)
    return Task(**fields)


def test_prepare_run_session_creates_and_titles(tmp_path):
    (tmp_path / "proj").mkdir()
    task = _task(tmp_path)
    now = time.mktime((2026, 11, 28, 8, 30, 0, 0, 0, -1))
    path = prepare_run_session(task, 3, now)
    assert path.exists()
    assert path.parent.is_dir()
    from zenagent.agent.session import session_title

    assert session_title(path) == "日报 · 第 3 次"
    # A second call mints a different name.
    other = prepare_run_session(task, 4, now)
    assert other != path


def test_prepare_run_session_refuses_a_missing_project(tmp_path):
    task = _task(tmp_path)  # proj never created
    with pytest.raises(RunSetupError) as excinfo:
        prepare_run_session(task, 1, 0.0)
    assert "project directory" in excinfo.value.error


def test_wrap_prompt_keeps_the_instruction_verbatim(tmp_path):
    task = _task(tmp_path, prompt="原始指令 XYZ")
    text = wrap_prompt(task, 2, time.mktime((2026, 11, 28, 8, 30, 0, 0, 0, -1)))
    assert text.startswith("[automation] 日报 · 第 2 次 ·")
    assert "原始指令 XYZ" in text.split("\n\n")[-1]
    assert task.prompt in text


class _FakeAgent:
    termination = "stop"

    def __init__(self, messages=None):
        self.messages = messages or []


class _FakeRuntime:
    def __init__(self, termination="stop", messages=None):
        self.agent = _FakeAgent(messages)
        self.agent.termination = termination
        self.run_ledger = None


class _FakeChat:
    def last_assistant_text(self) -> str:
        return "一切正常；无异常。"


def test_classify_outcome_done_with_summary():
    runtime = _FakeRuntime("stop")
    chat = _FakeChat()
    outcome = classify_outcome(runtime, chat, stopped=False, timed_out=False, now=2000.0)
    assert outcome["status"] == "done"
    assert outcome["summary"] == "一切正常；无异常。"
    assert outcome["ended_at"] == 2000


def test_classify_outcome_stopped_and_timeout():
    stopped = classify_outcome(_FakeRuntime("aborted"), _FakeChat(), stopped=True, timed_out=False, now=2000.0)
    assert stopped["status"] == "stopped"
    timeout = classify_outcome(_FakeRuntime("stop"), _FakeChat(), stopped=False, timed_out=True, now=2000.0)
    assert timeout["status"] == "timeout"
    # A user abort without our stop flag still reads as stopped.
    aborted = classify_outcome(_FakeRuntime("aborted"), _FakeChat(), stopped=False, timed_out=False, now=2000.0)
    assert aborted["status"] == "stopped"


def test_classify_outcome_error_carries_the_reason():
    from zenagent.types import AssistantMessage, TextContent, Usage

    msg = AssistantMessage(
        content=[TextContent(text="")],
        provider="p",
        model="m",
        usage=Usage(),
        stop_reason="error",
        timestamp=0,
        error_message="connection refused",
    )
    runtime = _FakeRuntime("error", messages=[msg])
    outcome = classify_outcome(runtime, _FakeChat(), stopped=False, timed_out=False, now=2000.0)
    assert outcome["status"] == "failed"
    assert outcome["error"] == "connection refused"
    assert outcome["summary"] is None


def test_classify_outcome_cost_from_the_ledger(tmp_path):
    from types import SimpleNamespace

    row = SimpleNamespace(kind="automation", label="日报", cost=0.042, duration_ms=2500)
    runtime = _FakeRuntime("stop")
    runtime.run_ledger = SimpleNamespace(load=lambda: [row])
    outcome = classify_outcome(runtime, _FakeChat(), stopped=False, timed_out=False, now=2000.0)
    assert outcome["cost"] == 0.042
    assert outcome["duration_ms"] == 2500
