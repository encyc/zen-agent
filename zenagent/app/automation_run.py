"""The shared machinery of one automation round: session, prompt, outcome.

Everything here lives in ``app/`` so the in-host executor (``cli/rpc``) and a
headless CLI run share one implementation without ``app/`` importing
``cli/``. Nothing here builds a Runtime or reads the clock: callers pass
``now``, and the Runtime belongs to the caller.

A round is a *new session every time* (spec: one session per run). The file
is materialized up front — the panel's "open this run" and the host's resume
both need a real file — and titled ``<任务标题> · 第 N 次``. The auto-titler
is switched off by the caller: the title is already set and a second LLM
call for the same fact is waste.
"""

from __future__ import annotations

import time
from pathlib import Path

from zenagent.agent.session import session_title, set_session_title, unique_session_path
from zenagent.app.automation_store import Task
from zenagent.app.run_wiring import terminal_error
from zenagent.app.runs import status_for_termination

__all__ = [
    "RunSetupError",
    "classify_outcome",
    "prepare_run_session",
    "wrap_prompt",
]


class RunSetupError(Exception):
    """The round cannot even start (no project, unwritable directory, bad model)."""

    def __init__(self, error: str) -> None:
        super().__init__(error)
        self.error = error


def prepare_run_session(task: Task, run_number: int, now: float) -> Path:
    """Mint, materialize and title this round's session file.

    The file exists before the round runs: the runner resumes onto it and a
    missing file would be silently replaced by the runtime (runtime.py
    treats a missing resume target as a warning and starts fresh).
    """
    root = Path(task.project)
    if not root.is_dir():
        raise RunSetupError(f"project directory does not exist: {root}")
    try:
        path = unique_session_path(root=root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    except OSError as exc:
        raise RunSetupError(f"cannot create the run session: {exc}") from exc
    try:
        set_session_title(path, f"{task.title} · 第 {run_number} 次")
    except (OSError, ValueError):
        pass  # a missing title must not cost the round
    return path


def wrap_prompt(task: Task, run_number: int, now: float) -> str:
    """The user's prompt, prefixed with the fact that nobody is watching.

    The original instruction is appended verbatim: this wrapper adds
    context, never rewrites what the user asked for.
    """
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
    return (
        f"[automation] {task.title} · 第 {run_number} 次 · {stamp}\n"
        "\n"
        "这个会话由自动化任务启动。现在没有人在看，也没有人能回答你的提问（ask 会直接\n"
        '返回"没有交互界面"）。做完把结论写成一段可以直接读的汇报：先一句话结论，再列\n'
        "异常（按严重程度排序）；没有异常也要用一句话说明。\n"
        "\n"
        f"{task.prompt}\n"
    )


def classify_outcome(
    runtime, chat, *, stopped: bool, timed_out: bool, now: float
) -> dict:
    """The terminal fields of a run row, from how the agent actually ended.

    ``stopped`` and ``timed_out`` are facts the *harness* knows (who pressed
    the button, whose watchdog fired); everything else comes from the
    kernel's termination vocabulary. Cost and duration ride on the ledger
    row the RunRecorder already wrote for this run.
    """
    if stopped:
        status = "stopped"
    elif timed_out:
        status = "timeout"
    else:
        mapped = status_for_termination(runtime.agent.termination)
        status = "stopped" if mapped == "aborted" else mapped

    error = terminal_error(runtime.agent.messages)
    summary = None
    if status == "done":
        try:
            summary = (chat.last_assistant_text() or "")[:500] or None
        except Exception:  # noqa: BLE001 - a summary must never fail a settled round
            summary = None

    cost, duration_ms = 0.0, None
    ledger = getattr(runtime, "run_ledger", None)
    if ledger is not None:
        try:
            rows = [
                row
                for row in ledger.load()
                if getattr(row, "kind", "") == "automation"
            ]
        except Exception:  # noqa: BLE001 - observability, not control flow
            rows = []
        if rows:
            cost = float(rows[-1].cost or 0.0)
            duration_ms = rows[-1].duration_ms
    return {
        "status": status,
        "termination": runtime.agent.termination,
        "error": error,
        "summary": summary,
        "cost": cost,
        "ended_at": int(now),
        "duration_ms": duration_ms,
    }


#: Kept import so linters do not drop the re-export used by tests.
_ = session_title
