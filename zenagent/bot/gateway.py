"""Local Bot Gateway main loop: ingress, concurrency, resident slots, and lifecycle.

Implements design spec §§5.1, 5.3, 6.1, 6.2, 10, and 11.2.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from zenagent.app import ChatController, PermissionBroker, prepare, usage_total
from zenagent.app.permissions import tool_is_read_only
from zenagent.app.runtime.slot_registry import SlotRegistry
from zenagent.bot.approvals import ApprovalService, LocalControlPlane
from zenagent.bot.delegation import (
    DELEGATE_TOOL_NAME,
    DelegationContext,
    make_delegate_to_bot_tool,
)
from zenagent.bot.protocol import (
    CardSection,
    ChannelAdapter,
    ChannelCapabilities,
    ChannelHealth,
    DeliveryReceipt,
    DeliveryTarget,
    ExternalSender,
    InboundEnvelope,
    InteractionCallback,
    OutboundEnvelope,
    RichCardIR,
    TextBlock,
)
from zenagent.bot.quota import QuotaGuard
from zenagent.bot.router import (
    BotRouter,
    RouteMatch,
    SlashCommand,
    format_prompt_envelope,
    parse_slash_command,
    session_transcript_path,
)
from zenagent.bot.spec import (
    BotSpec,
    BotSpecChange,
    BotSpecWatcher,
    ChannelBindingSpec,
    build_runtime_config,
    compose_before_tool_hooks,
)
from zenagent.bot.store import BotStore, PermissionDecision
from zenagent.bot.streaming import AdaptiveThrottler
from zenagent.bot.triggers import TriggerEnvelope, TriggerScheduler
from zenagent.events import AbortToken, AgentEvent

logger = logging.getLogger(__name__)

WARM_S = 900.0
DEFAULT_DATA_DIR = Path("~/.zenagent/bot")


@dataclass
class BotSlot:
    """Resident runtime slot managed by :class:`SlotRegistry`."""

    key: str
    root: Path
    project_key: str
    session_path: str
    bot_id: str
    busy: bool = False
    pinned: bool = False
    last_used_at: float = field(default_factory=time.monotonic)
    runtime: Any = None
    broker: PermissionBroker | None = None
    chat: ChatController | None = None
    model_override: str | None = None
    #: Mutable holder for the active delegated-turn context (per session lock).
    delegation_ctx: dict[str, Any] = field(default_factory=dict)
    #: Unattended policy this slot was assembled under (``None`` = human).
    unattended_policy: str | None = None
    #: Per-slot delegation context holder (set when delegate_to_bot is allowed).
    delegation_holder: _DelegationHolder | None = None
    #: Saved before_tool_call / read_only while an unattended policy is active.
    policy_prev_hook: Any = None
    policy_prev_read_only: bool | None = None
    #: Runtime gate mode saved while an unattended policy is active.
    policy_prev_mode: str | None = None
    #: Inner gate read_only saved across an ask_approval mode switch.
    policy_prev_gate_read_only: bool | None = None
    #: Usage total last written to usage_daily for this slot.
    usage_recorded: tuple[int, int, float] | None = None
    #: BotSpec snapshot this slot was built against; used to invalidate warm slots on reload.
    spec_snapshot: BotSpec | None = None

    async def close(self) -> None:
        """Release runtime resources held by this slot."""
        rt = self.runtime
        self.runtime = None
        self.chat = None
        self.broker = None
        if rt is not None and hasattr(rt, "close"):
            res = rt.close()
            if asyncio.iscoroutine(res):
                await res


@dataclass
class TurnContext:
    """Execution context handed to a ``turn_runner`` (or the default runtime runner)."""

    spec: BotSpec
    channel: ChannelBindingSpec
    envelope: InboundEnvelope
    session_key: str
    prompt: str
    trace_id: str
    slot: BotSlot
    throttler: AdaptiveThrottler
    abort_token: AbortToken
    confirm_callback: Callable[[str, dict[str, Any], Any], Awaitable[PermissionDecision]]
    #: Trigger envelope for unattended runs (``None`` for human IM turns).
    trigger_envelope: TriggerEnvelope | None = None
    #: Effective unattended policy inherited by delegated child turns.
    unattended_policy: str | None = None
    deadline_monotonic: float | None = None
    token_budget: int | None = None
    call_chain: tuple[str, ...] = ()
    root_session_key: str = ""

    async def emit(self, event: AgentEvent) -> DeliveryReceipt | None:
        """Forward an ``AgentEvent`` to the turn's ``AdaptiveThrottler``."""
        return await self.throttler.on_event(event)


SlotFactory = Callable[[BotSpec, str, Path], Awaitable[BotSlot]]
TurnRunner = Callable[[TurnContext], Awaitable[None]]


@dataclass
class _QueuedTurn:
    match: RouteMatch
    envelope: InboundEnvelope
    prompt: str
    trace_id: str
    sender_uid: str
    role: str


@dataclass
class _SessionState:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pending: deque[_QueuedTurn] = field(default_factory=deque)
    worker: asyncio.Task[None] | None = None
    active_sender_uid: str | None = None
    abort_token: AbortToken | None = None
    active_slot: BotSlot | None = None


def _build_target(envelope: InboundEnvelope, channel: ChannelBindingSpec) -> DeliveryTarget:
    raw_wh = envelope.raw_metadata.get("session_webhook")
    return DeliveryTarget(
        channel_id=channel.id,
        chat_id=envelope.chat_id,
        thread_id=envelope.thread_id,
        reply_to_message_id=envelope.message_id or None,
        ephemeral_webhook=str(raw_wh) if isinstance(raw_wh, str) and raw_wh else None,
    )


async def _default_slot_factory(
    spec: BotSpec,
    session_key: str,
    session_path: Path,
) -> BotSlot:
    session_path.parent.mkdir(parents=True, exist_ok=True)
    _, options = build_runtime_config(spec, session_path=session_path)
    prepared = await prepare(options, views=True)
    root = Path(options.root or ".").expanduser().resolve()
    return BotSlot(
        key=session_key,
        root=root,
        project_key=f"{spec.metadata.tenant_id}:{spec.metadata.project_id}",
        session_path=str(session_path.expanduser().resolve()),
        bot_id=spec.metadata.id,
        runtime=prepared.runtime,
        broker=prepared.broker,
        chat=prepared.chat,
    )


async def _default_turn_runner(ctx: TurnContext) -> None:
    if ctx.spec.runtime.model is None and ctx.slot.model_override is None:
        await ctx.throttler.on_event(
            AgentEvent(
                type="agent_end",
                termination="error",
                detail="该 Bot 尚未选择模型，请在输入框左下角选择模型后重试。",
            )
        )
        return
    chat = ctx.slot.chat
    runtime = ctx.slot.runtime
    if chat is None or runtime is None:
        raise RuntimeError(
            "BotSlot has no runtime/chat attached; provide a slot_factory or turn_runner"
        )
    pending_tasks: set[asyncio.Task[Any]] = set()

    def _on_event(event: AgentEvent) -> None:
        task = asyncio.create_task(ctx.throttler.on_event(event))
        pending_tasks.add(task)
        task.add_done_callback(pending_tasks.discard)

    unsub = runtime.agent.subscribe(_on_event)
    image_blocks = [
        block
        for block in getattr(ctx.envelope, "content_blocks", ())
        if getattr(block, "kind", None) == "image"
    ]
    from zenagent.usage_hook import usage_scope

    try:
        with usage_scope(
            source="bot",
            session_id=ctx.session_key,
            bot_id=ctx.spec.metadata.id,
        ):
            if image_blocks:
                from zenagent.attachments import (
                    read_image_argument,
                    read_image_data_url,
                )

                loaded_images = []
                for block in image_blocks:
                    url = getattr(block, "url", None)
                    file_path = getattr(block, "file_path", None)
                    try:
                        if isinstance(url, str) and url.startswith("data:"):
                            loaded_images.append(read_image_data_url(url))
                        elif isinstance(file_path, str) and file_path:
                            loaded_images.append(read_image_argument(Path(file_path)))
                    except (OSError, ValueError):
                        logger.warning("Failed to load bot image attachment")
                submitted = (
                    chat.submit(ctx.prompt, images=loaded_images)
                    if loaded_images
                    else chat.submit(ctx.prompt)
                )
            else:
                submitted = chat.submit(ctx.prompt)
            if asyncio.iscoroutine(submitted):
                await submitted
            abort_waiter = asyncio.create_task(ctx.abort_token.wait())
            idle_waiter = asyncio.create_task(chat.wait_for_idle())
            done, pending = await asyncio.wait(
                {abort_waiter, idle_waiter},
                timeout=float(ctx.spec.runtime.turn_timeout_sec),
                return_when=asyncio.FIRST_COMPLETED,
            )
        if abort_waiter in done or not done:
            chat.abort()
            await idle_waiter
        for task in pending:
            task.cancel()
        if pending_tasks:
            await asyncio.gather(*list(pending_tasks), return_exceptions=True)
    finally:
        unsub()


class _DelegationHolder:
    """Mutable per-slot view of the in-flight delegation context."""

    def __init__(self, default_ctx: DelegationContext) -> None:
        self.default_ctx: DelegationContext = default_ctx
        self.ctx: DelegationContext | None = None

    def active(self) -> DelegationContext:
        return self.ctx if self.ctx is not None else self.default_ctx


class _DelegateToolShim:
    """Tool gateway implementation forwarding to ``BotGateway.run_delegated_turn``."""

    def __init__(self, gateway: BotGateway) -> None:
        self._gateway = gateway

    async def run_delegated_turn(
        self,
        *,
        target_spec: BotSpec,
        parent_spec: BotSpec,
        prompt: str,
        session_key: str,
        ctx: DelegationContext,
        timeout_sec: float,
        token_budget: int,
        abort: Any,
    ) -> dict[str, Any]:
        return await self._gateway.run_delegated_turn(
            target_spec=target_spec,
            parent_spec=parent_spec,
            prompt=prompt,
            session_key=session_key,
            ctx=ctx,
            timeout_sec=timeout_sec,
            token_budget=token_budget,
            abort=abort,
        )


_PEER_ROSTER_START = "<!-- zen-peer-roster:start -->"
_PEER_ROSTER_END = "<!-- zen-peer-roster:end -->"


def _delegation_allowed(spec: BotSpec) -> bool:
    caps = spec.capabilities
    if DELEGATE_TOOL_NAME in caps.tools_deny:
        return False
    return caps.tools_allow is None or DELEGATE_TOOL_NAME in caps.tools_allow


def _build_peer_roster_block(spec: BotSpec, peers: Sequence[BotSpec]) -> str:
    """Format enabled same-tenant peer bots for system-prompt discovery."""
    lines: list[str] = []
    for peer in peers:
        if peer.metadata.id == spec.metadata.id:
            continue
        if not peer.metadata.enabled:
            continue
        if peer.metadata.tenant_id != spec.metadata.tenant_id:
            continue
        parts = [f"- id: `{peer.metadata.id}`", f"name: {peer.metadata.name}"]
        if peer.metadata.description:
            parts.append(f"description: {peer.metadata.description}")
        if peer.capabilities.skills.enabled:
            skills = list(peer.capabilities.skills.allow or ())
            if skills:
                parts.append(f"skills: {', '.join(skills)}")
        lines.append(" | ".join(parts))
    if not lines:
        return ""
    return (
        f"{_PEER_ROSTER_START}\n"
        "You can delegate specialized tasks to these peer bots using `delegate_to_bot`:\n"
        + "\n".join(lines)
        + f"\n{_PEER_ROSTER_END}"
    )


def _strip_peer_roster(prompt: str) -> str:
    start = prompt.find(_PEER_ROSTER_START)
    if start == -1:
        return prompt
    end = prompt.find(_PEER_ROSTER_END, start)
    if end == -1:
        return prompt[:start].rstrip()
    before = prompt[:start].rstrip()
    after = prompt[end + len(_PEER_ROSTER_END) :].lstrip()
    if before and after:
        return f"{before}\n\n{after}"
    return before or after


def _inject_peer_roster(slot: BotSlot, gateway: BotGateway, spec: BotSpec) -> None:
    """Idempotently inject or remove the peer bot roster in ``agent.system_prompt``."""
    runtime = slot.runtime
    if runtime is None:
        return
    agent = getattr(runtime, "agent", None)
    if agent is None or not hasattr(agent, "system_prompt"):
        return
    base = _strip_peer_roster(str(agent.system_prompt or ""))
    if not _delegation_allowed(spec):
        agent.system_prompt = base
        return
    block = _build_peer_roster_block(spec, gateway.router.list_bots())
    if not block:
        agent.system_prompt = base
        return
    agent.system_prompt = f"{base}\n\n{block}" if base else block


def _install_delegation_tool(
    slot: BotSlot,
    gateway: BotGateway,
    spec: BotSpec,
    *,
    root_session_key: str,
    unattended_policy: str | None = None,
) -> None:
    """Attach one ``delegate_to_bot`` tool bound to ``slot.delegation_holder``."""
    _inject_peer_roster(slot, gateway, spec)
    runtime = slot.runtime
    if runtime is None or getattr(runtime, "agent", None) is None:
        return
    if not _delegation_allowed(spec):
        return
    default_ctx = DelegationContext(
        trace_id="",
        root_session_key=root_session_key,
        call_chain=(spec.metadata.id,),
        max_hops=int(spec.governance.delegation.max_hops),
        deadline_monotonic=time.monotonic() + float(spec.runtime.turn_timeout_sec),
        remaining_token_budget=int(spec.governance.budget.max_tokens_per_run),
        unattended_policy=unattended_policy,
    )
    if slot.delegation_holder is None:
        slot.delegation_holder = _DelegationHolder(default_ctx)
    else:
        slot.delegation_holder.default_ctx = default_ctx
    holder = slot.delegation_holder
    base = [t for t in runtime.agent.tools if t.name != DELEGATE_TOOL_NAME]
    tool = make_delegate_to_bot_tool(
        _DelegateToolShim(gateway),
        spec,
        holder.active(),
        ctx_provider=holder.active,
    )
    runtime.agent.tools = [*base, tool]


def _make_readonly_policy_hook(policy: str):
    """Block every non-read-only tool with an explicit unattended reason."""

    async def _hook(tool_call: Any, arguments: dict[str, Any], tool: Any = None):
        name = getattr(tool_call, "name", None) or str(tool_call)
        if tool_is_read_only(name, tool, arguments):
            return None
        return {
            "block": True,
            "reason": (
                f"unattended trigger policy={policy!r} blocks write/exec tool {name!r}; "
                "only read-only tools are allowed"
            ),
        }

    return _hook


class _NullAdapter:
    """No-op adapter used for internal delegated turns with no live channel."""

    channel_type = "mock"
    account_id = "delegation"
    capabilities = ChannelCapabilities()

    async def send(self, envelope: OutboundEnvelope) -> DeliveryReceipt:
        return DeliveryReceipt(status="ok", message_id=envelope.target_message_id or "null")

    async def health(self) -> ChannelHealth:
        return ChannelHealth(status="healthy")

    async def start(self, on_message: Any, on_interaction: Any) -> None:
        return None

    async def stop(self) -> None:
        return None


def _reload_slot_runtimes(slots: Any) -> bool:
    """Reload providers into every live slot runtime; True if any deferred."""
    from zenagent.app.runtime.provider_reload import (
        is_pending_provider_rebind,
        reload_providers,
    )

    pending = False
    for slot in list(slots.values()):
        runtime = getattr(slot, "runtime", None)
        if runtime is None:
            continue
        try:
            reload_providers(runtime)
        except (OSError, ValueError):
            continue
        pending = pending or is_pending_provider_rebind(runtime)
    return pending


class BotGateway:
    """Local Bot Gateway orchestrating adapters, routing, slots, streaming, and approvals."""

    WARM_S = WARM_S

    def __init__(
        self,
        bots: Sequence[BotSpec] = (),
        *,
        store: BotStore | None = None,
        data_dir: Path | str | None = None,
        approval_service: ApprovalService | None = None,
        control_plane: LocalControlPlane | None = None,
        spec_watcher: BotSpecWatcher | None = None,
        slot_factory: SlotFactory | None = None,
        turn_runner: TurnRunner | None = None,
        role_resolver: Callable[[str, str], Sequence[str]] | None = None,
        event_listener: Callable[[dict[str, Any]], None] | None = None,
        warm_s: float = WARM_S,
        reap_interval_sec: float = 60.0,
        watch_interval_sec: float = 2.0,
        shutdown_grace_sec: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._data_dir = Path(data_dir or DEFAULT_DATA_DIR).expanduser()
        self._store = store or BotStore(self._data_dir / "gateway.db")
        self._router = BotRouter(bots, data_dir=self._data_dir)
        self._adapters: dict[str, ChannelAdapter] = {}
        self._slots: SlotRegistry[BotSlot] = SlotRegistry()
        self._sessions: dict[str, _SessionState] = {}
        self._role_resolver = role_resolver
        self._event_listener = event_listener
        self._approvals = approval_service or ApprovalService(
            self._store,
            adapter_resolver=self.get_adapter,
            role_resolver=role_resolver,
        )
        self._approvals.set_adapter_resolver(self.get_adapter)
        self._control_plane = control_plane
        self._spec_watcher = spec_watcher
        self._slot_factory = slot_factory or _default_slot_factory
        self._turn_runner = turn_runner or _default_turn_runner
        self._warm_s = max(0.0, warm_s)
        self._reap_interval_sec = max(0.05, reap_interval_sec)
        self._watch_interval_sec = max(0.05, watch_interval_sec)
        self._shutdown_grace_sec = max(0.0, shutdown_grace_sec)
        self._clock = clock

        self._started = False
        self._stopping = False
        self._bg_tasks: list[asyncio.Task[None]] = []
        self._model_overrides: dict[str, str] = {}
        self._quota = QuotaGuard(self._store)
        self._trigger_scheduler: TriggerScheduler | None = None
        self._triggers_enabled = True

    @property
    def store(self) -> BotStore:
        return self._store

    @property
    def router(self) -> BotRouter:
        return self._router

    @property
    def approvals(self) -> ApprovalService:
        return self._approvals

    @property
    def slots(self) -> SlotRegistry[BotSlot]:
        return self._slots

    @property
    def adapters(self) -> dict[str, ChannelAdapter]:
        return dict(self._adapters)

    def register_adapter(self, adapter: ChannelAdapter) -> None:
        """Register a ``ChannelAdapter`` keyed by ``adapter.account_id``."""
        self._adapters[adapter.account_id] = adapter

    def get_adapter(self, account_id: str) -> ChannelAdapter | None:
        return self._adapters.get(account_id)

    @property
    def quota(self) -> QuotaGuard:
        return self._quota

    @property
    def trigger_scheduler(self) -> TriggerScheduler | None:
        return self._trigger_scheduler

    def attach_trigger_scheduler(self, scheduler: TriggerScheduler) -> None:
        """Use a caller-built scheduler (tests, CLI) instead of the default one."""
        self._trigger_scheduler = scheduler

    def disable_triggers(self) -> None:
        self._triggers_enabled = False

    def set_event_listener(self, listener: Callable[[dict[str, Any]], None] | None) -> None:
        """Attach or replace the structured runtime event listener."""
        self._event_listener = listener

    def _emit_event(self, kind: str, **payload: Any) -> None:
        listener = self._event_listener
        if listener is None:
            return
        try:
            listener({"kind": kind, **payload})
        except Exception:
            logger.debug("event_listener raised for kind=%s", kind, exc_info=True)

    # ------------------------------------------------------------- lifecycle

    async def start(self) -> None:
        """Start recovery, pollers, control plane, adapters, and background maintenance."""
        if self._started:
            return
        self._stopping = False
        self._started = True

        if self._spec_watcher is not None:
            self.reload_specs()

        await self._approvals.recover_orphaned_tickets()
        self._approvals.start_poller()

        if self._control_plane is not None:
            await self._control_plane.start()

        for adapter in self._adapters.values():
            await adapter.start(self.handle_inbound, self.handle_interaction)

        self._bg_tasks.append(asyncio.create_task(self._reap_loop(), name="bot-slot-reaper"))
        if self._spec_watcher is not None:
            self._bg_tasks.append(asyncio.create_task(self._watch_loop(), name="bot-spec-watcher"))
        if self._triggers_enabled:
            if self._trigger_scheduler is None:
                self._trigger_scheduler = TriggerScheduler(
                    self._router.list_bots(), self._store, self
                )
            await self._trigger_scheduler.start()

    async def stop(self, *, grace_sec: float | None = None) -> None:
        """Gracefully drain active turns, cancel stragglers, and release all resources."""
        if not self._started and self._stopping:
            return
        self._stopping = True
        timeout = self._shutdown_grace_sec if grace_sec is None else max(0.0, grace_sec)

        active_workers = [
            st.worker
            for st in self._sessions.values()
            if st.worker is not None and not st.worker.done()
        ]
        if active_workers:
            _, pending = await asyncio.wait(active_workers, timeout=timeout)
            if pending:
                for st in self._sessions.values():
                    if st.abort_token is not None:
                        st.abort_token.abort()
                    if st.active_slot is not None and st.active_slot.chat is not None:
                        st.active_slot.chat.abort()
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)

        if self._trigger_scheduler is not None:
            await self._trigger_scheduler.stop()

        for bg in self._bg_tasks:
            bg.cancel()
        if self._bg_tasks:
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        self._bg_tasks.clear()

        await self._approvals.stop_poller()

        for adapter in self._adapters.values():
            try:
                await adapter.stop()
            except Exception:
                logger.warning("adapter %s stop failed", adapter.account_id, exc_info=True)

        if self._control_plane is not None:
            await self._control_plane.stop()

        await self._slots.close_all()
        self._started = False

    async def status(self) -> dict[str, Any]:
        """Return a JSON-serializable runtime snapshot for ``/status`` and CLI."""
        adapter_health: dict[str, dict[str, Any]] = {}
        for account_id, adapter in self._adapters.items():
            try:
                h = await adapter.health()
                adapter_health[account_id] = {
                    "channel_type": adapter.channel_type,
                    "status": h.status,
                    "detail": h.detail,
                }
            except Exception as exc:  # noqa: BLE001
                adapter_health[account_id] = {
                    "channel_type": adapter.channel_type,
                    "status": "disconnected",
                    "detail": str(exc),
                }
            self._emit_event(
                "channel_health",
                account_id=account_id,
                **adapter_health[account_id],
            )
        pending_tickets = self._store.list_tickets(state="pending")
        return {
            "running": self._started and not self._stopping,
            "bots": [b.metadata.id for b in self._router.list_bots()],
            "adapters": adapter_health,
            "active_slots": len(self._slots),
            "pending_tickets": len(pending_tickets),
            "triggers": (
                [t["trigger_id"] for t in self._trigger_scheduler.list_triggers()]
                if self._trigger_scheduler is not None
                else []
            ),
        }

    # ---------------------------------------------------- hot reload & reap

    def reload_specs(self) -> list[BotSpecChange]:
        """Poll ``BotSpecWatcher`` and update the router without interrupting live turns."""
        if self._spec_watcher is None:
            return []
        changes = self._spec_watcher.poll()
        for ch in changes:
            if ch.kind in ("added", "updated") and ch.spec is not None:
                self._router.register_bot(ch.spec)
            elif ch.kind == "removed" and ch.spec is not None:
                self._router.remove_bot(ch.spec.metadata.id)
        return changes

    def reload_providers(self) -> bool:
        """Hot-reload ``[router]``/catalog into every live bot slot runtime.

        Returns ``True`` when any slot deferred its rebind because it is
        mid-stream (the pending rebind is applied automatically on idle by
        :func:`zenagent.app.runtime.provider_reload.apply_pending_provider_rebind`).
        """
        return _reload_slot_runtimes(self._slots)

    async def reap_idle_slots(self) -> list[str]:
        """Close and drop resident slots idle longer than ``warm_s``."""
        now = self._clock()
        reaped: list[str] = []
        for key, slot in list(self._slots.items()):
            if slot.busy or slot.pinned:
                continue
            if (now - slot.last_used_at) >= self._warm_s:
                await self._slots.drop(key)
                reaped.append(key)
        return reaped

    async def _reap_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self._reap_interval_sec)
                await self.reap_idle_slots()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("slot reaper iteration failed", exc_info=True)

    async def _watch_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self._watch_interval_sec)
                self.reload_specs()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("spec watcher iteration failed", exc_info=True)

    # ----------------------------------------------------------- interaction

    async def handle_interaction(self, callback: InteractionCallback) -> None:
        """Process an interactive callback from any registered adapter."""
        if self._stopping:
            return
        if not self._store.record_event_if_new(
            callback.channel_type,
            callback.account_id,
            f"cb:{callback.callback_id}",
        ):
            return
        if callback.action_type.startswith("approval."):
            result = await self._approvals.handle_interaction(callback)
            if result.ticket is not None and (result.ok or result.reason == "expired"):
                self._emit_event(
                    "approval_updated",
                    ticket_id=result.ticket.ticket_id,
                    action_type=callback.action_type,
                    bot_id=result.ticket.bot_id,
                    state=result.ticket.state,
                    decided_by=result.ticket.decided_by,
                )

    # ------------------------------------------------------ inbound pipeline

    async def handle_inbound(self, envelope: InboundEnvelope) -> None:
        """Full ingress pipeline: trace_id -> dedup -> slash -> ACL/RPM -> route -> dispatch."""
        if self._stopping:
            return
        trace_id = envelope.trace_id or uuid.uuid4().hex
        envelope.trace_id = trace_id

        if not self._store.record_event_if_new(
            envelope.channel_type,
            envelope.account_id,
            envelope.event_id,
        ):
            return

        matches = self._router.match(envelope)
        if not matches:
            return

        slash = parse_slash_command(envelope.plain_text())
        if slash is not None:
            await asyncio.gather(
                *(self._handle_slash(match, envelope, slash, trace_id) for match in matches)
            )
            return

        await asyncio.gather(
            *(self._dispatch_match(match, envelope, trace_id) for match in matches)
        )

    async def _dispatch_match(
        self,
        match: RouteMatch,
        envelope: InboundEnvelope,
        trace_id: str,
    ) -> None:
        spec = match.spec
        channel = match.channel
        target = _build_target(envelope, channel)

        acl = self._router.check_acl(spec, channel, envelope)
        if not acl.allowed:
            self._store.append_audit_log(
                trace_id=trace_id,
                session_key=match.session_key,
                bot_id=spec.metadata.id,
                event_type="acl.denied",
                summary=f"ACL denied ({acl.reason})",
                detail={"sender": envelope.sender.platform_uid, "chat_id": envelope.chat_id},
            )
            await self._send_text(target, "无权访问该机器人。", trace_id=trace_id, suffix="acl")
            return

        rl = self._router.check_rate_limit(spec, envelope)
        if not rl.allowed:
            self._store.append_audit_log(
                trace_id=trace_id,
                session_key=match.session_key,
                bot_id=spec.metadata.id,
                event_type="rate_limit.rejected",
                summary=f"rate limit exceeded ({rl.scope})",
                detail={"retry_after_sec": round(rl.retry_after_sec, 2)},
            )
            await self._send_text(
                target,
                f"请求过于频繁，请 {max(1, int(rl.retry_after_sec))} 秒后再试。",
                trace_id=trace_id,
                suffix="rl",
            )
            return

        quota = self._quota.check(spec)
        if not quota.allowed:
            self._store.append_audit_log(
                trace_id=trace_id,
                session_key=match.session_key,
                bot_id=spec.metadata.id,
                event_type="quota.rejected",
                summary=quota.message() or quota.reason,
                detail={
                    "reason": quota.reason,
                    "used_usd": quota.used_usd,
                    "limit_usd": quota.limit_usd,
                },
            )
            await self._send_text(target, quota.message(), trace_id=trace_id, suffix="quota")
            return

        self._store.upsert_session_route(
            session_key=match.session_key,
            tenant_id=spec.metadata.tenant_id,
            project_id=spec.metadata.project_id,
            bot_id=spec.metadata.id,
            channel_id=channel.id,
            chat_id=envelope.chat_id,
            thread_id=envelope.thread_id,
            session_path=str(match.session_path),
        )

        role = self._sender_role(channel.id, envelope.sender.platform_uid)
        prompt = format_prompt_envelope(envelope, role=role)
        if envelope.raw_metadata.get("desktop_room"):
            prefix = envelope.raw_metadata.get("room_context_prefix")
            if not isinstance(prefix, str) or not prefix:
                adapter = self.get_adapter(channel.id)
                build_prefix = getattr(adapter, "build_shared_context_prefix", None)
                if callable(build_prefix):
                    prefix = str(build_prefix() or "")
            if prefix:
                prompt = f"{prefix}\n\n{prompt}" if prompt else prefix
        item = _QueuedTurn(
            match=match,
            envelope=envelope,
            prompt=prompt,
            trace_id=trace_id,
            sender_uid=envelope.sender.platform_uid,
            role=role,
        )
        await self._enqueue_turn(item, target)

    async def _enqueue_turn(self, item: _QueuedTurn, target: DeliveryTarget) -> None:
        state = self._sessions.setdefault(item.match.session_key, _SessionState())
        spec = item.match.spec
        policy = spec.interaction.concurrency.per_session
        max_depth = spec.interaction.concurrency.max_queue_depth
        busy = state.lock.locked() or (state.worker is not None and not state.worker.done())

        if busy:
            if policy == "reject_busy":
                await self._send_text(
                    target,
                    "当前会话正忙，请等待上一轮回复完成后再试。",
                    trace_id=item.trace_id,
                    suffix="busy",
                )
                return
            if (
                policy == "steer"
                and state.active_sender_uid == item.sender_uid
                and state.active_slot is not None
                and state.active_slot.chat is not None
            ):
                state.active_slot.chat.steer(item.prompt)
                self._store.append_audit_log(
                    trace_id=item.trace_id,
                    session_key=item.match.session_key,
                    bot_id=spec.metadata.id,
                    event_type="turn.steered",
                    summary="steered active turn",
                )
                return
            if policy == "coalesce" and state.pending and state.pending[-1].sender_uid == item.sender_uid:
                tail = state.pending[-1]
                tail.prompt = f"{tail.prompt}\n{item.prompt}"
                self._store.append_audit_log(
                    trace_id=item.trace_id,
                    session_key=item.match.session_key,
                    bot_id=spec.metadata.id,
                    event_type="turn.coalesced",
                    summary="coalesced consecutive user message",
                )
                return
            if len(state.pending) >= max_depth:
                await self._send_text(
                    target,
                    f"当前会话排队已满（上限 {max_depth} 条），请稍后再试。",
                    trace_id=item.trace_id,
                    suffix="qfull",
                )
                return

        state.pending.append(item)
        if state.worker is None or state.worker.done():
            state.worker = asyncio.create_task(
                self._drain_session(item.match.session_key, state),
                name=f"bot-session:{item.match.session_key}",
            )

    async def _drain_session(self, session_key: str, state: _SessionState) -> None:
        async with state.lock:
            while state.pending and not self._stopping:
                item = state.pending.popleft()
                await self._execute_turn(item, state)

    async def _execute_turn(self, item: _QueuedTurn, state: _SessionState) -> None:
        spec = self._router.get_bot(item.match.spec.metadata.id) or item.match.spec
        channel = item.match.channel
        target = _build_target(item.envelope, channel)
        adapter = self.get_adapter(channel.id)
        if adapter is None:
            logger.warning("no adapter registered for account_id=%s", channel.id)
            return

        slot = await self._get_or_spawn_slot(spec, item.match.session_key, item.match.session_path)
        slot.busy = True
        slot.last_used_at = self._clock()
        self._reset_unattended_policy(slot)
        abort_token = AbortToken()
        state.active_sender_uid = item.sender_uid
        state.abort_token = abort_token
        state.active_slot = slot

        if slot.delegation_holder is not None:
            slot.delegation_holder.ctx = None
        _install_delegation_tool(
            slot,
            self,
            spec,
            root_session_key=item.match.session_key,
        )

        throttler = AdaptiveThrottler(
            adapter,
            target,
            title=spec.metadata.name,
            trace_id=item.trace_id,
            mode=spec.interaction.streaming.mode,
            throttle_ms=spec.interaction.streaming.throttle_ms,
            min_delta_chars=spec.interaction.streaming.min_delta_chars,
            clock=self._clock,
        )
        confirm_cb = self._approvals.make_confirm_callback(
            bot_spec=spec,
            session_key=item.match.session_key,
            trace_id=item.trace_id,
            target=target,
            on_waiting=throttler.notify_approval_waiting,
        )
        if slot.broker is not None:
            slot.broker.set_confirm(confirm_cb)

        self._store.append_audit_log(
            trace_id=item.trace_id,
            session_key=item.match.session_key,
            bot_id=spec.metadata.id,
            event_type="turn.started",
            summary=f"turn started for {item.sender_uid}",
        )
        register_trace_bot = getattr(adapter, "register_trace_bot", None)
        if callable(register_trace_bot):
            try:
                register_trace_bot(
                    item.trace_id,
                    spec.metadata.id,
                    session_key=item.match.session_key,
                )
            except TypeError:
                register_trace_bot(item.trace_id, spec.metadata.id)
        self._emit_event(
            "bot_state",
            bot_id=spec.metadata.id,
            session_key=item.match.session_key,
            trace_id=item.trace_id,
            state="running",
        )
        ctx = TurnContext(
            spec=spec,
            channel=channel,
            envelope=item.envelope,
            session_key=item.match.session_key,
            prompt=item.prompt,
            trace_id=item.trace_id,
            slot=slot,
            throttler=throttler,
            abort_token=abort_token,
            confirm_callback=confirm_cb,
        )
        final_state = "idle"
        final_error: str | None = None
        try:
            await self._turn_runner(ctx)
            await throttler.flush(final=True)
            self._record_slot_usage(spec, slot, runs=1)
            self._store.append_audit_log(
                trace_id=item.trace_id,
                session_key=item.match.session_key,
                bot_id=spec.metadata.id,
                event_type="turn.completed",
                summary="turn completed",
                detail={"aborted": abort_token.aborted, "degraded": throttler.degraded},
            )
        except asyncio.CancelledError:
            final_state = "cancelled"
            abort_token.abort()
            self._store.append_audit_log(
                trace_id=item.trace_id,
                session_key=item.match.session_key,
                bot_id=spec.metadata.id,
                event_type="turn.cancelled",
                summary="turn cancelled",
            )
            raise
        except Exception as exc:
            final_state = "error"
            final_error = str(exc)
            logger.warning("turn failed (trace=%s): %s", item.trace_id, exc, exc_info=True)
            self._store.append_audit_log(
                trace_id=item.trace_id,
                session_key=item.match.session_key,
                bot_id=spec.metadata.id,
                event_type="turn.failed",
                summary=f"turn failed: {exc}",
            )
            await self._send_text(
                target,
                f"执行失败：{exc}",
                trace_id=item.trace_id,
                suffix="err",
            )
        finally:
            finalize_trace = getattr(adapter, "finalize_trace", None)
            if callable(finalize_trace):
                try:
                    finalize_trace(item.trace_id, bot_id=spec.metadata.id)
                except Exception:
                    logger.warning(
                        "finalize_trace failed for adapter %s (trace=%s)",
                        adapter.account_id,
                        item.trace_id,
                        exc_info=True,
                    )
            slot.busy = False
            slot.last_used_at = self._clock()
            state.active_sender_uid = None
            state.abort_token = None
            state.active_slot = None
            payload: dict[str, Any] = {
                "bot_id": spec.metadata.id,
                "session_key": item.match.session_key,
                "trace_id": item.trace_id,
                "state": final_state,
            }
            if final_error is not None:
                payload["error"] = final_error
            self._emit_event("bot_state", **payload)

    # ---------------------------------------------- triggers & delegation

    def _reset_unattended_policy(self, slot: BotSlot) -> None:
        """Restore a slot's runtime hook / read-only flag after an unattended turn."""
        policy_active = slot.unattended_policy is not None
        slot.unattended_policy = None
        runtime = slot.runtime
        previous_mode = slot.policy_prev_mode
        previous_gate_read_only = slot.policy_prev_gate_read_only
        if runtime is not None and getattr(runtime, "agent", None) is not None:
            if policy_active:
                runtime.agent.before_tool_call = slot.policy_prev_hook
            if slot.policy_prev_read_only is not None:
                runtime._options.read_only = slot.policy_prev_read_only
            if previous_mode is not None:
                gate = getattr(runtime, "gate", None)
                if gate is not None and hasattr(gate, "set_mode"):
                    gate.set_mode(previous_mode)
                    inner = getattr(gate, "gate", None) or gate
                    if previous_gate_read_only is not None and hasattr(
                        inner, "read_only"
                    ):
                        inner.read_only = previous_gate_read_only
        slot.policy_prev_hook = None
        slot.policy_prev_read_only = None
        slot.policy_prev_mode = None
        slot.policy_prev_gate_read_only = None

    def _apply_unattended_policy(
        self,
        slot: BotSlot,
        policy: str,
        *,
        session_key: str,
        trace_id: str,
        bot_id: str,
    ) -> None:
        """Force read-only/write-deny hooks or an explicit approval gate."""
        if policy not in ("read_only", "deny_writes", "ask_approval"):
            return
        runtime = slot.runtime
        if runtime is None or getattr(runtime, "agent", None) is None:
            return
        gate = getattr(runtime, "gate", None)
        if slot.unattended_policy is None and slot.policy_prev_hook is None:
            slot.policy_prev_hook = runtime.agent.before_tool_call
            opts = getattr(runtime, "_options", None)
            slot.policy_prev_read_only = bool(getattr(opts, "read_only", False))
            if policy == "ask_approval" and gate is not None:
                inner = getattr(gate, "gate", None) or gate
                slot.policy_prev_mode = getattr(gate, "mode", None)
                slot.policy_prev_gate_read_only = getattr(inner, "read_only", None)
        slot.unattended_policy = policy
        if policy == "ask_approval":
            if (
                gate is None
                or not hasattr(gate, "set_mode")
                or getattr(gate, "mode", None) is None
            ):
                raise RuntimeError(
                    "ask_approval requires a permission gate with mode/set_mode"
                )
            gate.set_mode("ask")
            inner = getattr(gate, "gate", None) or gate
            if slot.policy_prev_gate_read_only is not None and hasattr(
                inner, "read_only"
            ):
                inner.read_only = slot.policy_prev_gate_read_only
            return
        if policy == "deny_writes":
            self._store.append_audit_log(
                trace_id=trace_id,
                session_key=session_key,
                bot_id=bot_id,
                event_type="trigger.deny_writes",
                summary="unattended policy deny_writes forces read-only execution",
                detail={"policy": policy},
            )
        hook = _make_readonly_policy_hook(policy)
        runtime.agent.before_tool_call = compose_before_tool_hooks(
            hook, slot.policy_prev_hook
        )
        opts = getattr(runtime, "_options", None)
        if opts is not None:
            opts.read_only = True

    def _record_slot_usage(self, spec: BotSpec, slot: BotSlot, *, runs: int = 1) -> None:
        """Accumulate the slot transcript's usage into the daily quota ledger."""
        current = self._slot_usage_totals(slot)
        previous = slot.usage_recorded or (0, 0, 0.0)
        slot.usage_recorded = current
        tokens_in = max(0, current[0] - previous[0])
        tokens_out = max(0, current[1] - previous[1])
        cost = max(0.0, current[2] - previous[2])
        if tokens_in == 0 and tokens_out == 0 and cost == 0.0 and runs == 0:
            return
        self._quota.record(
            spec,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=cost,
            runs=runs,
        )

    @staticmethod
    def _slot_usage_totals(slot: BotSlot) -> tuple[int, int, float]:
        runtime = slot.runtime
        if runtime is None or getattr(runtime, "agent", None) is None:
            return (0, 0, 0.0)
        try:
            total = usage_total(runtime.agent.messages)
        except Exception:  # noqa: BLE001 - telemetry must not fail a turn
            return (0, 0, 0.0)
        return (
            int(getattr(total, "input", 0)) + int(getattr(total, "cache_read", 0)),
            int(getattr(total, "output", 0)),
            float(getattr(getattr(total, "cost", None), "total", 0.0) or 0.0),
        )

    def _trigger_channel(self, spec: BotSpec, channel_id: str) -> ChannelBindingSpec:
        for channel in spec.channels:
            if channel.id == channel_id:
                return channel
        if spec.channels:
            return spec.channels[0]
        return ChannelBindingSpec(id=channel_id or "trigger", type="mock", transport="memory")

    async def handle_trigger(self, envelope: TriggerEnvelope) -> str:
        """Execute a non-human trigger through the same runtime/approval pipeline.

        Enforces ``unattended_policy`` (read_only / deny_writes / ask_approval),
        day quota, and delivers the final card to ``envelope.deliver_to``.
        """
        if envelope.origin == "human":  # type: ignore[comparison-overlap]
            raise ValueError(
                "handle_trigger only accepts non-human origins (cron/webhook/event)"
            )
        spec = self._router.get_bot(envelope.bot_id)
        if spec is None:
            self._store.append_audit_log(
                trace_id=envelope.trace_id,
                session_key=f"{envelope.tenant_id}:{envelope.project_id}:{envelope.bot_id}:trigger:{envelope.trigger_id}",
                bot_id=envelope.bot_id,
                event_type="trigger.failed",
                summary=f"unknown bot {envelope.bot_id!r} for trigger {envelope.trigger_id}",
            )
            return "failed: unknown bot"
        quota = self._quota.check(spec)
        if not quota.allowed:
            self._store.append_audit_log(
                trace_id=envelope.trace_id,
                session_key=f"{envelope.tenant_id}:{envelope.project_id}:{envelope.bot_id}:trigger:{envelope.trigger_id}",
                bot_id=envelope.bot_id,
                event_type="quota.rejected",
                summary=quota.message() or quota.reason,
                detail={"reason": quota.reason, "used_usd": quota.used_usd},
            )
            await self._send_trigger_card(envelope, spec, quota.message())
            return f"failed: {quota.reason}"

        channel = self._trigger_channel(spec, envelope.deliver_to.channel_id)
        adapter = self.get_adapter(channel.id) or self.get_adapter(envelope.deliver_to.channel_id)
        if adapter is None:
            adapter = self._first_adapter()
        if adapter is None:
            return "failed: no channel adapter registered"

        session_key = (
            f"{spec.metadata.tenant_id}:{spec.metadata.project_id}:"
            f"{spec.metadata.id}:trigger:{envelope.trigger_id}"
        )
        session_path = session_transcript_path(
            self._data_dir,
            spec.metadata.tenant_id,
            spec.metadata.id,
            session_key,
        )
        self._store.upsert_session_route(
            session_key=session_key,
            tenant_id=spec.metadata.tenant_id,
            project_id=spec.metadata.project_id,
            bot_id=spec.metadata.id,
            channel_id=channel.id,
            chat_id=envelope.deliver_to.chat_id,
            thread_id=envelope.deliver_to.thread_id,
            session_path=str(session_path),
        )
        state = self._sessions.setdefault(session_key, _SessionState())
        if state.lock.locked() or (state.worker is not None and not state.worker.done()):
            return "skipped: session busy"
        slot = await self._get_or_spawn_slot(spec, session_key, session_path)
        try:
            slot.busy = True
            slot.last_used_at = self._clock()
            abort_token = AbortToken()
            state.abort_token = abort_token
            state.active_slot = slot

            policy = envelope.unattended_policy
            self._apply_unattended_policy(
                slot, policy, session_key=session_key, trace_id=envelope.trace_id, bot_id=spec.metadata.id
            )
            _install_delegation_tool(
                slot,
                self,
                spec,
                root_session_key=session_key,
                unattended_policy=policy,
            )
            if slot.delegation_holder is not None:
                slot.delegation_holder.ctx = DelegationContext(
                    trace_id=envelope.trace_id,
                    root_session_key=session_key,
                    call_chain=(spec.metadata.id,),
                    max_hops=int(spec.governance.delegation.max_hops),
                    deadline_monotonic=time.monotonic() + float(spec.runtime.turn_timeout_sec),
                    remaining_token_budget=int(spec.governance.budget.max_tokens_per_run),
                    unattended_policy=policy,
                )

            target = DeliveryTarget(
                channel_id=channel.id,
                chat_id=envelope.deliver_to.chat_id,
                thread_id=envelope.deliver_to.thread_id,
            )
            throttler = AdaptiveThrottler(
                adapter,
                target,
                title=f"{spec.metadata.name} · 定时任务",
                trace_id=envelope.trace_id,
                mode=spec.interaction.streaming.mode,
                throttle_ms=spec.interaction.streaming.throttle_ms,
                min_delta_chars=spec.interaction.streaming.min_delta_chars,
                clock=self._clock,
            )
            confirm_cb = self._approvals.make_confirm_callback(
                bot_spec=spec,
                session_key=session_key,
                trace_id=envelope.trace_id,
                target=target,
                on_waiting=throttler.notify_approval_waiting,
            )
            if slot.broker is not None:
                slot.broker.set_confirm(confirm_cb)

            prompt = f"[trigger id={envelope.trigger_id} origin={envelope.origin}]\n{envelope.prompt}"
            synthetic = InboundEnvelope(
                event_id=f"trigger:{envelope.trigger_id}:{envelope.idempotency_key}",
                channel_type=getattr(adapter, "channel_type", "mock"),  # type: ignore[arg-type]
                account_id=adapter.account_id,
                chat_type="group",
                chat_id=envelope.deliver_to.chat_id,
                message_id="",
                sender=ExternalSender(
                    platform_uid=f"trigger:{envelope.origin}",
                    display_name=f"trigger:{envelope.trigger_id}",
                    is_bot=True,
                ),
                content_blocks=[TextBlock(text=prompt)],
                trace_id=envelope.trace_id,
            )
            ctx = TurnContext(
                spec=spec,
                channel=channel,
                envelope=synthetic,
                session_key=session_key,
                prompt=prompt,
                trace_id=envelope.trace_id,
                slot=slot,
                throttler=throttler,
                abort_token=abort_token,
                confirm_callback=confirm_cb,
                trigger_envelope=envelope,
                unattended_policy=policy,
                deadline_monotonic=time.monotonic() + float(spec.runtime.turn_timeout_sec),
                token_budget=int(spec.governance.budget.max_tokens_per_run),
                call_chain=(spec.metadata.id,),
                root_session_key=session_key,
            )

            self._store.append_audit_log(
                trace_id=envelope.trace_id,
                session_key=session_key,
                bot_id=spec.metadata.id,
                event_type="trigger.turn.started",
                summary=f"trigger {envelope.trigger_id} ({envelope.origin}) started",
                detail={"policy": policy, "idempotency_key": envelope.idempotency_key},
            )
            register_trace_bot = getattr(adapter, "register_trace_bot", None)
            if callable(register_trace_bot):
                try:
                    register_trace_bot(
                        envelope.trace_id,
                        spec.metadata.id,
                        session_key=session_key,
                    )
                except TypeError:
                    register_trace_bot(envelope.trace_id, spec.metadata.id)
            self._emit_event(
                "bot_state",
                bot_id=spec.metadata.id,
                session_key=session_key,
                trace_id=envelope.trace_id,
                state="running",
                trigger_id=envelope.trigger_id,
            )
        except BaseException:
            if slot.delegation_holder is not None:
                slot.delegation_holder.ctx = None
            self._reset_unattended_policy(slot)
            slot.busy = False
            slot.last_used_at = self._clock()
            state.abort_token = None
            state.active_slot = None
            raise

        outcome = "completed"
        try:
            await self._turn_runner(ctx)
            await throttler.flush(final=True)
            self._record_slot_usage(spec, slot, runs=1)
            self._store.append_audit_log(
                trace_id=envelope.trace_id,
                session_key=session_key,
                bot_id=spec.metadata.id,
                event_type="trigger.turn.completed",
                summary="trigger turn completed",
                detail={"policy": policy, "aborted": abort_token.aborted},
            )
        except asyncio.CancelledError:
            abort_token.abort()
            outcome = "cancelled"
            self._store.append_audit_log(
                trace_id=envelope.trace_id,
                session_key=session_key,
                bot_id=spec.metadata.id,
                event_type="trigger.turn.cancelled",
                summary="trigger turn cancelled",
            )
            raise
        except Exception as exc:
            outcome = f"failed: {exc}"
            logger.warning(
                "trigger turn failed (trace=%s): %s", envelope.trace_id, exc, exc_info=True
            )
            self._store.append_audit_log(
                trace_id=envelope.trace_id,
                session_key=session_key,
                bot_id=spec.metadata.id,
                event_type="trigger.turn.failed",
                summary=f"trigger turn failed: {exc}",
            )
            await self._send_trigger_card(
                envelope,
                spec,
                f"定时任务执行失败：{exc}",
                channel=channel,
                adapter=adapter,
            )
        finally:
            finalize_trace = getattr(adapter, "finalize_trace", None)
            if callable(finalize_trace):
                try:
                    finalize_trace(envelope.trace_id, bot_id=spec.metadata.id)
                except Exception:
                    logger.warning(
                        "finalize_trace failed for adapter %s (trace=%s)",
                        adapter.account_id,
                        envelope.trace_id,
                        exc_info=True,
                    )
            if slot.delegation_holder is not None:
                slot.delegation_holder.ctx = None
            self._reset_unattended_policy(slot)
            slot.busy = False
            slot.last_used_at = self._clock()
            state.abort_token = None
            state.active_slot = None
            self._emit_event(
                "bot_state",
                bot_id=spec.metadata.id,
                session_key=session_key,
                trace_id=envelope.trace_id,
                state="idle" if outcome == "completed" else ("cancelled" if outcome == "cancelled" else "error"),
                trigger_id=envelope.trigger_id,
            )
        return outcome

    def _first_adapter(self) -> ChannelAdapter | None:
        return next(iter(self._adapters.values()), None)

    def _adapter_or_null(self) -> Any:
        return self._first_adapter() or _NullAdapter()

    async def _send_trigger_card(
        self,
        envelope: TriggerEnvelope,
        spec: BotSpec,
        text: str,
        *,
        channel: ChannelBindingSpec | None = None,
        adapter: ChannelAdapter | None = None,
    ) -> None:
        ch = channel or self._trigger_channel(spec, envelope.deliver_to.channel_id)
        ad = adapter or self.get_adapter(ch.id) or self.get_adapter(envelope.deliver_to.channel_id)
        if ad is None:
            ad = self._first_adapter()
        if ad is None:
            return
        target = DeliveryTarget(
            channel_id=ch.id,
            chat_id=envelope.deliver_to.chat_id,
            thread_id=envelope.deliver_to.thread_id,
        )
        card = RichCardIR(
            title=spec.metadata.name,
            status_badge="trigger",
            sections=[CardSection(kind="markdown", content=text)],
            trace_id=envelope.trace_id,
        )
        try:
            await ad.send(
                OutboundEnvelope(
                    target=target,
                    mode="send",
                    text=text,
                    card=card,
                    idempotency_key=f"{envelope.idempotency_key}:trigger-card",
                )
            )
        except Exception:
            logger.warning("trigger card delivery failed (trace=%s)", envelope.trace_id, exc_info=True)

    async def run_delegated_turn(
        self,
        *,
        target_spec: BotSpec,
        parent_spec: BotSpec,
        prompt: str,
        session_key: str,
        ctx: DelegationContext,
        timeout_sec: float,
        token_budget: int,
        abort: Any = None,
    ) -> dict[str, Any]:
        state = self._sessions.setdefault(session_key, _SessionState())
        async with state.lock:
            return await self._run_delegated_turn_locked(
                target_spec=target_spec,
                parent_spec=parent_spec,
                prompt=prompt,
                session_key=session_key,
                ctx=ctx,
                timeout_sec=timeout_sec,
                token_budget=token_budget,
                abort=abort,
            )

    async def _run_delegated_turn_locked(
        self,
        *,
        target_spec: BotSpec,
        parent_spec: BotSpec,
        prompt: str,
        session_key: str,
        ctx: DelegationContext,
        timeout_sec: float,
        token_budget: int,
        abort: Any = None,
    ) -> dict[str, Any]:
        """Run one child turn for ``delegate_to_bot`` in an isolated session slot."""
        spec = self._router.get_bot(target_spec.metadata.id) or target_spec
        if spec.metadata.tenant_id != parent_spec.metadata.tenant_id:
            self._emit_event(
                "delegation_event",
                trace_id=ctx.trace_id,
                parent_bot_id=parent_spec.metadata.id,
                target_bot_id=spec.metadata.id,
                session_key=session_key,
                status="unauthorized",
                error="cross-tenant delegation is not allowed",
            )
            return {
                "status": "unauthorized",
                "target_bot_id": spec.metadata.id,
                "text": "",
                "tokens_used": 0,
                "trace_id": ctx.trace_id,
                "error": "cross-tenant delegation is not allowed",
            }
        if self._quota.check(spec).allowed is False:
            self._emit_event(
                "delegation_event",
                trace_id=ctx.trace_id,
                parent_bot_id=parent_spec.metadata.id,
                target_bot_id=spec.metadata.id,
                session_key=session_key,
                status="budget_exhausted",
                error="target bot daily budget exhausted",
            )
            return {
                "status": "budget_exhausted",
                "target_bot_id": spec.metadata.id,
                "text": "",
                "tokens_used": 0,
                "trace_id": ctx.trace_id,
                "error": "target bot daily budget exhausted",
            }
        session_path = session_transcript_path(
            self._data_dir,
            spec.metadata.tenant_id,
            spec.metadata.id,
            session_key,
        )
        channel = spec.channels[0] if spec.channels else ChannelBindingSpec(
            id="delegation", type="mock", transport="memory"
        )
        self._store.upsert_session_route(
            session_key=session_key,
            tenant_id=spec.metadata.tenant_id,
            project_id=spec.metadata.project_id,
            bot_id=spec.metadata.id,
            channel_id=channel.id,
            chat_id=f"delegation:{ctx.trace_id}",
            thread_id=None,
            session_path=str(session_path),
        )
        slot = await self._get_or_spawn_slot(spec, session_key, session_path)
        try:
            slot.busy = True
            slot.last_used_at = self._clock()
            child_abort = AbortToken()
            if abort is not None and getattr(abort, "aborted", False):
                child_abort.abort()
            policy = ctx.unattended_policy
            if policy in ("read_only", "deny_writes", "ask_approval"):
                self._apply_unattended_policy(
                    slot, policy, session_key=session_key, trace_id=ctx.trace_id, bot_id=spec.metadata.id
                )
            _install_delegation_tool(
                slot,
                self,
                spec,
                root_session_key=ctx.root_session_key,
                unattended_policy=policy,
            )
            if slot.delegation_holder is not None:
                slot.delegation_holder.ctx = ctx

            target = DeliveryTarget(
                channel_id=channel.id,
                chat_id=f"delegation:{ctx.trace_id}",
            )
            throttler = AdaptiveThrottler(
                self._adapter_or_null(), target, title=spec.metadata.name, trace_id=ctx.trace_id, mode="final_only", clock=self._clock
            )
            adapter = self._adapter_or_null()
            confirm_cb = self._approvals.make_confirm_callback(
                bot_spec=spec,
                session_key=session_key,
                trace_id=ctx.trace_id,
                target=target,
            )
            if slot.broker is not None:
                slot.broker.set_confirm(confirm_cb)

            synthetic = InboundEnvelope(
                event_id=f"delegation:{ctx.trace_id}:{session_key}",
                channel_type="mock",
                account_id=adapter.account_id,
                chat_type="dm",
                chat_id=f"delegation:{ctx.trace_id}",
                sender=ExternalSender(
                    platform_uid=parent_spec.metadata.id, display_name=parent_spec.metadata.id, is_bot=True
                ),
                content_blocks=[TextBlock(text=prompt)],
                trace_id=ctx.trace_id,
            )
            call_chain = (
                ctx.call_chain
                if ctx.call_chain and ctx.call_chain[-1] == spec.metadata.id
                else (*ctx.call_chain, spec.metadata.id)
            )
            turn = TurnContext(
                spec=spec,
                channel=channel,
                envelope=synthetic,
                session_key=session_key,
                prompt=prompt,
                trace_id=ctx.trace_id,
                slot=slot,
                throttler=throttler,
                abort_token=child_abort,
                confirm_callback=confirm_cb,
                unattended_policy=policy,
                deadline_monotonic=ctx.deadline_monotonic,
                token_budget=token_budget,
                call_chain=call_chain,
                root_session_key=ctx.root_session_key,
            )
        except BaseException:
            if slot.delegation_holder is not None:
                slot.delegation_holder.ctx = None
            self._reset_unattended_policy(slot)
            slot.busy = False
            slot.last_used_at = self._clock()
            raise

        before_tokens = lambda: self._slot_tokens(slot)
        start_tokens = before_tokens()
        timed_out = False
        error: str | None = None
        self._emit_event(
            "delegation_event",
            trace_id=ctx.trace_id,
            parent_bot_id=parent_spec.metadata.id,
            target_bot_id=spec.metadata.id,
            session_key=session_key,
            status="started",
        )
        try:
            await asyncio.wait_for(self._turn_runner(turn), timeout=max(0.01, timeout_sec))
            await throttler.flush(final=True)
        except TimeoutError:
            timed_out = True
            error = f"delegated turn timed out after {timeout_sec:.1f}s"
            self._abort_slot(slot, child_abort)
        except asyncio.CancelledError:
            self._abort_slot(slot, child_abort)
            raise
        except Exception as exc:  # noqa: BLE001 - delegation failure is structured
            error = f"{type(exc).__name__}: {exc}"
        finally:
            if slot.delegation_holder is not None:
                slot.delegation_holder.ctx = None
            self._reset_unattended_policy(slot)
            slot.busy = False
            slot.last_used_at = self._clock()

        used = max(0, before_tokens() - start_tokens)
        try:
            self._record_slot_usage(spec, slot, runs=1)
        except Exception:
            logger.debug("quota usage accounting failed", exc_info=True)
        if timed_out:
            status = "timeout"
        elif error is not None:
            status = "failed"
        else:
            status = "ok"
        text = throttler.text.strip() or (slot.chat.last_assistant_text() if slot.chat is not None else "")
        out: dict[str, Any] = {
            "status": status,
            "target_bot_id": spec.metadata.id,
            "text": text,
            "tokens_used": used,
            "trace_id": ctx.trace_id,
        }
        if error is not None:
            out["error"] = error
        del_payload: dict[str, Any] = {
            "trace_id": ctx.trace_id,
            "parent_bot_id": parent_spec.metadata.id,
            "target_bot_id": spec.metadata.id,
            "session_key": session_key,
            "status": status,
            "tokens_used": used,
        }
        if error is not None:
            del_payload["error"] = error
        self._emit_event("delegation_event", **del_payload)
        return out

    @staticmethod
    def _slot_tokens(slot: BotSlot) -> int:
        runtime = slot.runtime
        if runtime is None or getattr(runtime, "agent", None) is None:
            return 0
        try:
            total = usage_total(runtime.agent.messages)
        except Exception:  # noqa: BLE001
            return 0
        return int(getattr(total, "input", 0)) + int(getattr(total, "output", 0))

    @staticmethod
    def _abort_slot(slot: BotSlot, token: AbortToken) -> None:
        token.abort()
        if slot.chat is not None:
            try:
                slot.chat.abort()
            except Exception:
                logger.debug("slot chat abort failed", exc_info=True)

    async def _get_or_spawn_slot(
        self,
        spec: BotSpec,
        session_key: str,
        session_path: Path,
    ) -> BotSlot:
        existing = self._slots.touch(session_key)
        if existing is not None:
            if (
                existing.spec_snapshot is not None
                and existing.spec_snapshot != spec
                and not existing.busy
            ):
                await self._slots.drop(session_key)
                existing = None
            else:
                return existing

        async def _build(_allocated_key: str) -> BotSlot:
            slot = await self._slot_factory(spec, session_key, session_path)
            slot.key = session_key
            slot.spec_snapshot = spec
            if session_key in self._model_overrides:
                slot.model_override = self._model_overrides[session_key]
            return slot

        slot = await self._slots.spawn(base=session_key, build=_build)
        self._slots.activate(slot, background=True)
        slot.usage_recorded = self._slot_usage_totals(slot)
        return slot

    # -------------------------------------------------------- slash commands

    async def _handle_slash(
        self,
        match: RouteMatch,
        envelope: InboundEnvelope,
        cmd: SlashCommand,
        trace_id: str,
    ) -> None:
        spec = match.spec
        target = _build_target(envelope, match.channel)
        acl = self._router.check_acl(spec, match.channel, envelope)
        if not acl.allowed:
            await self._send_text(target, "无权执行控制指令。", trace_id=trace_id, suffix="cmd-acl")
            return

        key = match.session_key
        state = self._sessions.get(key)

        if cmd.name == "stop":
            stopped = False
            if state is not None:
                state.pending.clear()
                if state.abort_token is not None:
                    state.abort_token.abort()
                    stopped = True
                if state.active_slot is not None and state.active_slot.chat is not None:
                    state.active_slot.chat.abort()
                    stopped = True
            msg = "已发送中止信号并清空排队任务。" if stopped else "当前会话没有正在运行的任务。"
            await self._send_text(target, msg, trace_id=trace_id, suffix="stop")
            return

        if cmd.name == "new":
            if state is not None:
                state.pending.clear()
                if state.abort_token is not None:
                    state.abort_token.abort()
            await self._slots.drop(key)
            self._model_overrides.pop(key, None)
            await self._send_text(target, "已开启新会话。", trace_id=trace_id, suffix="new")
            return

        if cmd.name == "model":
            if cmd.args:
                slot = self._slots.get(key)
                if slot is not None and slot.runtime is not None:
                    from zenagent.app.models import apply_model_switch

                    switch = apply_model_switch(
                        slot.runtime.agent,
                        slot.runtime.catalog,
                        slot.runtime.guard,
                        cmd.args,
                    )
                    if not switch.ok:
                        await self._send_text(
                            target,
                            f"切换模型失败：{switch.reason or cmd.args}",
                            trace_id=trace_id,
                            suffix="model",
                        )
                        return
                    slot.model_override = cmd.args
                self._model_overrides[key] = cmd.args
                await self._send_text(
                    target, f"已切换当前会话模型为 `{cmd.args}`。", trace_id=trace_id, suffix="model"
                )
            else:
                current = self._model_overrides.get(key) or spec.runtime.model or "default"
                await self._send_text(
                    target, f"当前会话模型：`{current}`。", trace_id=trace_id, suffix="model"
                )
            return

        if cmd.name == "status":
            busy = bool(state and state.lock.locked())
            qlen = len(state.pending) if state else 0
            pending_t = len(self._store.list_tickets(state="pending", bot_id=spec.metadata.id))
            model = self._model_overrides.get(key) or spec.runtime.model or "default"
            text = (
                f"Bot: `{spec.metadata.id}` | 模型: `{model}` | "
                f"状态: {'运行中' if busy else '空闲'} | 排队: {qlen} | "
                f"常驻会话: {len(self._slots)} | 待审批: {pending_t}"
            )
            await self._send_text(target, text, trace_id=trace_id, suffix="status")
            return

        help_text = (
            "可用指令：`/stop` 中止当前任务、`/new` 开启新会话、"
            "`/status` 查看状态、`/model [id]` 查看或切换模型、`/help` 显示帮助。"
        )
        await self._send_text(target, help_text, trace_id=trace_id, suffix="help")

    # --------------------------------------------------------------- helpers

    def _sender_role(self, channel_id: str, platform_uid: str) -> str:
        if self._role_resolver is None:
            return "member"
        roles = list(self._role_resolver(channel_id, platform_uid))
        return str(roles[0]) if roles else "member"

    async def _send_text(
        self,
        target: DeliveryTarget,
        text: str,
        *,
        trace_id: str,
        suffix: str,
    ) -> None:
        adapter = self.get_adapter(target.channel_id)
        if adapter is None:
            return
        env = OutboundEnvelope(
            target=target,
            mode="send",
            text=text,
            idempotency_key=f"{trace_id}:{suffix}",
        )
        try:
            await adapter.send(env)
        except Exception:
            logger.warning("outbound text send failed (trace=%s)", trace_id, exc_info=True)


__all__ = [
    "DEFAULT_DATA_DIR",
    "WARM_S",
    "BotGateway",
    "BotSlot",
    "SlotFactory",
    "TurnContext",
    "TurnRunner",
]
