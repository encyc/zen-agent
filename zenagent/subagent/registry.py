"""First-class subagent registry: ``sub_N`` runs, lifecycle, steer, wait, and kill."""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import time
from collections import deque
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from itertools import count
from typing import Any

from zenagent.agent.active_run import current_id
from zenagent.agent.background_result import (
    BackgroundResultItem,
    BackgroundResultSource,
    register_source,
)

__all__ = [
    "KILL_GRACE_S",
    "SUBAGENT_RUN_RETENTION",
    "SubagentManager",
    "SubagentRun",
    "UnknownSubagentError",
    "close_subagent_manager",
    "envelope_text",
    "get_subagent_manager",
]

KILL_GRACE_S = 5.0
SUBAGENT_RUN_RETENTION = 64

_STOP_NOTES = {
    "idle_timeout": (
        "the child made no progress for its idle timeout after {turns}; "
        "resume with {resume_hint} or narrow the task."
    ),
    "timeout_wind_down": (
        "the child wound down at its time budget after {turns}; "
        "resume with {resume_hint} if more work remains."
    ),
    "timeout": (
        "the child stopped at its timeout budget after {turns}; "
        "resume with {resume_hint} or narrow the task."
    ),
    "killed": (
        "the parent killed the child after {turns}; what it had produced "
        "is above. Resume with {resume_hint} if you still need it."
    ),
}
_DEFAULT_STOP_NOTE = "the child stopped early ({reason}) after {turns}."


def _turns_label(turns: int) -> str:
    return f"{turns} turn" if turns == 1 else f"{turns} turns"


def envelope_text(
    name: str,
    status: str,
    duration_ms: int,
    cost: float,
    tokens: int,
    output: str,
    error: str,
    *,
    subagent_id: str = "",
    call_id: str = "",
    reason: str = "",
    turns: int = 0,
) -> str:
    """Render a subagent's terminal envelope as a bounded ``<subagent-result>``."""
    body = (output or error or "(no output)").replace(
        "</subagent-result>", "&lt;/subagent-result&gt;"
    )
    if reason:
        template = _STOP_NOTES.get(reason, _DEFAULT_STOP_NOTE)
        resume_ref = subagent_id or call_id
        resume_hint = (
            f'subagent(resume="{resume_ref}", ...)'
            if resume_ref
            else "subagent(...)"
        )
        note = template.format(
            reason=reason,
            turns=_turns_label(turns),
            resume_hint=resume_hint,
        )
        body += f"\n\n(partial output: {note})"

    attr_parts: list[str] = []
    if subagent_id:
        attr_parts.append(f'id="{subagent_id}"')
    if call_id:
        attr_parts.append(f'call_id="{call_id}"')
    attr_parts.append(f'name="{name}"')
    attr_parts.append(f'status="{status}"')
    if reason:
        attr_parts.append(f'reason="{reason}" turns="{turns}"')
    attr_parts.append(
        f'duration_ms="{duration_ms}" cost="${cost:.6f}" tokens="{tokens}"'
    )
    return f"<subagent-result {' '.join(attr_parts)}>\n{body}\n</subagent-result>"


class UnknownSubagentError(KeyError):
    """A lookup, wait, steer, or kill named an unknown subagent reference."""

    def __init__(self, subagent_id: str, known: list[str]) -> None:
        super().__init__(subagent_id)
        self.subagent_id = subagent_id
        self.known = known

    def __str__(self) -> str:
        return f"unknown subagent id {self.subagent_id!r}"


@dataclass
class SubagentRun:
    """One subagent dispatch (sync or async) tracked by ``SubagentManager``."""

    subagent_id: str
    call_id: str
    name: str
    model_id: str
    started_at: float
    is_async: bool = True
    status: str = "running"
    envelope: str = ""
    details: dict[str, Any] = field(default_factory=dict)
    spend_reported: bool = False
    delivered: bool = False
    stop_requested: bool = False
    run_id: str = ""
    profile_id: str = ""
    delegation_depth: int = 1
    requested_tier: str = ""
    route_fallback: str = ""
    worktree_used: bool = False
    worktree_path: str = ""
    worktree_branch: str = ""
    worktree_base_sha: str = ""
    _done: asyncio.Event = field(default_factory=asyncio.Event)
    _task: asyncio.Task[None] | None = None
    _started_monotonic: float = field(default_factory=time.monotonic)
    _stop: Callable[[], None] | None = None
    _steer: Callable[[str], None] | None = None
    _abort_sink: Callable[[], dict[str, Any]] | None = None
    _snapshot: Callable[[], dict[str, Any]] | None = None

    def progress(self) -> dict[str, Any]:
        """Return live progress snapshot for a running child, else empty dict."""
        snapshot = self._snapshot
        if snapshot is None:
            return {}
        try:
            return snapshot()
        except Exception:  # noqa: BLE001 - progress must never break a wait
            return {}


def _sync_worktree_from_details(run: SubagentRun, details: dict[str, Any]) -> None:
    if "requested_tier" in details:
        run.requested_tier = str(details["requested_tier"] or "")
    if "route_fallback" in details:
        run.route_fallback = str(details["route_fallback"] or "")
    if "worktree_used" in details:
        run.worktree_used = bool(details["worktree_used"])
    if "worktree_path" in details:
        run.worktree_path = str(details["worktree_path"] or "")
    if "worktree_branch" in details:
        run.worktree_branch = str(details["worktree_branch"] or "")
    if "worktree_base_sha" in details:
        run.worktree_base_sha = str(details["worktree_base_sha"] or "")


class SubagentManager:
    """Registry of sync and async subagent runs bound to an event loop."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._runs: dict[str, SubagentRun] = {}
        self._retired: deque[str] = deque()
        self._finish_hooks: list[Callable[[SubagentRun], None]] = []
        self._counter = count(1)
        self._spawn_counts: dict[str, int] = {}

    def register_sync(
        self,
        call_id: str,
        name: str,
        model_id: str,
        *,
        profile_id: str = "",
        delegation_depth: int = 1,
        owner_id: str | None = None,
        requested_tier: str = "",
        route_fallback: str = "",
    ) -> SubagentRun:
        """Register a synchronous child run; never fires background wakeups."""
        subagent_id = f"sub_{next(self._counter)}"
        run = SubagentRun(
            subagent_id=subagent_id,
            call_id=call_id,
            name=name,
            model_id=model_id,
            started_at=time.time(),
            is_async=False,
            delivered=True,
            run_id=owner_id if owner_id is not None else current_id(),
            profile_id=profile_id,
            delegation_depth=delegation_depth,
            requested_tier=requested_tier,
            route_fallback=route_fallback,
        )
        self._runs[subagent_id] = run
        return run

    def finish_sync(
        self,
        run: SubagentRun,
        *,
        envelope: str,
        details: dict[str, Any],
    ) -> None:
        """Settle a synchronous run without firing background finish hooks."""
        run.status = str(details.get("status") or "ok")
        run.envelope = envelope
        run.details = details
        run.delivered = True
        _sync_worktree_from_details(run, details)
        run._done.set()
        self._retire(run.subagent_id)

    def start(
        self,
        call_id: str,
        name: str,
        model_id: str,
        coro_factory: Callable[
            [SubagentRun], Coroutine[Any, Any, tuple[str, dict[str, Any]]]
        ],
        *,
        profile_id: str = "",
        delegation_depth: int = 1,
        owner_id: str | None = None,
        requested_tier: str = "",
        route_fallback: str = "",
    ) -> SubagentRun:
        """Register an async child run and spawn ``coro_factory(run)``."""
        self._loop = asyncio.get_running_loop()
        subagent_id = f"sub_{next(self._counter)}"
        run = SubagentRun(
            subagent_id=subagent_id,
            call_id=call_id,
            name=name,
            model_id=model_id,
            started_at=time.time(),
            is_async=True,
            delivered=False,
            run_id=owner_id if owner_id is not None else current_id(),
            profile_id=profile_id,
            delegation_depth=delegation_depth,
            requested_tier=requested_tier,
            route_fallback=route_fallback,
        )
        self._runs[subagent_id] = run
        self._spawn_counts[run.run_id] = self._spawn_counts.get(run.run_id, 0) + 1
        run._task = asyncio.create_task(self._monitor(run, coro_factory(run)))
        return run

    def find(self, ref: str, *, owner_id: str | None = None) -> SubagentRun | None:
        """Look up a run by ``sub_N`` id or ``call_id``, optionally scoped to ``owner_id``."""
        if not ref:
            return None

        def _owned(run: SubagentRun) -> bool:
            return not owner_id or run.run_id in (owner_id, "")

        direct = self._runs.get(ref)
        if direct is not None and _owned(direct):
            return direct
        for run in self._runs.values():
            if run.call_id == ref and _owned(run):
                return run
        return None

    def steer(
        self, ref: str, message: str, *, owner_id: str | None = None
    ) -> SubagentRun:
        """Deliver a steering message to a running child."""
        run = self.find(ref, owner_id=owner_id)
        if run is None:
            raise UnknownSubagentError(ref, self.ids(owner_id=owner_id))
        if run.status != "running":
            raise ValueError(
                f"subagent {run.subagent_id!r} is not running (status={run.status})"
            )
        if run._steer is not None:
            run._steer(message)
        return run

    async def wait(
        self,
        ref: str | None = None,
        *,
        owner_id: str = "",
        timeout_s: float = 120.0,
    ) -> SubagentRun | None:
        """Wait for a specific child or the first running async child of ``owner_id``."""
        self._loop = asyncio.get_running_loop()
        if ref is None:
            return await self._wait_any(owner_id, timeout_s)
        scope = owner_id or None
        run = self.find(ref, owner_id=scope)
        if run is None:
            raise UnknownSubagentError(ref, self.ids(owner_id=scope))
        if run.status == "running":
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(
                    run._done.wait(), timeout=max(float(timeout_s), 0.0)
                )
        if run.status != "running":
            run.delivered = True
        return run

    async def _wait_any(
        self, owner_id: str, timeout_s: float
    ) -> SubagentRun | None:
        candidates = [
            run
            for run in self._runs.values()
            if run.is_async
            and run.status == "running"
            and (not owner_id or run.run_id in (owner_id, ""))
        ]
        if not candidates:
            return None
        waiters = {
            asyncio.create_task(run._done.wait()): run for run in candidates
        }
        try:
            done, _pending = await asyncio.wait(
                waiters,
                timeout=max(float(timeout_s), 0.0),
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for task in waiters:
                if not task.done():
                    task.cancel()
            for task in waiters:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        for task in done:
            run = waiters[task]
            if run.status != "running":
                run.delivered = True
                return run
        return None

    async def kill(
        self,
        ref: str,
        *,
        grace_s: float = KILL_GRACE_S,
        owner_id: str | None = None,
    ) -> SubagentRun:
        """Cooperatively stop a running child, cancelling hard after ``grace_s``."""
        self._loop = asyncio.get_running_loop()
        run = self.find(ref, owner_id=owner_id)
        if run is None:
            raise UnknownSubagentError(ref, self.ids(owner_id=owner_id))
        if run.status != "running":
            run.delivered = True
            return run
        run.stop_requested = True
        await asyncio.sleep(0)
        if run._stop is not None:
            with contextlib.suppress(Exception):
                run._stop()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(run._done.wait(), max(float(grace_s), 0.0))
        if run.status == "running" and run._task is not None:
            run._task.cancel()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(run._done.wait(), 2.0)
        if run.status != "running":
            run.delivered = True
        return run

    def has_running(self, owner_id: str) -> bool:
        """Whether ``owner_id`` has any currently running child (strictly scoped)."""
        return any(
            run.status == "running" and run.run_id == owner_id
            for run in self._runs.values()
        )

    async def cancel_for_owner(
        self, owner_id: str, *, grace_s: float = KILL_GRACE_S
    ) -> int:
        """Stop all running children strictly owned by ``owner_id``."""
        targets = [
            run
            for run in self._runs.values()
            if run.status == "running" and run.run_id == owner_id
        ]
        if not targets:
            return 0
        await asyncio.gather(
            *(self.kill(run.subagent_id, grace_s=grace_s) for run in targets),
            return_exceptions=True,
        )
        return len(targets)

    async def close(self) -> None:
        """Cancel all in-flight runs and clear the registry."""
        runs = list(self._runs.values())
        self._runs.clear()
        for run in runs:
            if run._task is not None and not run._task.done():
                run._task.cancel()
        for run in runs:
            if run._task is not None:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await run._task

    def _abandon(self) -> None:
        for run in self._runs.values():
            if run._task is not None and not run._task.done():
                run._task.cancel()
            if run.status == "running":
                run.status = "aborted"
                run._done.set()
        self._runs.clear()

    def running_call_ids(self) -> set[str]:
        """Call ids of runs still in flight."""
        return {
            run.call_id for run in self._runs.values() if run.status == "running"
        }

    def ids(self, *, owner_id: str | None = None) -> list[str]:
        """All retained ``sub_N`` ids in start order, optionally scoped to ``owner_id``."""
        if not owner_id:
            return list(self._runs)
        return [
            sid
            for sid, run in self._runs.items()
            if run.run_id in (owner_id, "")
        ]

    def list(self) -> list[SubagentRun]:
        """All retained runs in start order."""
        return list(self._runs.values())

    def add_finish_hook(
        self, hook: Callable[[object], None]
    ) -> Callable[[], None]:
        """Register a callback fired once per finished async run."""
        self._finish_hooks.append(hook)

        def unsubscribe() -> None:
            if hook in self._finish_hooks:
                self._finish_hooks.remove(hook)

        return unsubscribe

    def _announce_finished(self, run: SubagentRun) -> None:
        for hook in list(self._finish_hooks):
            with contextlib.suppress(Exception):
                hook(run)

    def undelivered(
        self, run_id: str | None = None
    ) -> builtins.list[SubagentRun]:
        """Finished async runs whose envelope has not been delivered yet."""
        return sorted(
            (
                run
                for run in self._runs.values()
                if run.is_async
                and run.status != "running"
                and not run.delivered
                and (run_id is None or run.run_id in (run_id, ""))
            ),
            key=lambda run: (run.started_at, run.subagent_id),
        )

    def mark_delivered(self, subagent_id: str) -> None:
        """Mark a run's envelope as delivered."""
        run = self.find(str(subagent_id))
        if run is not None:
            run.delivered = True

    def drain_undelivered(
        self, owner_id: str
    ) -> builtins.list[BackgroundResultItem]:
        """Return and mark delivered all finished async runs for ``owner_id``."""
        items: builtins.list[BackgroundResultItem] = []
        for run in self.undelivered(owner_id):
            run.delivered = True
            duration_ms = run.details.get("duration_ms")
            items.append(
                BackgroundResultItem(
                    job_id=run.subagent_id,
                    status=run.status,
                    body=run.envelope,
                    duration_ms=int(duration_ms)
                    if isinstance(duration_ms, (int, float))
                    else None,
                )
            )
        return items

    def spawn_count(self, owner_id: str) -> int:
        """Monotonic count of async subagents spawned for ``owner_id``."""
        return self._spawn_counts.get(owner_id, 0)

    async def _monitor(
        self,
        run: SubagentRun,
        coro: Coroutine[Any, Any, tuple[str, dict[str, Any]]],
    ) -> None:
        try:
            envelope, details = await coro
        except asyncio.CancelledError:
            run.status = "aborted"
            self._record_cancel(run)
        except Exception as exc:  # noqa: BLE001 - child crash must not kill manager
            run.status = "error"
            run.envelope = f"{type(exc).__name__}: {exc}"
            run.details = {"status": "error"}
        else:
            run.status = str(details.get("status") or "ok")
            run.envelope = envelope
            run.details = details
            _sync_worktree_from_details(run, details)
        run._done.set()
        self._announce_finished(run)
        self._retire(run.subagent_id)

    @staticmethod
    def _record_cancel(run: SubagentRun) -> None:
        stats: dict[str, Any] = {}
        if run._abort_sink is not None:
            with contextlib.suppress(Exception):
                stats = run._abort_sink() or {}
        if run.details:
            return
        turns = int(stats.get("turns", 0) or 0)
        run.envelope = envelope_text(
            run.name,
            "aborted",
            int(stats.get("duration_ms", 0) or 0),
            float(stats.get("cost", 0.0) or 0.0),
            int(stats.get("tokens", 0) or 0),
            "",
            "aborted",
            subagent_id=run.subagent_id,
            call_id=run.call_id,
            reason="killed" if run.stop_requested else "",
            turns=turns,
        )
        run.details = {"name": run.name, "status": "aborted", **stats}

    def _retire(self, subagent_id: str) -> None:
        self._retired.append(subagent_id)
        while len(self._retired) > SUBAGENT_RUN_RETENTION:
            victim = self._retired.popleft()
            self._runs.pop(victim, None)


_subagent_manager: SubagentManager | None = None


def get_subagent_manager() -> SubagentManager:
    """Process-wide subagent manager bound to the current event loop."""
    global _subagent_manager
    loop = asyncio.get_running_loop()
    if _subagent_manager is None or _subagent_manager._loop is not loop:
        if _subagent_manager is not None:
            _subagent_manager._abandon()
        _subagent_manager = SubagentManager()
        _subagent_manager._loop = loop
    return _subagent_manager


async def close_subagent_manager() -> None:
    """Close and forget the current manager (shutdown / test teardown)."""
    global _subagent_manager
    if _subagent_manager is not None:
        await _subagent_manager.close()
        _subagent_manager = None


def _current_subagent_manager() -> BackgroundResultSource | None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return None
    return get_subagent_manager()


register_source("subagents", _current_subagent_manager)
