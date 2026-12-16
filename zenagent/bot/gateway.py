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

from zenagent.app import ChatController, PermissionBroker, prepare
from zenagent.app.runtime.slot_registry import SlotRegistry
from zenagent.bot.approvals import ApprovalService, LocalControlPlane
from zenagent.bot.protocol import (
    ChannelAdapter,
    DeliveryReceipt,
    DeliveryTarget,
    InboundEnvelope,
    InteractionCallback,
    OutboundEnvelope,
)
from zenagent.bot.router import (
    BotRouter,
    RouteMatch,
    SlashCommand,
    format_prompt_envelope,
    parse_slash_command,
)
from zenagent.bot.spec import (
    BotSpec,
    BotSpecChange,
    BotSpecWatcher,
    ChannelBindingSpec,
    build_runtime_config,
)
from zenagent.bot.store import BotStore, PermissionDecision
from zenagent.bot.streaming import AdaptiveThrottler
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
    try:
        chat.submit(ctx.prompt)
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
        pending_tickets = self._store.list_tickets(state="pending")
        return {
            "running": self._started and not self._stopping,
            "bots": [b.metadata.id for b in self._router.list_bots()],
            "adapters": adapter_health,
            "active_slots": len(self._slots),
            "pending_tickets": len(pending_tickets),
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
            await self._approvals.handle_interaction(callback)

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
        abort_token = AbortToken()
        state.active_sender_uid = item.sender_uid
        state.abort_token = abort_token
        state.active_slot = slot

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
        try:
            await self._turn_runner(ctx)
            await throttler.flush(final=True)
            self._store.append_audit_log(
                trace_id=item.trace_id,
                session_key=item.match.session_key,
                bot_id=spec.metadata.id,
                event_type="turn.completed",
                summary="turn completed",
                detail={"aborted": abort_token.aborted, "degraded": throttler.degraded},
            )
        except asyncio.CancelledError:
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
            slot.busy = False
            slot.last_used_at = self._clock()
            state.active_sender_uid = None
            state.abort_token = None
            state.active_slot = None

    async def _get_or_spawn_slot(
        self,
        spec: BotSpec,
        session_key: str,
        session_path: Path,
    ) -> BotSlot:
        existing = self._slots.touch(session_key)
        if existing is not None:
            return existing

        async def _build(_allocated_key: str) -> BotSlot:
            slot = await self._slot_factory(spec, session_key, session_path)
            slot.key = session_key
            if session_key in self._model_overrides:
                slot.model_override = self._model_overrides[session_key]
            return slot

        slot = await self._slots.spawn(base=session_key, build=_build)
        self._slots.activate(slot, background=True)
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
                self._model_overrides[key] = cmd.args
                slot = self._slots.get(key)
                if slot is not None:
                    slot.model_override = cmd.args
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
