"""Core Coding Swarm runtime: SwarmSession state machine, worker tasks, and lifecycle."""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Awaitable
from contextlib import suppress
from pathlib import Path
from typing import Any, Protocol

from zenagent.agent.protocol import AgentTool
from zenagent.events import AbortToken
from zenagent.subagent.runtime import sanitize_resumed_messages
from zenagent.subagent.worktree import git_repo_root
from zenagent.swarm.board import BoardStore
from zenagent.swarm.prompts import build_worker_prompt
from zenagent.swarm.store import SwarmStore
from zenagent.swarm.tools import build_swarm_tools
from zenagent.swarm.types import (
    BoardMessage,
    MemberRecord,
    SwarmSnapshot,
    SwarmState,
    WorkspaceMode,
    validate_member_name,
)
from zenagent.swarm.workspace import SwarmWorkspaceManager, WorkspaceLeaseInfo
from zenagent.types import AssistantMessage, Message, TextContent

__all__ = [
    "MAX_ALIVE_MEMBERS",
    "MAX_HELPER_DEPTH",
    "SwarmHostCallbacks",
    "SwarmSession",
    "SwarmWorkerAgent",
]

MAX_ALIVE_MEMBERS = 12
MAX_HELPER_DEPTH = 2


class SwarmWorkerAgent(Protocol):
    """Minimal Agent interface required by SwarmSession for worker execution."""

    @property
    def messages(self) -> list[Message]: ...

    def abort(self) -> None: ...

    async def prompt(self, text: str) -> None: ...


class SwarmHostCallbacks(Protocol):
    """Host-layer hooks injected by ``zenagent.app`` into ``SwarmSession``."""

    def create_worker_agent(
        self,
        member: MemberRecord,
        *,
        system_prompt: str,
        tools: list[AgentTool],
        messages: list[Message],
    ) -> SwarmWorkerAgent | Awaitable[SwarmWorkerAgent]: ...

    def list_models(self, *, all: bool = False) -> list[dict[str, Any]]: ...

    def resolve_model(self, model_spec: str) -> str: ...

    def resolve_worker_route(
        self,
        model_spec: str | None,
        tier: str | None,
        *,
        fallback_model_ref: str,
        strict: bool = False,
    ) -> tuple[str, str, str]: ...

    def get_coordinator_messages(self) -> list[Message]: ...

    def get_coordinator_model(self) -> str | None: ...

    def on_coordinator_wake(
        self, messages: list[BoardMessage]
    ) -> Awaitable[None] | None: ...

    def on_swarm_event(
        self, event_type: str, payload: dict[str, Any]
    ) -> Awaitable[None] | None: ...

    def is_read_only(self) -> bool: ...


def _resolve_worker_route(
    callbacks: SwarmHostCallbacks,
    *,
    model_spec: str | None,
    tier: str | None,
    fallback_model_ref: str,
    strict: bool = False,
) -> tuple[str, str, str]:
    """Resolve (model, tier, route_fallback) through the host Router hook.

    Legacy hosts without ``resolve_worker_route`` degrade to the old
    ``resolve_model`` contract (no tier support): an explicit model resolves as
    before, otherwise the caller's model is inherited.
    """
    hook = getattr(callbacks, "resolve_worker_route", None)
    if callable(hook):
        return hook(
            model_spec,
            tier,
            fallback_model_ref=fallback_model_ref,
            strict=strict,
        )
    if tier:
        if strict:
            raise ValueError(
                f"router tier {tier!r} is unavailable (router_disabled)"
            )
        if model_spec and model_spec.strip():
            return callbacks.resolve_model(model_spec), "", ""
        return (
            fallback_model_ref,
            "",
            f"{tier}:router_disabled",
        )
    if model_spec and model_spec.strip():
        return callbacks.resolve_model(model_spec), "", ""
    return fallback_model_ref, "", ""


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _board_matches(msg: BoardMessage, member: str, *, mentions_only: bool) -> bool:
    if msg.author == member:
        return False
    if not mentions_only:
        return True
    return member in msg.mentions or "all" in msg.mentions


def _format_board_turn(
    messages: list[BoardMessage], *, wake_note: str | None = None
) -> str:
    parts: list[str] = []
    if wake_note:
        parts.append(wake_note)
    for msg in messages:
        parts.append(f"[Board #{msg.seq}] {msg.author}: {msg.text}")
    return "\n\n".join(parts)


def _clean_resumed_history(messages: list[Message]) -> list[Message]:
    """Sanitize persisted history and drop trailing failed empty assistant turns."""
    cleaned = sanitize_resumed_messages(messages)
    while cleaned and isinstance(cleaned[-1], AssistantMessage):
        tail = cleaned[-1]
        if tail.stop_reason == "error" and not tail.content:
            cleaned.pop()
        else:
            break
    return cleaned


def _extract_turn_outcome(messages: list[Message]) -> tuple[str | None, str]:
    """Inspect messages appended during a worker turn for errors or final text."""
    last_assistant: AssistantMessage | None = None
    for msg in reversed(messages):
        if isinstance(msg, AssistantMessage):
            last_assistant = msg
            break
    if last_assistant is None:
        return None, ""
    if last_assistant.stop_reason == "error":
        detail = (last_assistant.error_message or "provider error").strip()
        return detail, ""
    text = "\n".join(
        block.text
        for block in last_assistant.content
        if isinstance(block, TextContent) and block.text
    ).strip()
    return None, text


def _expand_targets(
    name: str,
    brief: str,
    *,
    n: int | None = None,
    tasks: list[str] | None = None,
) -> list[tuple[str, str]]:
    if n is not None and tasks is not None:
        raise ValueError("Cannot specify both 'n' and 'tasks' in swarm add.")
    if tasks is not None:
        if not tasks or any(not t.strip() for t in tasks):
            raise ValueError("'tasks' must be a non-empty list of non-empty strings.")
        return [
            (
                validate_member_name(f"{name}-{idx}"),
                f"{brief.strip()}\n\nAssigned slice: {task.strip()}",
            )
            for idx, task in enumerate(tasks, 1)
        ]
    if n is not None:
        if n < 1:
            raise ValueError("'n' must be >= 1.")
        if n > 1:
            return [
                (validate_member_name(f"{name}-{idx}"), brief.strip())
                for idx in range(1, n + 1)
            ]
    return [(validate_member_name(name), brief.strip())]


class SwarmSession:
    """In-process Swarm coordinator/worker runtime, roster state machine, and lifecycle."""

    def __init__(
        self,
        *,
        swarm_id: str,
        base_dir: Path,
        store: SwarmStore,
        board: BoardStore,
        workspace_manager: SwarmWorkspaceManager,
        callbacks: SwarmHostCallbacks,
        state: SwarmState | None = None,
        max_alive_members: int = MAX_ALIVE_MEMBERS,
        max_depth: int = MAX_HELPER_DEPTH,
        stall_check_interval_s: float = 180.0,
        stall_max_alerts: int = 3,
    ) -> None:
        self._base_dir = Path(base_dir).resolve()
        self._store = store
        self._board = board
        self._workspace_manager = workspace_manager
        self._callbacks = callbacks
        self._max_alive_members = max_alive_members
        self._max_depth = max_depth
        self._stall_check_interval_s = stall_check_interval_s
        self._stall_max_alerts = stall_max_alerts

        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._agents: dict[str, SwarmWorkerAgent] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._leases: dict[str, WorkspaceLeaseInfo] = {}
        self._pending_reload: set[str] = set()
        self._coordinator_waiting = False
        self._coordinator_wait_event: asyncio.Event | None = None
        self._coordinator_interrupted = False
        self._stall_task: asyncio.Task[None] | None = None
        self._stall_alert_seq: int = -1
        self._stall_alert_count: int = 0

        self._state = self._init_state(swarm_id, state)

    def _init_state(
        self, swarm_id: str, explicit_state: SwarmState | None
    ) -> SwarmState:
        loaded = explicit_state if explicit_state is not None else self._store.load_state()
        now = time.time()
        if loaded is not None:
            changed = False
            if loaded.status == "active":
                for rec in loaded.members.values():
                    if rec.state in ("working", "waiting"):
                        rec.state = "stopped"
                        rec.updated_at = now
                        changed = True
            if changed:
                loaded.updated_at = now
                self._store.save_state(loaded)
            return loaded

        coord_model = self._callbacks.get_coordinator_model() or ""
        fresh = SwarmState(
            swarm_id=swarm_id,
            title="",
            status="active",
            created_at=now,
            updated_at=now,
            coordinator_model=coord_model,
        )
        self._store.save_state(fresh)
        return fresh

    @property
    def store(self) -> SwarmStore:
        return self._store

    @property
    def board(self) -> BoardStore:
        return self._board

    @property
    def state(self) -> SwarmState:
        return self._state

    def list_models(self, *, all: bool = False) -> list[dict[str, Any]]:
        return list(self._callbacks.list_models(all=all))

    def status_records(self) -> list[MemberRecord]:
        return list(self._state.members.values())

    def coordinator_model(self) -> str:
        return self._state.coordinator_model

    def has_working_members(self) -> bool:
        return any(m.state == "working" for m in self._state.members.values())

    def snapshot(self) -> SwarmSnapshot:
        return SwarmSnapshot(
            swarm_id=self._state.swarm_id,
            title=self._state.title,
            status=self._state.status,
            created_at=self._state.created_at,
            updated_at=self._state.updated_at,
            coordinator_model=self._state.coordinator_model,
            members=tuple(self._state.members.values()),
            messages=tuple(self._board.read(limit=10000)),
            head_seq=self._board.head_seq(),
        )

    def _save_state(self) -> None:
        self._state.updated_at = time.time()
        self._store.save_state(self._state)

    async def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        await _maybe_await(self._callbacks.on_swarm_event(event_type, payload))

    def _caller_context(self, caller: str) -> tuple[int, Path, str]:
        if caller == "coordinator":
            model = self._callbacks.get_coordinator_model() or self._state.coordinator_model
            return 0, self._base_dir, model
        rec = self._state.members.get(caller)
        if rec is None or rec.state == "killed":
            raise ValueError(f"Unknown or killed caller: {caller!r}")
        base = Path(rec.worktree_path) if rec.worktree_path else self._base_dir
        return rec.depth, base, rec.model

    def _resolve_fork_messages(self, fork: str) -> list[Message]:
        if fork == "coordinator":
            raw = self._callbacks.get_coordinator_messages()
        elif fork in self._state.members:
            if fork in self._agents:
                raw = list(self._agents[fork].messages)
            else:
                raw = self._store.load_member_messages(fork)
        else:
            raise ValueError(f"Cannot fork from unknown member: {fork!r}")
        return sanitize_resumed_messages(raw)

    def _router_config(self) -> Any:
        getter = getattr(self._callbacks, "get_router_config", None)
        return getter() if callable(getter) else None

    async def add_members(
        self,
        caller: str,
        *,
        name: str,
        brief: str,
        model: str | None = None,
        tier: str | None = None,
        workspace: WorkspaceMode = "inherit",
        fork: str | None = None,
        n: int | None = None,
        tasks: list[str] | None = None,
    ) -> list[MemberRecord]:
        """Spawn one or more workers and post their public brief(s) on the board."""
        if self._state.status != "active":
            raise RuntimeError("Cannot add members to a closed swarm.")
        if not brief or not brief.strip():
            raise ValueError("Member brief must be non-empty.")

        targets = _expand_targets(name, brief, n=n, tasks=tasks)
        for member_name, _ in targets:
            if member_name in self._state.members:
                raise ValueError(f"Member {member_name!r} already exists in this swarm.")

        caller_depth, caller_base_dir, inherited_model = self._caller_context(caller)
        new_depth = caller_depth + 1
        if new_depth > self._max_depth:
            raise ValueError(
                f"Helper nesting depth limit ({self._max_depth}) exceeded for caller {caller!r}."
            )

        alive_count = sum(
            1 for m in self._state.members.values() if m.state != "killed"
        )
        if alive_count + len(targets) > self._max_alive_members:
            raise ValueError(
                f"Swarm alive member limit ({self._max_alive_members}) exceeded "
                f"(current={alive_count}, requested={len(targets)})."
            )

        if not inherited_model and not (model and model.strip()):
            raise ValueError(
                "No model specified and caller has no active model. "
                "Select a model before spawning swarm members."
            )
        resolved_model, effective_tier, route_fallback = _resolve_worker_route(
            self._callbacks,
            model_spec=model,
            tier=tier,
            fallback_model_ref=inherited_model,
            strict=False,
        )
        if not resolved_model:
            raise ValueError(
                "No model specified and caller has no active model. "
                "Select a model before spawning swarm members."
            )

        forked_messages = (
            self._resolve_fork_messages(fork) if fork is not None and fork.strip() else None
        )

        leases: list[tuple[str, str, WorkspaceLeaseInfo]] = []
        try:
            for member_name, member_brief in targets:
                lease = await self._workspace_manager.prepare(
                    workspace,
                    base_dir=caller_base_dir,
                    swarm_id=self._state.swarm_id,
                    member_name=member_name,
                    read_only=self._callbacks.is_read_only(),
                )
                leases.append((member_name, member_brief, lease))
        except Exception:
            for _, _, lease in leases:
                with suppress(Exception):
                    await self._workspace_manager.cleanup(lease, force=True)
            raise

        created: list[MemberRecord] = []
        now = time.time()
        for member_name, member_brief, lease in leases:
            record = MemberRecord(
                name=member_name,
                owner=caller,
                model=resolved_model,
                tier=effective_tier,
                route_fallback=route_fallback,
                workspace=workspace,
                state="working",
                worktree_path=str(lease.path),
                branch=lease.branch or "",
                base_sha=lease.base_sha,
                depth=new_depth,
                created_at=now,
                updated_at=now,
                forked_from=fork.strip() if fork else "",
            )
            self._state.members[member_name] = record
            self._leases[member_name] = lease
            if forked_messages is not None:
                self._store.fork_member_messages(forked_messages, member_name)

            msg = await self._board.append(
                caller,
                f"@{member_name} {member_brief}",
                kind="brief",
                mentions=(member_name,),
            )
            record.brief_seq = msg.seq
            self._save_state()
            await self._emit("swarm_member_update", record.to_json())
            await self._emit("swarm_board_message", msg.to_json())
            self._start_worker_task(
                member_name,
                initial_brief=member_brief,
                initial_messages=[msg],
                last_seen_seq=msg.seq,
            )
            created.append(record)

        return created

    def _start_worker_task(
        self,
        member_name: str,
        *,
        initial_brief: str,
        initial_messages: list[BoardMessage],
        last_seen_seq: int,
        wake_note: str | None = None,
    ) -> None:
        cancel_ev = asyncio.Event()
        self._cancel_events[member_name] = cancel_ev
        task = asyncio.create_task(
            self._worker_loop(
                member_name,
                initial_brief=initial_brief,
                initial_messages=initial_messages,
                last_seen_seq=last_seen_seq,
                wake_note=wake_note,
                cancel_ev=cancel_ev,
            ),
            name=f"swarm-worker-{member_name}",
        )
        self._tasks[member_name] = task
        self._ensure_stall_monitor()

    def _ensure_stall_monitor(self) -> None:
        """Start the zero-token deterministic stall watcher if enabled and not running."""
        if self._stall_check_interval_s <= 0 or self._stall_max_alerts <= 0:
            return
        if self._state.status != "active":
            return
        if self._stall_task is not None and not self._stall_task.done():
            return
        self._stall_task = asyncio.create_task(
            self._stall_monitor_loop(),
            name=f"swarm-stall-monitor-{self._state.swarm_id}",
        )

    async def _stop_stall_monitor(self) -> None:
        task = self._stall_task
        self._stall_task = None
        if task is None or task.done():
            return
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    def _coordinator_marked_done(self) -> bool:
        """Return True if the latest non-system board post is a coordinator `[done]`."""
        for msg in reversed(self._board.read(limit=50)):
            if msg.kind == "system":
                continue
            return msg.author == "coordinator" and "[done]" in msg.text.lower()
        return False

    async def _stall_monitor_loop(self) -> None:
        """Periodically check for all-members-idle stalls and nudge coordinator."""
        last_observed_seq = self._board.head_seq()
        while self._state.status == "active":
            await asyncio.sleep(self._stall_check_interval_s)
            if self._state.status != "active":
                return
            alive = [m for m in self._state.members.values() if m.state != "killed"]
            if not alive:
                return
            if any(m.state == "working" for m in alive):
                last_observed_seq = self._board.head_seq()
                continue
            if self._coordinator_marked_done():
                return

            head = self._board.head_seq()
            if head != last_observed_seq:
                # Board moved during this window; reset stall baseline.
                last_observed_seq = head
                self._stall_alert_seq = -1
                self._stall_alert_count = 0
                continue

            if self._stall_alert_seq != head:
                self._stall_alert_seq = head
                self._stall_alert_count = 0
            if self._stall_alert_count >= self._stall_max_alerts:
                continue

            self._stall_alert_count += 1
            summary = ", ".join(f"{m.name}={m.state}" for m in alive)
            nudge = (
                f"@coordinator [stall] All {len(alive)} member(s) are idle "
                f"({summary}) with no board progress since #{head}. "
                "Assign next steps, switch/resume stuck members, or post "
                "`[done]` once the task is complete."
            )
            posted = await self.post(
                "system",
                nudge,
                kind="system",
                mentions=("coordinator",),
            )
            # Keep tracking the same stall baseline so our own system nudge
            # does not reset the alert counter.
            last_observed_seq = posted.seq
            self._stall_alert_seq = posted.seq

    async def _worker_loop(
        self,
        member_name: str,
        *,
        initial_brief: str,
        initial_messages: list[BoardMessage],
        last_seen_seq: int,
        wake_note: str | None,
        cancel_ev: asyncio.Event,
    ) -> None:
        record = self._state.members[member_name]
        tools = build_swarm_tools(self, caller=member_name)
        system_prompt = build_worker_prompt(
            record, initial_brief, router_config=self._router_config()
        )
        history = _clean_resumed_history(
            self._store.load_member_messages(member_name)
        )
        agent = await _maybe_await(
            self._callbacks.create_worker_agent(
                record,
                system_prompt=system_prompt,
                tools=tools,
                messages=history,
            )
        )
        self._agents[member_name] = agent
        next_prompt: str | None = _format_board_turn(
            initial_messages, wake_note=wake_note
        )
        seen_seq = last_seen_seq

        try:
            while not cancel_ev.is_set() and record.state not in ("killed", "stopped"):
                if next_prompt:
                    record.state = "working"
                    record.updated_at = time.time()
                    self._save_state()
                    await self._emit("swarm_member_update", record.to_json())
                    post_seq_before = record.last_post_seq
                    msg_count_before = len(agent.messages)
                    try:
                        await agent.prompt(next_prompt)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        self._store.save_member_messages(
                            member_name, list(agent.messages)
                        )
                        await self.post(
                            member_name,
                            f"@{record.owner} Worker error ({record.model}): {type(exc).__name__}: {exc}",
                            kind="error",
                        )
                    else:
                        self._store.save_member_messages(
                            member_name, list(agent.messages)
                        )
                        new_msgs = list(agent.messages)[msg_count_before:]
                        err_detail, final_text = _extract_turn_outcome(new_msgs)
                        if err_detail is not None:
                            await self.post(
                                member_name,
                                f"@{record.owner} Worker error ({record.model}): {err_detail}",
                                kind="error",
                            )
                        elif (
                            record.last_post_seq == post_seq_before
                            and final_text
                            and record.state not in ("killed", "stopped")
                        ):
                            await self.post(
                                member_name,
                                f"@{record.owner} [done] {final_text}",
                                kind="message",
                            )
                    next_prompt = None

                if cancel_ev.is_set() or record.state in ("killed", "stopped"):
                    break

                if member_name in self._pending_reload:
                    self._pending_reload.discard(member_name)
                    reloaded_history = _clean_resumed_history(
                        self._store.load_member_messages(member_name)
                    )
                    agent = await _maybe_await(
                        self._callbacks.create_worker_agent(
                            record,
                            system_prompt=build_worker_prompt(
                                record,
                                initial_brief,
                                router_config=self._router_config(),
                            ),
                            tools=tools,
                            messages=reloaded_history,
                        )
                    )
                    self._agents[member_name] = agent
                    next_prompt = (
                        f"System: Your model has been switched to {record.model}. "
                        "Your full conversation history is preserved; resume any unfinished work."
                    )
                    continue

                park_since = max(seen_seq, record.parked_since)
                msgs = await self.wait_for_board(
                    member_name, since=park_since, mentions_only=True
                )
                if cancel_ev.is_set() or record.state in ("killed", "stopped"):
                    break
                if msgs:
                    seen_seq = max(seen_seq, msgs[-1].seq)
                    next_prompt = _format_board_turn(msgs)
        finally:
            if member_name in self._agents and self._agents[member_name] is agent:
                self._store.save_member_messages(member_name, list(agent.messages))
            current = asyncio.current_task()
            if self._tasks.get(member_name) is current:
                self._tasks.pop(member_name, None)

    async def post(
        self,
        author: str,
        text: str,
        *,
        kind: str = "message",
        mentions: tuple[str, ...] | None = None,
    ) -> BoardMessage:
        """Append a post to the shared board, wake waiting members, and revive stopped @targets."""
        msg = await self._board.append(author, text, kind=kind, mentions=mentions)
        if author in self._state.members:
            rec = self._state.members[author]
            rec.last_post_seq = msg.seq
            self._save_state()
        await self._emit("swarm_board_message", msg.to_json())

        # Revive stopped members ONLY on explicit @name (never on @all).
        if self._state.status == "active":
            for target in msg.mentions:
                if target == "all" or target == author:
                    continue
                target_rec = self._state.members.get(target)
                if target_rec is not None and target_rec.state == "stopped":
                    await self._revive_member(target, trigger_msg=msg)

        # Wake idle coordinator if @coordinator or @all is mentioned.
        if (
            author != "coordinator"
            and not self._coordinator_waiting
            and ("coordinator" in msg.mentions or "all" in msg.mentions)
        ):
            await _maybe_await(self._callbacks.on_coordinator_wake([msg]))

        return msg

    async def _revive_member(
        self,
        member_name: str,
        *,
        trigger_msg: BoardMessage | None = None,
        wake_note: str | None = None,
    ) -> None:
        rec = self._state.members[member_name]
        rec.state = "working"
        rec.updated_at = time.time()
        self._save_state()
        await self._emit("swarm_member_update", rec.to_json())

        brief_msgs = (
            self._board.read(seqs=[rec.brief_seq]) if rec.brief_seq > 0 else []
        )
        initial_brief = brief_msgs[0].text if brief_msgs else f"Resume work as {member_name}"
        initial_messages = [trigger_msg] if trigger_msg is not None else []
        last_seq = (
            trigger_msg.seq
            if trigger_msg is not None
            else max(rec.parked_since, rec.last_post_seq, self._board.head_seq())
        )
        self._start_worker_task(
            member_name,
            initial_brief=initial_brief,
            initial_messages=initial_messages,
            last_seen_seq=last_seq,
            wake_note=wake_note,
        )

    def read_board(
        self,
        *,
        since: int | None = None,
        limit: int = 20,
        seqs: list[int] | None = None,
        status: bool = False,
    ) -> dict[str, Any]:
        """Read board messages or structured roster status."""
        if status:
            return {
                "head_seq": self._board.head_seq(),
                "title": self._state.title,
                "status": self._state.status,
                "members": [m.to_json() for m in self._state.members.values()],
            }
        msgs = self._board.read(since=since, limit=limit, seqs=seqs)
        return {
            "head_seq": self._board.head_seq(),
            "messages": [m.to_json() for m in msgs],
        }

    async def wait_for_board(
        self,
        caller: str,
        *,
        since: int,
        mentions_only: bool = True,
        abort: AbortToken | None = None,
    ) -> list[BoardMessage]:
        """Park ``caller`` until a matching message with ``seq > since`` arrives."""
        if caller == "coordinator":
            return await self._wait_coordinator(
                since=since, mentions_only=mentions_only, abort=abort
            )

        rec = self._state.members.get(caller)
        if rec is None or rec.state in ("killed", "stopped"):
            return []

        # Fast-path: return immediately if missed matching messages already exist.
        existing = self._board.read(since=since, limit=1000)
        if any(_board_matches(m, caller, mentions_only=mentions_only) for m in existing):
            rec.parked_since = max(rec.parked_since, existing[-1].seq)
            return existing

        cancel_ev = self._cancel_events.setdefault(caller, asyncio.Event())
        if cancel_ev.is_set() or (abort is not None and abort.aborted):
            return []

        rec.state = "waiting"
        rec.parked_since = since
        rec.mentions_only = mentions_only
        rec.updated_at = time.time()
        self._save_state()
        await self._emit("swarm_member_update", rec.to_json())

        local_cancel = asyncio.Event()
        bridge_tasks: list[asyncio.Task[None]] = [
            asyncio.create_task(self._bridge_event(cancel_ev, local_cancel))
        ]
        if abort is not None:
            bridge_tasks.append(
                asyncio.create_task(self._bridge_abort(abort, local_cancel))
            )

        try:
            msgs = await self._board.wait_for(
                caller,
                since=since,
                mentions_only=mentions_only,
                cancel_event=local_cancel,
            )
        finally:
            for task in bridge_tasks:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

        if rec.state == "waiting" and not cancel_ev.is_set():
            rec.state = "working"
            if msgs:
                rec.parked_since = max(rec.parked_since, msgs[-1].seq)
            rec.updated_at = time.time()
            self._save_state()
            await self._emit("swarm_member_update", rec.to_json())
        return msgs

    async def _wait_coordinator(
        self,
        *,
        since: int,
        mentions_only: bool,
        abort: AbortToken | None,
    ) -> list[BoardMessage]:
        cancel_ev = asyncio.Event()
        self._coordinator_wait_event = cancel_ev
        self._coordinator_waiting = True
        self._coordinator_interrupted = False

        abort_task: asyncio.Task[None] | None = None
        if abort is not None:
            if abort.aborted:
                cancel_ev.set()
            else:
                abort_task = asyncio.create_task(self._bridge_abort(abort, cancel_ev))

        try:
            msgs = await self._board.wait_for(
                "coordinator",
                since=since,
                mentions_only=mentions_only,
                cancel_event=cancel_ev,
            )
        finally:
            self._coordinator_waiting = False
            self._coordinator_wait_event = None
            if abort_task is not None:
                abort_task.cancel()
                with suppress(asyncio.CancelledError):
                    await abort_task

        if self._coordinator_interrupted and not msgs:
            return self._board.read(since=since, limit=100)
        return msgs

    async def _bridge_event(
        self, source: asyncio.Event, target: asyncio.Event
    ) -> None:
        await source.wait()
        target.set()

    async def _bridge_abort(
        self, abort: AbortToken, cancel_ev: asyncio.Event
    ) -> None:
        await abort.wait()
        cancel_ev.set()

    def interrupt_coordinator_wait(self) -> None:
        """Immediately wake the coordinator out of ``swarm_wait`` without stopping workers."""
        self._coordinator_interrupted = True
        if self._coordinator_wait_event is not None:
            self._coordinator_wait_event.set()

    def consume_coordinator_interrupted(self) -> bool:
        """Return whether the last coordinator wait was interrupted and reset the flag."""
        was = self._coordinator_interrupted
        self._coordinator_interrupted = False
        return was

    def _resolve_switch_targets(self, caller: str, name: str | None) -> list[str]:
        if name is None or not name.strip() or name.strip() in ("self", caller):
            return [caller]
        cleaned = name.strip()
        if cleaned == "all":
            return [
                m.name
                for m in self._state.members.values()
                if m.state != "killed"
                and (caller == "coordinator" or m.owner == caller)
            ]
        if cleaned == "coordinator":
            if caller != "coordinator":
                raise PermissionError("Only the coordinator can switch its own model.")
            return ["coordinator"]
        if cleaned in self._state.members:
            return [cleaned]

        base = cleaned.removesuffix("-*")
        prefix = f"{base}-"
        matched = [
            m.name
            for m in self._state.members.values()
            if m.state != "killed"
            and m.name.startswith(prefix)
            and m.name[len(prefix) :].isdigit()
            and (caller == "coordinator" or m.owner == caller)
        ]
        if not matched:
            raise ValueError(f"Unknown member or group: {name!r}")
        return matched

    async def switch_model(
        self,
        caller: str,
        *,
        name: str | None,
        model: str | None = None,
        tier: str | None = None,
    ) -> list[str]:
        """Hot-switch model on waiting/stopped members (or self), keeping history."""
        if not (model and model.strip()) and not (tier and tier.strip()):
            raise ValueError("switch_model requires 'model' or 'tier'")
        _caller_depth, _base, caller_model = self._caller_context(caller)
        # Strict: an unavailable tier (including a bare tier name passed as
        # `model`, normalized in ProviderRouter) must raise instead of
        # silently falling back and restarting the worker.
        resolved, effective_tier, _fallback = _resolve_worker_route(
            self._callbacks,
            model_spec=model,
            tier=tier,
            fallback_model_ref=caller_model,
            strict=True,
        )
        targets = self._resolve_switch_targets(caller, name)

        for target in targets:
            if target == "coordinator":
                continue
            rec = self._state.members[target]
            if caller != "coordinator" and target != caller and rec.owner != caller:
                raise PermissionError(
                    f"Member {caller!r} cannot switch model for {target!r} (owned by {rec.owner!r})."
                )
            if rec.state == "killed":
                raise ValueError(f"Cannot switch model on killed member {target!r}.")
            if rec.state == "working" and target != caller:
                raise RuntimeError(
                    f"Member {target!r} is currently working; wait until it enters "
                    "'waiting' before switching model."
                )

        switched: list[str] = []
        for target in targets:
            if target == "coordinator":
                self._state.coordinator_model = resolved
                self._save_state()
                setter = getattr(self._callbacks, "set_coordinator_model", None)
                if callable(setter):
                    await _maybe_await(setter(resolved))
                await self._emit("swarm_state", self.snapshot().to_json())
                switched.append("coordinator")
                continue

            rec = self._state.members[target]
            prev_state = rec.state
            rec.model = resolved
            rec.tier = effective_tier
            rec.route_fallback = ""
            rec.updated_at = time.time()
            self._save_state()
            await self._emit("swarm_member_update", rec.to_json())

            if target == caller:
                self._pending_reload.add(target)
                switched.append(target)
                continue

            if prev_state == "waiting":
                await self._stop_worker_task(target, new_state="stopped")

            await self._revive_member(
                target,
                wake_note=(
                    f"System: Your model has been switched to {resolved}. "
                    "Your full conversation history is preserved; resume any unfinished work."
                ),
            )
            switched.append(target)

        return switched

    async def _lease_for(self, rec: MemberRecord) -> WorkspaceLeaseInfo:
        cached = self._leases.get(rec.name)
        if cached is not None:
            return cached
        repo_root = await git_repo_root(self._base_dir)
        return WorkspaceLeaseInfo(
            mode=rec.workspace,
            path=Path(rec.worktree_path) if rec.worktree_path else self._base_dir,
            repo_root=repo_root,
            base_sha=rec.base_sha,
            branch=rec.branch or None,
        )

    async def _stop_worker_task(
        self, member_name: str, *, new_state: str
    ) -> None:
        rec = self._state.members[member_name]
        cancel_ev = self._cancel_events.get(member_name)
        if cancel_ev is not None:
            cancel_ev.set()
        agent = self._agents.get(member_name)
        if agent is not None:
            agent.abort()
            self._store.save_member_messages(member_name, list(agent.messages))
        task = self._tasks.pop(member_name, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        self._agents.pop(member_name, None)
        rec.state = new_state  # type: ignore[assignment]
        rec.updated_at = time.time()
        self._save_state()

    async def kill_member(
        self, caller: str, *, name: str, force: bool = False
    ) -> str:
        """Permanently kill a member (non-cascading) and clean up its isolated worktree."""
        rec = self._state.members.get(name)
        if rec is None:
            raise ValueError(f"Unknown member: {name!r}")
        if caller != "coordinator" and rec.owner != caller:
            raise PermissionError(
                f"Member {caller!r} cannot kill {name!r} (owned by {rec.owner!r})."
            )
        if rec.state == "killed":
            return f"Member {name!r} is already killed."

        lease = await self._lease_for(rec)
        # Two-phase kill: check dirty state before stopping; stop worker before deleting worktree.
        if not force and rec.workspace in ("share", "branch") and rec.worktree_path:
            is_dirty, *_ = await self._workspace_manager.inspect_dirty(lease)
            if is_dirty:
                await self._workspace_manager.cleanup(lease, force=False)

        await self._stop_worker_task(name, new_state="killed")
        cleanup_summary = await self._workspace_manager.cleanup(lease, force=True)
        self._leases.pop(name, None)

        await self._emit("swarm_member_update", rec.to_json())
        await self.post(
            caller,
            f"Killed member {name}. {cleanup_summary}",
            kind="system",
        )
        return cleanup_summary

    async def set_title(self, caller: str, title: str) -> str:
        """Set the swarm title (coordinator-only)."""
        if caller != "coordinator":
            raise PermissionError("Only the coordinator can set the swarm title.")
        cleaned = title.strip()
        if not cleaned:
            raise ValueError("Swarm title must be non-empty.")
        self._state.title = cleaned
        self._save_state()
        await self._emit("swarm_state", self.snapshot().to_json())
        return cleaned

    async def resume_members(
        self,
        caller: str,
        *,
        name: str | None = None,
        note: str | None = None,
    ) -> list[str]:
        """Resume stopped (or named waiting) members with their persisted history."""
        if self._state.status != "active":
            raise ValueError("Swarm is closed.")
        cleaned = (name or "all").strip()
        if cleaned == "all":
            targets = [
                m
                for m in self._state.members.values()
                if m.state == "stopped"
                and (caller == "coordinator" or m.owner == caller)
            ]
        elif cleaned in self._state.members:
            rec = self._state.members[cleaned]
            if rec.state == "killed":
                raise ValueError(f"Cannot resume killed member {cleaned!r}.")
            if caller != "coordinator" and rec.owner != caller:
                raise PermissionError(
                    f"Member {caller!r} cannot resume {cleaned!r} (owned by {rec.owner!r})."
                )
            targets = [rec]
        else:
            base = cleaned.removesuffix("-*")
            prefix = f"{base}-"
            targets = [
                m
                for m in self._state.members.values()
                if m.state == "stopped"
                and m.name.startswith(prefix)
                and m.name[len(prefix) :].isdigit()
                and (caller == "coordinator" or m.owner == caller)
            ]
            if not targets:
                raise ValueError(f"No resumable swarm member matched {cleaned!r}.")

        resumed: list[str] = []
        for rec in targets:
            wake_note = (
                note.strip()
                if note and note.strip()
                else (
                    f"System: Resuming your interrupted task. Continue from your "
                    f"preserved history and call `post_message` with `@{rec.owner} [done] ...` "
                    f"when finished."
                )
            )
            if rec.state == "stopped":
                await self._revive_member(rec.name, wake_note=wake_note)
                resumed.append(rec.name)
            elif rec.state == "waiting":
                await self.post(
                    caller,
                    f"@{rec.name} {wake_note}",
                    kind="message",
                    mentions=(rec.name,),
                )
                resumed.append(rec.name)
        return resumed

    async def stop_all(self) -> None:
        """Cooperatively stop all working/waiting members without deleting worktrees."""
        await self._stop_stall_monitor()
        active_names = [
            m.name
            for m in self._state.members.values()
            if m.state in ("working", "waiting")
        ]
        for member_name in active_names:
            await self._stop_worker_task(member_name, new_state="stopped")
        await self._emit("swarm_state", self.snapshot().to_json())

    async def close(self, *, force: bool = False) -> None:
        """Clean up remaining isolated worktrees, kill remaining members, and close the swarm."""
        await self._stop_stall_monitor()
        alive = [
            m for m in self._state.members.values() if m.state != "killed"
        ]
        if not force:
            for rec in alive:
                if rec.workspace in ("share", "branch") and rec.worktree_path:
                    lease = await self._lease_for(rec)
                    is_dirty, *_ = await self._workspace_manager.inspect_dirty(lease)
                    if is_dirty:
                        await self._workspace_manager.cleanup(lease, force=False)

        for rec in alive:
            lease = await self._lease_for(rec)
            await self._stop_worker_task(rec.name, new_state="killed")
            with suppress(Exception):
                await self._workspace_manager.cleanup(lease, force=force)
            self._leases.pop(rec.name, None)

        self._state.status = "closed"
        self._save_state()
        self.interrupt_coordinator_wait()
        await self._emit("swarm_state", self.snapshot().to_json())

    async def shutdown(self) -> None:
        """Graceful host shutdown: stop active members, persist state, keep worktrees."""
        self.interrupt_coordinator_wait()
        await self.stop_all()
