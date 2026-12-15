"""Run one automation round on a private slot of the in-process host.

``begin`` takes the slot, flips it unattended, marks the session and starts
the run; ``settle`` waits (with a watchdog), classifies the outcome, restores
the slot to a normal interactive one and gives it back (drop, park warm, or
leave — the user may have claimed it). Rows are *not* persisted here: the
scheduler owns ``runs.jsonl`` and the task store, and the CLI's headless run
records its own row.

The watchdog is cooperative by contract: ``chat.abort()`` is the
protocol-level stop; wrapping ``wait_for_idle()`` in ``asyncio.wait_for``
would cancel the run task itself and wedge the controller with ``busy`` stuck
true — the exact bug the v1 runner's comments warn about.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from zenagent.app.automation.run import (
    RunSetupError,
    classify_outcome,
    prepare_run_session,
    wrap_prompt,
)
from zenagent.app.models import apply_model_switch
from zenagent.app.runtime.run_wiring import update_run_scope
from zenagent.app.sessions.records import automation_start
from zenagent.automations.store import RunRecord, Task, TaskStore, new_run_id
from zenagent.cli.rpc.slot import RuntimeSlot
from zenagent.cli.rpc.slot_pool import (
    WARM_S,
    release_private_slot,
    spawn_private_slot,
    take_warm_slot,
)
from zenagent.subagent.registry import KILL_GRACE_S, get_subagent_manager

#: Re-exported under one name for ``warm_window`` and its tests.
WARM_WINDOW_S = WARM_S

__all__ = [
    "LiveRun",
    "begin",
    "request_stop",
    "settle",
    "warm_window",
]


@dataclass
class LiveRun:
    """A round that has been started and is not settled yet.

    ``watchdog`` is armed by :func:`settle` (which owns the timeout);
    ``None`` until then.
    """

    row: RunRecord
    slot: RuntimeSlot
    idle: asyncio.Task
    watchdog: asyncio.Task | None
    stop: asyncio.Event


async def begin(
    host,
    task: Task,
    *,
    trigger: str,
    missed: int,
    anchor: int,
    now: float,
    store: TaskStore | None = None,
) -> LiveRun:
    """Start one round: session, slot, unattended switch, prompt.

    Raises ``RunSetupError`` when the project or the session cannot be
    prepared or the task's model cannot be resolved.
    """
    session = await asyncio.to_thread(prepare_run_session, task, task.run_count + 1, now)

    slot = take_warm_slot(host, Path(task.project))
    if slot is not None:
        await slot.runtime.switch_session(session)
    else:
        slot = await spawn_private_slot(host, Path(task.project), session)

    slot.set_unattended(True)
    runtime = slot.runtime
    runtime.auto_titler = None  # the session is already titled

    row = RunRecord(
        run_id=new_run_id(),
        task_id=task.id,
        title=task.title,
        project=task.project,
        session=str(session),
        run_number=task.run_count + 1,
        trigger=trigger,
        missed=missed,
        anchor=anchor,
        started_at=int(now),
        status="running",
    )
    try:
        runtime.session.append_meta(
            automation_start(
                task_id=task.id,
                title=task.title,
                run_id=row.run_id,
                run_number=row.run_number,
                at=int(now),
            )
        )
    except Exception:  # noqa: BLE001, S110 - a lost mark must not cost the round
        pass

    if task.model:
        switched = apply_model_switch(
            runtime.agent, runtime.catalog, runtime.guard, task.model
        )
        if not switched.ok:
            await release_private_slot(host, slot)
            raise RunSetupError(f"model {task.model}: {switched.reason}")
        runtime.model = runtime.agent.model
    runtime.set_mode("auto")
    gate = getattr(runtime, "gate", None)
    if gate is not None:
        gate_target = getattr(gate, "gate", gate)
        gate_target.read_only = task.permission == "read-only"
    runtime.agent.thinking = None if task.thinking in (None, "off") else task.thinking
    update_run_scope(runtime, kind="automation", label=task.title)

    if store is not None:
        await asyncio.to_thread(
            store.update, task.id, run_count=row.run_number, anchor_at=int(now)
        )

    chat = slot.chat
    await chat.submit(wrap_prompt(task, row.run_number, now))
    idle = asyncio.create_task(chat.wait_for_idle())
    stop = asyncio.Event()
    return LiveRun(row=row, slot=slot, idle=idle, watchdog=None, stop=stop)


async def _cancel_owner_subagents(
    runtime,
    *,
    settle_grace_s: float,
) -> None:
    """Cancel any remaining owner-scoped in-flight subagents."""
    agent = getattr(runtime, "agent", None)
    wake_owner = getattr(agent, "_wake_owner", None)
    if wake_owner is None:
        return
    owner_id = wake_owner()
    manager = get_subagent_manager()
    if manager.has_running(owner_id):
        await manager.cancel_for_owner(
            owner_id, grace_s=min(settle_grace_s, KILL_GRACE_S)
        )


async def _drain_owner_subagents(
    runtime,
    chat,
    *,
    deadline: float,
    stop: asyncio.Event,
    settle_grace_s: float,
    stopped: bool,
    timed_out: bool,
) -> tuple[bool, bool]:
    """Wait for or cancel owner-scoped in-flight subagents before slot restore."""
    agent = getattr(runtime, "agent", None)
    wake_owner = getattr(agent, "_wake_owner", None)
    if wake_owner is None:
        return stopped, timed_out
    owner_id = wake_owner()
    manager = get_subagent_manager()
    grace = min(settle_grace_s, KILL_GRACE_S)

    if not stopped and not timed_out:
        while manager.has_running(owner_id) or chat.busy:
            if stop.is_set():
                stopped = True
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            if manager.has_running(owner_id):
                changed = asyncio.Event()

                def _on_finish(_run: object, ev: asyncio.Event = changed) -> None:
                    ev.set()

                remove = manager.add_finish_hook(_on_finish)
                wait_done = asyncio.create_task(changed.wait())
                wait_stop = asyncio.create_task(stop.wait())
                try:
                    await asyncio.wait(
                        {wait_done, wait_stop},
                        timeout=remaining,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    remove()
                    for task in (wait_done, wait_stop):
                        if not task.done():
                            task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await task
                # Let any finish-hook wakeup schedule before checking chat.busy.
                await asyncio.sleep(0)
            elif chat.busy:
                wait_idle = asyncio.create_task(chat.wait_for_idle())
                wait_stop = asyncio.create_task(stop.wait())
                try:
                    await asyncio.wait(
                        {wait_idle, wait_stop},
                        timeout=remaining,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    for task in (wait_idle, wait_stop):
                        if not task.done():
                            task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await task

    if (stopped or timed_out) and manager.has_running(owner_id):
        await manager.cancel_for_owner(owner_id, grace_s=grace)
    if (stopped or timed_out) and chat.busy:
        chat.abort()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(chat.wait_for_idle(), timeout=settle_grace_s)
    return stopped, timed_out


async def settle(
    host,
    live: LiveRun,
    *,
    timeout_s: float,
    keep_warm_s: float,
    now: Callable[[], float],
    settle_grace_s: float = 60.0,
) -> RunRecord:
    """Wait the round out, classify it, restore the slot; returns the row.

    Does not persist: the scheduler (or the headless runner) appends the
    terminal row where it can also advance the task's counters atomically.
    """
    chat = live.slot.chat
    runtime = live.slot.runtime
    deadline = time.monotonic() + timeout_s
    watchdog = asyncio.create_task(_sleep_then_abort(chat, timeout_s))
    stop_task = asyncio.create_task(live.stop.wait())
    drained = False
    try:
        done, _pending = await asyncio.wait(
            {live.idle, watchdog, stop_task}, return_when=asyncio.FIRST_COMPLETED
        )
        stopped = live.stop.is_set()
        timed_out = watchdog in done and live.idle not in done
        if stopped or timed_out:
            chat.abort()
            # Give the abort time to land, but never forever: a tool that
            # ignores the token would otherwise park the scheduler here.
            try:
                await asyncio.wait_for(
                    asyncio.shield(live.idle), timeout=settle_grace_s
                )
            except TimeoutError:
                live.idle.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await live.idle
            except asyncio.CancelledError:
                raise
        else:
            live.idle.result()  # surface a run that raised

        stopped, timed_out = await _drain_owner_subagents(
            runtime,
            chat,
            deadline=deadline,
            stop=live.stop,
            settle_grace_s=settle_grace_s,
            stopped=stopped,
            timed_out=timed_out,
        )
        drained = True

        outcome = classify_outcome(
            runtime,
            chat,
            stopped=stopped,
            timed_out=timed_out,
            now=now(),
        )
    finally:
        if not drained:
            with contextlib.suppress(Exception):
                await _cancel_owner_subagents(
                    runtime, settle_grace_s=settle_grace_s
                )
        watchdog.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watchdog
        stop_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await stop_task

    # The slot goes back to being an ordinary one *before* it is released:
    # the user may open the session next and must find a normal, interactive
    # conversation there. The unattended-off runs last so a failure partway
    # through the restore can never leave the slot's hooks detached.
    try:
        live.slot.reset_settings(host._options)
        await release_private_slot(host, live.slot, keep_warm_s=keep_warm_s)
    finally:
        live.slot.set_unattended(False)

    return replace(
        live.row,
        status=outcome["status"],
        termination=outcome["termination"],
        error=outcome["error"],
        summary=outcome["summary"],
        cost=outcome["cost"],
        ended_at=outcome["ended_at"],
        duration_ms=outcome["duration_ms"],
    )


def request_stop(live: LiveRun) -> None:
    """Ask the round to stop; ``settle`` observes the flag and aborts."""
    live.stop.set()


def warm_window(tasks: list[Task], project: str, now: float) -> float:
    """``WARM_S`` when this project has an active task due within it, else 0.

    Anchors alone (no run history) — good enough for the parking decision,
    which is an optimization, not a correctness question.
    """
    deadline = now + WARM_WINDOW_S
    for task in tasks:
        if task.status != "active" or task.project != project:
            continue
        slot = task.schedule.next_slot(float(task.anchor_at))
        if slot is not None and now <= slot <= deadline:
            return WARM_WINDOW_S
    return 0.0


async def _sleep_then_abort(chat, seconds: float) -> None:
    await asyncio.sleep(seconds)
    chat.abort()
