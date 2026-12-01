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

``run_headless`` is the CLI-side round: it *does* build a Runtime (one per
run, closed at the end) and appends the terminal row itself. When this
process also runs a scheduler (the desktop backend), ``set_live_runner``
redirects the ask to it instead — the CLI's ``run`` and the agent tools both
go through :func:`dispatch_run`, so a round started on the desktop is
visible there instead of racing it in a second Runtime.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path

from zenagent.agent.session import set_session_title, unique_session_path
from zenagent.agent.subagents import trash_task_dir
from zenagent.app.automation_store import (
    RunLog,
    RunRecord,
    Task,
    TaskStore,
    new_run_id,
)
from zenagent.app.records import automation_start, session_origin
from zenagent.app.run_wiring import terminal_error, update_run_scope
from zenagent.app.runs import status_for_termination

__all__ = [
    "RunSetupError",
    "classify_outcome",
    "dispatch_run",
    "live_runner",
    "prepare_run_session",
    "run_headless",
    "set_live_runner",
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
                row for row in ledger.load() if getattr(row, "kind", "") == "automation"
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


# -- the headless round ------------------------------------------------------


#: Import seam for tests (they drive the real bootstrap off a fake stream).
async def _prepare_headless(options):
    # ``views=True``: a round is *driven* — it submits through a ChatController
    # and waits on its idle edge — so the frontend stack is a dependency, not
    # GUI decoration. ``views=False`` returns a frontend with ``chat=None`` and
    # the round dies on its first line.
    from zenagent.app.bootstrap import prepare

    return await prepare(options, assume_yes=True)


#: How long an abort may take to land before the idle wait is cut (same
#: contract as the in-host settle).
_HEADLESS_GRACE_S = 60.0


async def run_headless(
    task: Task,
    *,
    trigger: str = "manual",
    now: float | None = None,
    timeout_s: float | None = None,
) -> RunRecord:
    """One round in THIS process: fresh session, wrapped prompt, one row.

    The desktop scheduler is not involved; the shared store and the same
    locks are, so a slot cannot be run twice across processes.
    """
    moment = time.time() if now is None else float(now)
    session = prepare_run_session(task, task.run_count + 1, moment)
    run_id = new_run_id()
    row = RunRecord(
        run_id=run_id,
        task_id=task.id,
        title=task.title,
        project=task.project,
        session=str(session),
        run_number=task.run_count + 1,
        trigger=trigger,
        missed=0,
        anchor=int(moment),
        started_at=int(moment),
        status="running",
    )
    # Persist the round BEFORE it starts: while this row is on disk a desktop
    # scheduler sees the task as in-flight (no double run across processes),
    # and a crash here leaves a `running` line the next startup rewinds to
    # `interrupted` — anchor back to `anchor`, slot caught up (spec §7.4).
    log = RunLog()
    log.append(row)
    TaskStore().update(task.id, run_count=row.run_number, anchor_at=int(moment))

    from zenagent.app.runtime import RuntimeOptions

    options = RuntimeOptions(
        root=Path(task.project),
        model_id=task.model or None,
        thinking=task.thinking,
        read_only=task.permission == "read-only",
        mode="auto",
        resume=str(session),  # run on the session this round prepared
    )
    prepared = await _prepare_headless(options)
    runtime = prepared.runtime
    runtime.auto_titler = None  # the session is already titled
    update_run_scope(runtime, kind="automation", label=task.title)
    try:
        runtime.session.append_meta(
            automation_start(
                task_id=task.id,
                title=task.title,
                run_id=run_id,
                run_number=task.run_count + 1,
                at=int(moment),
            )
        )
    except Exception:  # noqa: BLE001, S110 - a lost mark must not cost the round
        pass

    chat = prepared.chat
    if chat is None:  # a prepare seam that asked for a view-less frontend
        raise RunSetupError(
            "an automation round drives a ChatController; "
            "the bootstrap returned none"
        )
    await chat.submit(wrap_prompt(task, task.run_count + 1, moment))
    idle = asyncio.create_task(chat.wait_for_idle())
    budget = timeout_s if timeout_s is not None else task.timeout_minutes * 60
    watchdog = asyncio.create_task(_sleep_then_abort(chat, budget))
    timed_out = False
    try:
        done, _pending = await asyncio.wait(
            {idle, watchdog}, return_when=asyncio.FIRST_COMPLETED
        )
        if watchdog in done and idle not in done:
            timed_out = True
            chat.abort()
            try:
                await asyncio.wait_for(asyncio.shield(idle), timeout=_HEADLESS_GRACE_S)
            except TimeoutError:
                idle.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await idle
            except asyncio.CancelledError:
                raise
        else:
            idle.result()
    finally:
        watchdog.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watchdog
        if idle.done() is False:
            idle.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await idle

    outcome = classify_outcome(
        runtime, chat, stopped=False, timed_out=timed_out, now=time.time()
    )
    row = replace(
        row,
        status=outcome["status"],
        termination=outcome["termination"],
        error=outcome["error"],
        summary=outcome["summary"],
        cost=outcome["cost"],
        ended_at=outcome["ended_at"],
        duration_ms=outcome["duration_ms"],
    )
    log.append(row)  # same run_id: the terminal line supersedes `running`
    with contextlib.suppress(Exception):
        await runtime.close()
    return row


async def _sleep_then_abort(chat, seconds: float) -> None:
    await asyncio.sleep(seconds)
    chat.abort()


# -- the live-runner handoff ---------------------------------------------------

#: Set by the desktop backend's ``attach``: rounds go to the in-host
#: scheduler (visible live in the UI) instead of a second headless Runtime.
_live_runner: Callable[[Task], Awaitable[RunRecord | None]] | None = None


def set_live_runner(hook: Callable[[Task], Awaitable[RunRecord | None]] | None) -> None:
    global _live_runner
    _live_runner = hook


def live_runner() -> Callable[[Task], Awaitable[RunRecord | None]] | None:
    return _live_runner


async def dispatch_run(task: Task) -> RunRecord:
    """Run this task now: the live runner when one is attached, else headless.

    A hook that answers ``None`` took the ask (the scheduler queued it behind
    a busy host) and has no finished row yet; the caller reports the ask as
    accepted rather than running a second, racing round of its own.
    """
    hook = _live_runner
    if hook is not None:
        row = await hook(task)
        if row is None:
            return replace(
                _empty_row(task),
                status="running",
                started_at=int(time.time()),
            )
        return row
    return await run_headless(task)


def _empty_row(task: Task) -> RunRecord:
    """The placeholder skeleton for an ask the live runner only queued."""
    return RunRecord(
        run_id="",
        task_id=task.id,
        title=task.title,
        project=task.project,
        session="",
        run_number=task.run_count + 1,
        trigger="manual",
        missed=0,
        anchor=0,
        started_at=0,
        status="running",
    )


def trash_run_sessions(task_id: str) -> list[str]:
    """Move this task's unclaimed run sessions to their `.trash`.

    The one deletion rule, shared by the rpc delete op, the CLI ``rm`` and
    the agent tool: sessions nobody ever spoke in are logs and go to trash
    (same destination as ``SessionsStore.delete``); sessions the user
    claimed are conversations and stay. Returns the trashed file names.
    """
    trashed: list[str] = []
    for row in RunLog().history(task_id):
        path = Path(row.session)
        if not path.name or not path.exists():
            continue
        if session_origin(path) != "automation":
            continue  # claimed: it is a conversation now
        trash = path.parent / ".trash"
        trash.mkdir(parents=True, exist_ok=True)
        destination = trash / path.name
        if destination.exists():
            destination = trash / f"{path.stem}-{time.strftime('%H%M%S')}.jsonl"
        try:
            path.replace(destination)
            trash_task_dir(path, trash)
            trashed.append(destination.name)
        except OSError:
            continue  # a session we cannot move survives, visibly
    return trashed
