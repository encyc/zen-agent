"""App-layer wiring for Coding Swarm: SwarmHostCallbacks, dynamic tool mount, and wakeups."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from zenagent.agent import Agent
from zenagent.agent.protocol import AgentTool
from zenagent.app.approval_router import scoped_approval_agent
from zenagent.app.models import ModelManager
from zenagent.app.support import api_key_for, session_id_for
from zenagent.events import AgentEvent
from zenagent.providers.catalog import (
    Model,
    ModelRefError,
    model_ref,
    resolve_model_ref,
)
from zenagent.providers.router import ProviderRouter, RouterConfig
from zenagent.subagent.policy import child_allowed, wrap_worktree_gate
from zenagent.swarm.board import BoardStore
from zenagent.swarm.prompts import build_coordinator_prompt
from zenagent.swarm.runtime import SwarmSession
from zenagent.swarm.store import SwarmStore, swarm_dir
from zenagent.swarm.tools import build_swarm_tools
from zenagent.swarm.types import BoardMessage, MemberRecord
from zenagent.swarm.workspace import SwarmWorkspaceManager
from zenagent.types import Message

if TYPE_CHECKING:
    from zenagent.app.runtime.core import Runtime

__all__ = [
    "SWARM_TOOL_NAMES",
    "AppSwarmBridge",
    "format_swarm_board_event",
    "maybe_drain_swarm_wake",
    "submit_swarm_turn",
]

SWARM_TOOL_NAMES: frozenset[str] = frozenset(
    {"swarm", "post_message", "read_board", "swarm_wait"}
)


def format_swarm_board_event(messages: list[BoardMessage]) -> str:
    """Wrap ``@coordinator`` board messages in a trusted Swarm protocol envelope."""
    lines = [f"[#{msg.seq}] {msg.author}: {msg.text}" for msg in messages]
    body = "\n".join(lines)
    return f"<swarm-board-event>\n{body}\n</swarm-board-event>"


def _wrap_swarm_approval_gate(
    base_gate: Callable[..., Any] | None,
    *,
    member_name: str,
) -> Callable[..., Any] | None:
    if base_gate is None:
        return None
    agent_id = f"swarm:{member_name}"

    async def _gate(
        tool_call: Any, args: dict[str, Any], tool: AgentTool | None = None
    ) -> Any:
        with scoped_approval_agent(agent_id):
            res = base_gate(tool_call, args, tool)
            return await res if inspect.isawaitable(res) else res

    return _gate


def _serialize_worker_event(event: AgentEvent) -> dict[str, Any]:
    payload: dict[str, Any] = {"type": event.type}
    if event.assistant_event is not None and event.assistant_event.delta:
        payload["delta"] = event.assistant_event.delta
    if event.tool_name:
        payload["tool_name"] = event.tool_name
    if event.tool_call_id:
        payload["tool_call_id"] = event.tool_call_id
    if event.args is not None:
        payload["tool_args"] = event.args
    if event.is_error:
        payload["is_error"] = True
    return payload


class AppSwarmBridge:
    """Host bridge connecting ``SwarmSession`` to ``Runtime`` and ``ChatController``."""

    def __init__(
        self,
        runtime: Runtime,
        *,
        chat: Any = None,
    ) -> None:
        self._runtime = runtime
        self._chat: Any = chat
        self._session: SwarmSession | None = None
        self._session_path: Path | None = None
        self._mounted = False
        self._mounted_prompt_suffix = ""
        self._pending_board_wakes: list[BoardMessage] = []
        self._event_listeners: list[Callable[[str, dict[str, Any]], Any]] = []

    def attach_chat(self, chat: Any) -> None:
        self._chat = chat

    @property
    def session(self) -> SwarmSession | None:
        return self._session

    @property
    def active(self) -> bool:
        return self._session is not None and self._session.state.status == "active"

    @property
    def has_working_members(self) -> bool:
        return bool(self._session is not None and self._session.has_working_members())

    def subscribe(
        self, listener: Callable[[str, dict[str, Any]], Any]
    ) -> Callable[[], None]:
        self._event_listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._event_listeners:
                self._event_listeners.remove(listener)

        return unsubscribe

    # -- lifecycle ----------------------------------------------------------

    async def activate(self, objective: str = "") -> str:
        """Activate (or append to) the session's Swarm. Refuses if no model is selected."""
        coord_model = self.get_coordinator_model()
        if not coord_model:
            raise ValueError(
                "Cannot activate /swarm: no model is selected. "
                "Please choose a model first with /model."
            )

        session_path = self._runtime.session.path
        store = SwarmStore(swarm_dir(session_path))
        already_active = (
            self._session is not None and self._session.state.status == "active"
        )

        if not already_active:
            if self._session is not None and self._session.state.status == "closed":
                store.archive_current()
                self._session = None
            else:
                disk_state = store.load_state()
                if disk_state is not None and disk_state.status == "closed":
                    store.archive_current()

            self._session = SwarmSession(
                swarm_id=session_path.stem,
                base_dir=self._runtime.cwd,
                store=store,
                board=BoardStore(store.board_path),
                workspace_manager=SwarmWorkspaceManager(),
                callbacks=self,
            )
            self._session_path = session_path

        assert self._session is not None
        self._mount_coordinator()
        await self.on_swarm_event("swarm_state", self._session.snapshot().to_json())

        cleaned = objective.strip()
        if cleaned:
            await self._session.post("user", cleaned, kind="objective")
            if already_active:
                return f"Swarm active ({self._session.state.swarm_id}): added objective."
            return f"Swarm activated ({self._session.state.swarm_id}): {cleaned}"
        return f"Swarm activated ({self._session.state.swarm_id})."

    def restore_if_present(self) -> bool:
        """Restore a persisted Swarm for the current session, if any."""
        session = getattr(self._runtime, "_session", None)
        session_path = session.path if session is not None else None
        if self._session_path != session_path:
            self._pending_board_wakes.clear()
            self._unmount_coordinator()
            self._session = None
            self._session_path = session_path

        if session_path is None:
            return False

        store = SwarmStore(swarm_dir(session_path))
        disk_state = store.load_state()
        if disk_state is None:
            self._pending_board_wakes.clear()
            self._unmount_coordinator()
            self._session = None
            return False

        if self._session is None:
            self._session = SwarmSession(
                swarm_id=disk_state.swarm_id or session_path.stem,
                base_dir=self._runtime.cwd,
                store=store,
                board=BoardStore(store.board_path),
                workspace_manager=SwarmWorkspaceManager(),
                callbacks=self,
            )
            self._session_path = session_path
        if self._session.state.status == "active":
            self._mount_coordinator()
            return True
        self._unmount_coordinator()
        return False

    def status_text(self) -> str:
        """Return a human-readable summary of the current session's Swarm."""
        if self._session is None:
            return "No active swarm in this session."
        st = self._session.state
        label = st.title or st.swarm_id
        members = list(st.members.values())
        head = self._session.board.head_seq()
        lines = [f"Swarm [{st.status}] {label} · {len(members)} members · {head} board posts"]
        for rec in members:
            branch = f" ({rec.branch})" if rec.branch else ""
            lines.append(
                f"  - {rec.name}: {rec.state} · {rec.model} · {rec.workspace}{branch}"
            )
        return "\n".join(lines)

    async def stop_all(self) -> str:
        """Cooperatively stop all working/waiting members without deleting worktrees."""
        if self._session is None or self._session.state.status != "active":
            return "No active swarm to stop."
        await self._session.stop_all()
        return "Stopped all active swarm members. Board and worktrees are preserved."

    async def resume_members(self, *, name: str | None = None) -> str:
        """Resume stopped swarm members with their persisted history."""
        if self._session is None or self._session.state.status != "active":
            return "No active swarm to resume."
        try:
            resumed = await self._session.resume_members("coordinator", name=name)
        except (ValueError, PermissionError) as exc:
            return str(exc)
        if not resumed:
            return "No stopped swarm members to resume."
        return f"Resumed swarm members: {', '.join(resumed)}."

    async def close(self, *, force: bool = False) -> str:
        """Close the active Swarm, unmount Coordinator tools, and keep board read-only."""
        if self._session is None:
            return "No swarm to close."
        if self._session.state.status == "closed":
            self._unmount_coordinator()
            return "Swarm is already closed."
        await self._session.close(force=force)
        self._pending_board_wakes.clear()
        self._unmount_coordinator()
        return "Swarm closed. Tools unmounted; board history preserved read-only."

    def interrupt_coordinator_wait(self) -> None:
        """Wake the Coordinator out of ``swarm_wait`` without stopping workers."""
        if self._session is not None:
            self._session.interrupt_coordinator_wait()

    async def shutdown(self) -> None:
        """Graceful host shutdown: stop active workers and persist state."""
        self._pending_board_wakes.clear()
        if self._session is not None and self._session.state.status == "active":
            await self._session.shutdown()

    # -- coordinator mount/unmount ------------------------------------------

    def sync_coordinator_mount(self) -> None:
        """Idempotently re-apply Coordinator tools and prompt when Swarm is active."""
        if self.active:
            self._mount_coordinator()

    def _mount_coordinator(self) -> None:
        if self._session is None or not hasattr(self._runtime, "agent"):
            return
        agent = self._runtime.agent
        base = [t for t in agent.tools if t.name not in SWARM_TOOL_NAMES]
        swarm_tools = build_swarm_tools(self._session, caller="coordinator")
        agent.tools = [*base, *swarm_tools]

        if self._mounted and self._mounted_prompt_suffix:
            self._strip_mounted_prompt()
        block = build_coordinator_prompt(
            self._session,
            router_config=getattr(self._runtime.user_config, "router", None),
        )
        suffix = f"\n\n{block}"
        agent.system_prompt = f"{agent.system_prompt}{suffix}"
        self._mounted_prompt_suffix = suffix
        self._mounted = True

    def _strip_mounted_prompt(self) -> None:
        if not self._mounted_prompt_suffix or not hasattr(self._runtime, "agent"):
            return
        agent = self._runtime.agent
        if agent.system_prompt.endswith(self._mounted_prompt_suffix):
            agent.system_prompt = agent.system_prompt[: -len(self._mounted_prompt_suffix)]
        elif self._mounted_prompt_suffix in agent.system_prompt:
            agent.system_prompt = agent.system_prompt.replace(
                self._mounted_prompt_suffix, "", 1
            )
        self._mounted_prompt_suffix = ""

    def _unmount_coordinator(self) -> None:
        if hasattr(self._runtime, "agent"):
            agent = self._runtime.agent
            agent.tools = [t for t in agent.tools if t.name not in SWARM_TOOL_NAMES]
            self._strip_mounted_prompt()
        self._mounted = False

    # -- SwarmHostCallbacks -------------------------------------------------

    def get_router_config(self) -> RouterConfig:
        return getattr(self._runtime.user_config, "router", RouterConfig())

    def get_coordinator_model(self) -> str | None:
        agent = getattr(self._runtime, "agent", None)
        model = getattr(agent, "model", None) or getattr(self._runtime, "model", None)
        if model is None:
            return None
        return model_ref(model)

    def set_coordinator_model(self, model_spec: str) -> None:
        result = ModelManager(self._runtime).switch(model_spec)
        if not result.ok:
            raise ValueError(result.reason or f"Failed to switch model to {model_spec!r}.")

    def get_coordinator_messages(self) -> list[Message]:
        agent = getattr(self._runtime, "agent", None)
        if agent is None:
            return []
        return list(agent.messages)

    def list_models(self, *, all: bool = False) -> list[dict[str, Any]]:
        entries = ModelManager(self._runtime).entries()
        out: list[dict[str, Any]] = []
        for entry in entries:
            if not all and not entry.available:
                continue
            out.append(
                {
                    "ref": f"{entry.provider}/{entry.id}",
                    "provider": entry.provider,
                    "id": entry.id,
                    "reasoning": entry.reasoning,
                    "context_window": entry.context_window,
                    "available": entry.available,
                    "current": entry.current,
                }
            )
        return out

    def _resolve_model_and_key(self, model_spec: str) -> tuple[Model, str]:
        agent = getattr(self._runtime, "agent", None)
        current_model = getattr(agent, "model", None) or getattr(self._runtime, "model", None)
        if current_model is not None and model_ref(current_model) == model_spec:
            key = getattr(agent, "api_key", "") or (
                api_key_for(self._runtime.catalog, current_model) or ""
            )
            return current_model, key
        try:
            resolved = resolve_model_ref(self._runtime.catalog, model_spec)
        except ModelRefError as exc:
            raise ValueError(str(exc)) from exc
        api_key = api_key_for(self._runtime.catalog, resolved)
        if api_key is None:
            raise ValueError(f"no API key for {resolved.provider}/{resolved.id}")
        return resolved, api_key

    def resolve_model(self, model_spec: str) -> str:
        resolved, _ = self._resolve_model_and_key(model_spec)
        return model_ref(resolved)

    def resolve_worker_route(
        self,
        model_spec: str | None,
        tier: str | None,
        *,
        fallback_model_ref: str,
        strict: bool = False,
    ) -> tuple[str, str, str]:
        """Resolve a worker model via the live ProviderRouter.

        Returns ``(resolved_model_ref, effective_tier, route_fallback)``.
        ``effective_tier`` is set only when the tier actually applied
        (``source == "tier"``); ``route_fallback`` is ``"<tier>:<reason>"``
        when a requested tier fell back, else ``""``.
        """
        fallback_model, fallback_key = self._resolve_model_and_key(
            fallback_model_ref
        )
        router_cfg = getattr(
            self._runtime.user_config, "router", RouterConfig()
        )
        decision = ProviderRouter.resolve(
            catalog=self._runtime.catalog,
            config=router_cfg,
            fallback_model=fallback_model,
            fallback_api_key=fallback_key,
            explicit_model=model_spec or "",
            tier=tier or "",
            strict=strict,
        )
        resolved_ref = model_ref(decision.model)
        effective_tier = (
            decision.requested_tier if decision.source == "tier" else ""
        ) or ""
        fallback = (
            f"{decision.requested_tier}:{decision.fallback_reason}"
            if decision.fallback_reason and decision.requested_tier
            else ""
        )
        return resolved_ref, effective_tier, fallback

    def is_read_only(self) -> bool:
        return self._runtime.mode == "plan"

    def create_worker_agent(
        self,
        member: MemberRecord,
        *,
        system_prompt: str,
        tools: list[AgentTool],
        messages: list[Message],
    ) -> Agent:
        worker_model, worker_key = self._resolve_model_and_key(member.model)
        worker_thinking = "medium" if worker_model.reasoning else "off"

        source_tools = (
            list(self._runtime._base_tools)
            if self._runtime._base_tools
            else [t for t in self._runtime.agent.tools if t.name not in SWARM_TOOL_NAMES]
        )
        # Reuse subagent/policy.py denylist (ask, rewind, checkpoint*, todo, subagent*).
        # auto=True preserves write tools so ask-mode workers route through ApprovalRouter;
        # plan mode restricts to read-only tools.
        allow_writes = not self.is_read_only()
        filtered = [
            tool
            for tool in source_tools
            if tool.name not in SWARM_TOOL_NAMES
            and child_allowed(tool, auto=allow_writes)
        ]
        worker_tools = [*filtered, *tools]

        base_gate = self._runtime.agent.before_tool_call
        if base_gate is None and self._runtime.gate is not None:
            base_gate = self._runtime.gate.before_tool_call
        if member.workspace in ("share", "branch") and member.worktree_path:
            base_gate = wrap_worktree_gate(base_gate, Path(member.worktree_path))
        worker_gate = _wrap_swarm_approval_gate(base_gate, member_name=member.name)

        worker = Agent(
            model=worker_model,
            system_prompt=system_prompt,
            tools=worker_tools,
            api_key=worker_key,
            messages=list(messages),
            thinking=worker_thinking,
            session_id=session_id_for(worker_model),
            stream_fn=self._runtime.agent.stream_fn,
            before_tool_call=worker_gate,
            after_tool_call=self._runtime.agent.after_tool_call,
            retries=self._runtime.agent.retries,
        )

        async def _forward_event(event: AgentEvent) -> None:
            await self.on_swarm_event(
                "swarm_member_stream",
                {"member": member.name, "event": _serialize_worker_event(event)},
            )

        worker.subscribe(_forward_event)
        return worker

    async def on_coordinator_wake(self, messages: list[BoardMessage]) -> None:
        if not messages:
            return
        self._pending_board_wakes.extend(messages)
        self.drain_coordinator_wake()

    def drain_coordinator_wake(self, *, after_turn: bool = False) -> bool:
        """Deliver queued ``@coordinator`` board events as a trusted envelope when idle.

        When ``after_turn=True`` (called from ``ChatController._run()`` teardown),
        skip auto-draining if the turn ended abnormally (aborted/errored); a fresh
        ``on_coordinator_wake()`` while idle still wakes the Coordinator.
        """
        if not self._pending_board_wakes or self._chat is None:
            return False
        if self._chat.busy:
            return False
        agent = getattr(self._runtime, "agent", None)
        if agent is None or agent.is_streaming:
            return False
        if after_turn and agent.termination not in (None, "stop"):
            return False
        batch = list(self._pending_board_wakes)
        self._pending_board_wakes.clear()
        envelope = format_swarm_board_event(batch)
        if not submit_swarm_turn(self._chat, envelope):
            self._pending_board_wakes[:0] = batch
            return False
        return True

    async def on_swarm_event(self, event_type: str, payload: dict[str, Any]) -> None:
        for listener in list(self._event_listeners):
            with suppress(Exception):
                res = listener(event_type, payload)
                if inspect.isawaitable(res):
                    await res


def submit_swarm_turn(chat: Any, text: str) -> bool:
    """Start a Coordinator turn for a trusted ``<swarm-board-event>`` when idle."""
    if chat._running or chat._compacting or chat._task is not None:
        return False
    chat._running = True
    chat._task = asyncio.create_task(chat._run(text))
    return True


def maybe_drain_swarm_wake(chat: Any, termination: str | None) -> None:
    """Drain queued ``@coordinator`` wakes after a clean turn finishes."""
    if chat._task is None and termination == "stop":
        swarm = getattr(chat.runtime, "swarm", None)
        if swarm is not None:
            swarm.drain_coordinator_wake(after_turn=True)
