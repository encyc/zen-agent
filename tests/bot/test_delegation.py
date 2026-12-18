"""Tests for ``zenagent.bot.delegation`` and ``BotGateway.run_delegated_turn``."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from zenagent.bot.delegation import (
    DELEGATE_TOOL_NAME,
    DelegationContext,
    DelegationError,
    DelegationGuard,
    make_delegate_to_bot_tool,
)
from zenagent.bot.gateway import BotGateway, BotSlot, TurnContext
from zenagent.bot.protocol import (
    ChannelCapabilities,
    ChannelHealth,
    DeliveryReceipt,
    OutboundEnvelope,
)
from zenagent.bot.spec import BotSpec, load_bot_spec_dict
from zenagent.bot.store import BotStore
from zenagent.bot.triggers import TriggerScheduler
from zenagent.events import AgentEvent


def _spec(
    bot_id: str,
    *,
    name: str | None = None,
    tenant: str = "t1",
    project: str = "p1",
    tools_allow: tuple[str, ...] | None = None,
    tools_deny: tuple[str, ...] = (),
    max_hops: int = 3,
    max_tokens: int = 1000,
) -> BotSpec:
    doc: dict[str, Any] = {
        "apiVersion": "zenbot/v1",
        "kind": "BotSpec",
        "metadata": {"id": bot_id, "name": name or bot_id, "tenant_id": tenant, "project_id": project},
        "capabilities": {
            "read_only": False,
            "tools_allow": list(tools_allow) if tools_allow is not None else None,
            "tools_deny": list(tools_deny),
        },
        "channels": [
            {
                "id": f"{bot_id}-mock",
                "type": "mock",
                "routing": {"group_policy": "all", "session_scope": "chat"},
            }
        ],
        "governance": {
            "budget": {"max_tokens_per_run": max_tokens, "max_daily_usd": 50.0},
            "delegation": {"max_hops": max_hops},
        },
    }
    return load_bot_spec_dict(doc)


class _Router:
    def __init__(self, bots: list[BotSpec]) -> None:
        self._bots = bots

    def list_bots(self) -> list[BotSpec]:
        return list(self._bots)

    def get_bot(self, bot_id: str) -> BotSpec | None:
        return next((b for b in self._bots if b.metadata.id == bot_id), None)


class _FakeGateway:
    def __init__(self, bots: list[BotSpec]) -> None:
        self.router = _Router(bots)
        self.calls: list[dict[str, Any]] = []
        self.release: asyncio.Event | None = None
        self.started = asyncio.Event()
        self.result: dict[str, Any] | None = None
        self.raise_error: Exception | None = None

    async def run_delegated_turn(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        self.started.set()
        if self.release is not None:
            await self.release.wait()
        if self.raise_error is not None:
            raise self.raise_error
        if self.result is not None:
            return dict(self.result)
        return {
            "status": "ok",
            "target_bot_id": kwargs["target_spec"].metadata.id,
            "text": f"done:{kwargs['prompt'][:20]}",
            "tokens_used": 12,
            "trace_id": kwargs["ctx"].trace_id,
        }


def _ctx(
    chain: tuple[str, ...] = ("risk-monitor",),
    *,
    max_hops: int = 3,
    deadline_in: float = 30.0,
    budget: int = 1000,
    unattended: str | None = None,
) -> DelegationContext:
    return DelegationContext(
        trace_id="trace-1",
        root_session_key="root-session",
        call_chain=chain,
        max_hops=max_hops,
        deadline_monotonic=time.monotonic() + deadline_in,
        remaining_token_budget=budget,
        unattended_policy=unattended,
    )


def _parse(result) -> dict[str, Any]:
    return json.loads(result.content[0].text)


def test_guard_round_trip_and_target_resolution() -> None:
    caller = _spec("risk-monitor")
    target = _spec("strategy-eval", name="Strategy Eval")
    gw = _FakeGateway([caller, target])
    guard = DelegationGuard(gw, caller, _ctx(), clock=lambda: time.monotonic())
    resolved, timeout, budget = guard.check("strategy-eval", requested_timeout=5)
    assert resolved.metadata.id == "strategy-eval"
    assert timeout == 5
    assert budget == 1000
    # target may also be addressed by display name
    resolved_by_name, _, _ = guard.check("Strategy Eval")
    assert resolved_by_name.metadata.id == "strategy-eval"


def test_guard_rejects_cycles_hops_timeout_budget_and_unauthorized() -> None:
    caller = _spec("risk-monitor")
    a = _spec("strategy-eval")
    b = _spec("version-compare")
    other_tenant = _spec("expert", tenant="t2")
    gw = _FakeGateway([caller, a, b, other_tenant])

    # 1. unknown target
    guard = DelegationGuard(gw, caller, _ctx())
    with pytest.raises(DelegationError) as exc:
        guard.check("missing-bot")
    assert exc.value.code == "target_not_found"

    # 2. cross-tenant target is unauthorized
    with pytest.raises(DelegationError) as exc:
        guard.check("expert")
    assert exc.value.code == "unauthorized"

    # 3. cycle A -> B -> A
    guard_cycle = DelegationGuard(
        gw, b, _ctx(chain=("risk-monitor", "strategy-eval", "version-compare"))
    )
    with pytest.raises(DelegationError) as exc:
        guard_cycle.check("risk-monitor")
    assert exc.value.code == "cycle_detected"
    assert exc.value.chain == ("risk-monitor", "strategy-eval", "version-compare", "risk-monitor")

    # 4. max hops
    guard_hops = DelegationGuard(
        gw, a, _ctx(chain=("risk-monitor", "strategy-eval"), max_hops=2)
    )
    with pytest.raises(DelegationError) as exc:
        guard_hops.check("version-compare")
    assert exc.value.code == "max_hops_exceeded"

    # 5. deadline exhausted
    guard_dead = DelegationGuard(gw, caller, _ctx(deadline_in=0.5))
    with pytest.raises(DelegationError) as exc:
        guard_dead.check("strategy-eval")
    assert exc.value.code == "deadline_exceeded"

    # 6. requested timeout is capped by remaining deadline
    guard_cap = DelegationGuard(gw, caller, _ctx(deadline_in=10.0))
    _, timeout, _ = guard_cap.check("strategy-eval", requested_timeout=999)
    assert 1.0 <= timeout <= 10.0

    # 7. budget exhausted and capped by target max_tokens_per_run
    guard_zero = DelegationGuard(gw, caller, _ctx(budget=0))
    with pytest.raises(DelegationError) as exc:
        guard_zero.check("strategy-eval")
    assert exc.value.code == "budget_exhausted"
    small = _spec("tiny", max_tokens=50)
    guard_cap_budget = DelegationGuard(_FakeGateway([caller, small]), caller, _ctx())
    _, _, budget = guard_cap_budget.check("tiny")
    assert budget == 50

    # 8. caller must be allowed to call delegate_to_bot
    denied_caller = _spec("risk-monitor", tools_allow=("read_file",))
    guard_denied = DelegationGuard(_FakeGateway([denied_caller, a]), denied_caller, _ctx())
    with pytest.raises(DelegationError) as exc:
        guard_denied.check("strategy-eval")
    assert exc.value.code == "unauthorized"

    denied_by_deny = _spec("risk-monitor", tools_deny=(DELEGATE_TOOL_NAME,))
    guard_deny = DelegationGuard(
        _FakeGateway([denied_by_deny, a]), denied_by_deny, _ctx()
    )
    with pytest.raises(DelegationError) as exc:
        guard_deny.check("strategy-eval")
    assert exc.value.code == "unauthorized"


def test_delegate_tool_returns_structured_results_and_errors() -> None:
    caller = _spec("risk-monitor")
    target = _spec("strategy-eval")
    gw = _FakeGateway([caller, target])
    ctx = _ctx()
    tool = make_delegate_to_bot_tool(gw, caller, ctx)
    assert tool.name == DELEGATE_TOOL_NAME
    assert tool.approval == "read"
    assert tool.parameters["required"] == ["target_bot_id", "task"]
    assert set(tool.parameters["properties"]) == {
        "target_bot_id",
        "task",
        "context_summary",
        "timeout_sec",
    }

    ok = asyncio.run(
        tool.execute(
            "tc1",
            {"target_bot_id": "strategy-eval", "task": "评估策略", "context_summary": "上下文"},
            None,
            None,
        )
    )
    assert not ok.is_error
    payload = _parse(ok)
    assert payload["status"] == "ok"
    assert payload["target_bot_id"] == "strategy-eval"
    assert payload["tokens_used"] == 12
    call = gw.calls[0]
    assert call["session_key"].endswith(":strategy-eval:delegation:trace-1:hop1")
    assert call["ctx"].call_chain == ("risk-monitor", "strategy-eval")
    assert call["ctx"].unattended_policy is None
    assert "上下文" in call["prompt"]
    assert ctx.remaining_token_budget == 988
    assert gw.calls[0]["ctx"].remaining_token_budget == 1000

    gw.result = {
        "status": "ok",
        "target_bot_id": "strategy-eval",
        "text": "heavy",
        "tokens_used": 1000,
        "trace_id": "trace-1",
    }
    heavy = asyncio.run(
        tool.execute(
            "tc-heavy",
            {"target_bot_id": "strategy-eval", "task": "a big task"},
            None,
            None,
        )
    )
    assert not heavy.is_error
    assert ctx.remaining_token_budget == 0
    calls = len(gw.calls)
    exhausted = asyncio.run(
        tool.execute(
            "tc-exhausted",
            {"target_bot_id": "strategy-eval", "task": "should not run"},
            None,
            None,
        )
    )
    assert _parse(exhausted)["error"] == "budget_exhausted"
    assert len(gw.calls) == calls

    # Guardrail refusals come back as is_error results, never raising.
    bad = asyncio.run(
        tool.execute("tc2", {"target_bot_id": "missing", "task": "x"}, None, None)
    )
    assert bad.is_error and _parse(bad)["error"] == "target_not_found"

    cycle_tool = make_delegate_to_bot_tool(
        gw, target, _ctx(chain=("risk-monitor", "strategy-eval"))
    )
    cyc = asyncio.run(
        cycle_tool.execute("tc3", {"target_bot_id": "risk-monitor", "task": "x"}, None, None)
    )
    assert cyc.is_error
    cyc_payload = _parse(cyc)
    assert cyc_payload["error"] == "cycle_detected"
    assert cyc_payload["chain"] == [
        "risk-monitor",
        "strategy-eval",
        "risk-monitor",
    ]

    missing_args = asyncio.run(tool.execute("tc4", {"task": "x"}, None, None))
    assert missing_args.is_error
    assert _parse(missing_args)["error"] == "invalid_arguments"


def test_delegation_holder_default_context_refreshes_each_turn() -> None:
    from zenagent.bot.gateway import _install_delegation_tool

    spec = _spec("risk-monitor")
    slot = BotSlot(
        key="session-1",
        root=Path("."),
        project_key="p1",
        session_path="session-1.jsonl",
        bot_id="risk-monitor",
        runtime=_FakeRuntime(),
    )
    gateway = _FakeGateway([spec])

    _install_delegation_tool(
        slot,
        gateway,
        spec,
        root_session_key="root-1",
        unattended_policy="read_only",
    )
    first = slot.delegation_holder.active()
    time.sleep(0.01)
    _install_delegation_tool(
        slot,
        gateway,
        spec,
        root_session_key="root-2",
        unattended_policy="deny_writes",
    )
    second = slot.delegation_holder.active()

    assert first.root_session_key == "root-1"
    assert second.root_session_key == "root-2"
    assert second.unattended_policy == "deny_writes"
    assert second.deadline_monotonic > first.deadline_monotonic


class _FakeAgent:
    def __init__(self) -> None:
        self.tools: list[Any] = []
        self.before_tool_call = None
        self.messages: list[Any] = []


class _FakeOptions:
    read_only = False


class _FakeRuntime:
    def __init__(self) -> None:
        self.agent = _FakeAgent()
        self._options = _FakeOptions()


class _FakeAdapter:
    channel_type = "mock"
    account_id = "mock-1"
    capabilities = ChannelCapabilities()

    def __init__(self) -> None:
        self.sent: list[OutboundEnvelope] = []

    async def start(self, on_message: Any, on_interaction: Any) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def send(self, envelope: OutboundEnvelope) -> DeliveryReceipt:
        self.sent.append(envelope)
        return DeliveryReceipt(status="ok", message_id="m_1")

    async def health(self) -> ChannelHealth:
        return ChannelHealth(status="healthy")


def _slot_factory():
    async def factory(spec: BotSpec, session_key: str, session_path: Path) -> BotSlot:
        return BotSlot(
            key=session_key,
            root=session_path.parent,
            project_key=f"{spec.metadata.tenant_id}:{spec.metadata.project_id}",
            session_path=str(session_path),
            bot_id=spec.metadata.id,
            runtime=_FakeRuntime(),
            chat=None,
        )

    return factory


def test_gateway_run_delegated_turn_isolates_session_and_enforces_timeout(tmp_path: Path) -> None:
    async def scenario() -> None:
        caller = _spec("risk-monitor")
        target = _spec("strategy-eval", max_tokens=400)
        store = BotStore(tmp_path / "gateway.db")
        adapter = _FakeAdapter()
        turns: list[TurnContext] = []

        async def runner(ctx: TurnContext) -> None:
            turns.append(ctx)
            await ctx.emit(AgentEvent(type="message_update"))
            # Emit a text delta via throttler would require message_update event;
            # simply mark the turn complete.
            await ctx.emit(AgentEvent(type="agent_end", termination="stop", turns=1))

        gw = BotGateway(
            [caller, target],
            store=store,
            data_dir=tmp_path / "data",
            slot_factory=_slot_factory(),
            turn_runner=runner,
        )
        gw.register_adapter(adapter)
        await gw.start()
        try:
            ctx = _ctx(budget=400, unattended="read_only")
            result = await gw.run_delegated_turn(
                target_spec=target,
                parent_spec=caller,
                prompt="请评估策略",
                session_key="t1:p1:strategy-eval:delegation:trace-1:hop1",
                ctx=ctx,
                timeout_sec=2.0,
                token_budget=400,
            )
            assert result["status"] == "ok"
            assert result["target_bot_id"] == "strategy-eval"
            assert result["trace_id"] == "trace-1"
            assert turns and turns[0].call_chain == ("risk-monitor", "strategy-eval")
            assert turns[0].unattended_policy == "read_only"
            # Child slot gets an isolated delegation session route, not the chat slot.
            routes = store.list_session_routes(bot_id="strategy-eval")
            assert routes and ":delegation:trace-1:hop1" in routes[0].session_key
            # Unattended child inherited read-only policy and restored it after.
            child_slot = turns[0].slot
            assert child_slot.runtime.agent.before_tool_call is None
            # delegate_to_bot tool is injected for the child slot too.
            assert any(
                t.name == DELEGATE_TOOL_NAME for t in child_slot.runtime.agent.tools
            )

            # Timeout: a slow child is cancelled cooperatively and returns status=timeout.
            slow_started = asyncio.Event()

            async def slow_runner(ctx2: TurnContext) -> None:
                slow_started.set()
                await asyncio.sleep(5)

            gw._turn_runner = slow_runner  # type: ignore[assignment]
            res2 = await gw.run_delegated_turn(
                target_spec=target,
                parent_spec=caller,
                prompt="慢任务",
                session_key="t1:p1:strategy-eval:delegation:trace-1:hop2",
                ctx=_ctx(),
                timeout_sec=0.05,
                token_budget=400,
            )
            assert res2["status"] == "timeout"
            assert "timed out" in res2["error"]

            # Cross-tenant target is refused at the gateway layer as well.
            foreign = _spec("foreign", tenant="t9")
            res3 = await gw.run_delegated_turn(
                target_spec=foreign,
                parent_spec=caller,
                prompt="x",
                session_key="s",
                ctx=_ctx(),
                timeout_sec=1.0,
                token_budget=10,
            )
            assert res3["status"] == "unauthorized"
        finally:
            await gw.stop()

    asyncio.run(scenario())


def test_gateway_serializes_same_delegated_session(tmp_path: Path) -> None:
    async def scenario() -> None:
        caller = _spec("risk-monitor")
        target = _spec("strategy-eval")
        store = BotStore(tmp_path / "gateway.db")
        entered: list[str] = []
        release = asyncio.Event()
        first_started = asyncio.Event()

        async def runner(ctx: TurnContext) -> None:
            entered.append(ctx.prompt)
            first_started.set()
            await release.wait()
            await ctx.emit(AgentEvent(type="agent_end", termination="stop", turns=1))

        gw = BotGateway(
            [caller, target],
            store=store,
            data_dir=tmp_path / "data",
            slot_factory=_slot_factory(),
            turn_runner=runner,
        )
        gw.register_adapter(_FakeAdapter())
        await gw.start()
        try:
            common = {
                "target_spec": target,
                "parent_spec": caller,
                "session_key": "t1:p1:strategy-eval:delegation:trace-1:hop1",
                "timeout_sec": 2.0,
                "token_budget": 400,
            }
            first = asyncio.create_task(
                gw.run_delegated_turn(prompt="first", ctx=_ctx(), **common)
            )
            await asyncio.wait_for(first_started.wait(), timeout=1.0)
            second = asyncio.create_task(
                gw.run_delegated_turn(prompt="second", ctx=_ctx(), **common)
            )
            await asyncio.sleep(0.05)
            assert entered == ["first"]
            release.set()
            results = await asyncio.wait_for(
                asyncio.gather(first, second), timeout=2.0
            )
            assert [result["status"] for result in results] == ["ok", "ok"]
            assert len(entered) == 2
        finally:
            await gw.stop()

    asyncio.run(scenario())


def test_gateway_injects_delegate_tool_and_parent_chain_on_trigger(tmp_path: Path) -> None:
    async def scenario() -> None:
        doc_spec = load_bot_spec_dict(
            {
                "apiVersion": "zenbot/v1",
                "kind": "BotSpec",
                "metadata": {"id": "risk-monitor", "name": "Risk", "tenant_id": "t1", "project_id": "p1"},
                "capabilities": {"read_only": True, "tools_allow": [DELEGATE_TOOL_NAME, "read_file"]},
                "channels": [{"id": "mock-1", "type": "mock", "routing": {"group_policy": "all"}}],
                "triggers": [
                    {
                        "id": "daily",
                        "type": "cron",
                        "schedule": "every 1m",
                        "prompt": "巡检",
                        "deliver_to": {"channel_id": "mock-1", "target_id": "c1"},
                    }
                ],
            }
        )
        store = BotStore(tmp_path / "gateway.db")
        adapter = _FakeAdapter()
        seen: list[TurnContext] = []

        async def runner(ctx: TurnContext) -> None:
            seen.append(ctx)
            tool = next(t for t in ctx.slot.runtime.agent.tools if t.name == DELEGATE_TOOL_NAME)
            assert tool.description
            assert ctx.slot.delegation_holder is not None
            active = ctx.slot.delegation_holder.active()
            assert active.call_chain == ("risk-monitor",)
            assert active.unattended_policy == "read_only"
            assert active.max_hops == 3
            await ctx.emit(AgentEvent(type="agent_end", termination="stop", turns=1))

        gw = BotGateway(
            [doc_spec],
            store=store,
            data_dir=tmp_path / "data",
            slot_factory=_slot_factory(),
            turn_runner=runner,
        )
        gw.register_adapter(adapter)
        now = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
        sched = TriggerScheduler(gw.router.list_bots(), store, gw, clock=lambda: now)
        gw.attach_trigger_scheduler(sched)
        await gw.start()
        try:
            env = sched.make_envelope(sched.get_trigger("daily"), 0.0, idempotency_key="k1")  # type: ignore[arg-type]
            assert await gw.handle_trigger(env) == "completed"
            assert seen
        finally:
            await gw.stop()

    asyncio.run(scenario())
