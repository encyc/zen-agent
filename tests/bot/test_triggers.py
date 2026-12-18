"""Tests for ``zenagent.bot.triggers`` and gateway unattended trigger handling."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from zenagent.bot.delegation import DELEGATE_TOOL_NAME
from zenagent.bot.gateway import BotGateway, BotSlot, TurnContext
from zenagent.bot.protocol import (
    ChannelCapabilities,
    ChannelHealth,
    DeliveryReceipt,
    DeliveryTarget,
    OutboundEnvelope,
)
from zenagent.bot.spec import BotSpec, load_bot_spec_dict
from zenagent.bot.store import BotStore
from zenagent.bot.triggers import (
    TriggerEnvelope,
    TriggerScheduler,
    is_in_quiet_hours,
)


def _bot(
    bot_id: str = "ops-bot",
    *,
    triggers: list[dict[str, Any]] | None = None,
    read_only: bool = False,
    tools_allow: tuple[str, ...] | None = None,
    delegates: bool = False,
    approval_mode: str = "ask",
) -> BotSpec:
    doc: dict[str, Any] = {
        "apiVersion": "zenbot/v1",
        "kind": "BotSpec",
        "metadata": {"id": bot_id, "name": "OpsBot", "tenant_id": "t1", "project_id": "p1"},
        "capabilities": {
            "read_only": read_only,
            "tools_allow": list(tools_allow) if tools_allow is not None else (
                ["read_file", DELEGATE_TOOL_NAME] if delegates else None
            ),
        },
        "channels": [
            {
                "id": "mock-1",
                "type": "mock",
                "routing": {"group_policy": "all", "session_scope": "chat"},
            }
        ],
        "interaction": {"approval": {"mode": approval_mode}},
        "triggers": triggers or [],
        "governance": {"budget": {"max_tokens_per_run": 1000, "max_daily_usd": 5.0}},
    }
    return load_bot_spec_dict(doc)


def _trigger(
    tid: str = "daily-check",
    *,
    schedule: str = "every 1m",
    prompt: str = "检查服务健康",
    quiet_hours: str | None = None,
    concurrency: str = "skip",
    timezone: str = "UTC",
    delivery: dict[str, str] | None = None,
    unattended_policy: str = "read_only",
) -> dict[str, Any]:
    return {
        "id": tid,
        "type": "cron",
        "schedule": schedule,
        "timezone": timezone,
        "prompt": prompt,
        "quiet_hours": quiet_hours,
        "concurrency": concurrency,
        "unattended_policy": unattended_policy,
        "deliver_to": delivery or {"channel_id": "mock-1", "target_id": "c1"},
    }


class _RecordingGateway:
    def __init__(self, *, delay: float = 0.0) -> None:
        self.calls: list[TriggerEnvelope] = []
        self.started = asyncio.Event()
        self.release: asyncio.Event | None = None
        self.delay = delay

    async def handle_trigger(self, envelope: TriggerEnvelope) -> str:
        self.calls.append(envelope)
        self.started.set()
        if self.release is not None:
            await self.release.wait()
        if self.delay:
            await asyncio.sleep(self.delay)
        return f"ok:{envelope.trigger_id}"


def test_quiet_hours_cross_midnight_and_timezone() -> None:
    # 23:30 UTC is inside 22:00-08:00
    assert is_in_quiet_hours(
        datetime(2026, 1, 1, 23, 30, tzinfo=UTC), "22:00-08:00", "UTC"
    )
    # 07:59 inside, 08:00 outside (half-open)
    assert is_in_quiet_hours(
        datetime(2026, 1, 1, 7, 59, tzinfo=UTC), "22:00-08:00", "UTC"
    )
    assert not is_in_quiet_hours(
        datetime(2026, 1, 1, 8, 0, tzinfo=UTC), "22:00-08:00", "UTC"
    )
    assert not is_in_quiet_hours(
        datetime(2026, 1, 1, 12, 0, tzinfo=UTC), "22:00-08:00", "UTC"
    )
    # Same-day window
    assert is_in_quiet_hours(
        datetime(2026, 1, 1, 9, 15, tzinfo=UTC), "09:00-10:00", "UTC"
    )
    # Timezone conversion: 01:30 UTC == 09:30 Asia/Shanghai
    assert is_in_quiet_hours(
        datetime(2026, 1, 1, 1, 30, tzinfo=UTC), "09:00-10:00", "Asia/Shanghai"
    )
    assert not is_in_quiet_hours(
        datetime(2026, 1, 1, 1, 30, tzinfo=UTC), "09:00-10:00", "UTC"
    )
    assert not is_in_quiet_hours(datetime(2026, 1, 1, 1, 0, tzinfo=UTC), None, "UTC")
    with pytest.raises(ValueError, match="HH:MM-HH:MM"):
        is_in_quiet_hours(datetime(2026, 1, 1, 1, 0, tzinfo=UTC), "nope", "UTC")


def test_scheduler_tick_fires_due_slot_and_is_idempotent(tmp_path: Path) -> None:
    now = [datetime(2026, 1, 1, 10, 0, 10, tzinfo=UTC)]

    def clock() -> datetime:
        return now[0]

    store = BotStore(tmp_path / "gateway.db")
    gateway = _RecordingGateway()
    scheduler = TriggerScheduler(
        [_bot(triggers=[_trigger()])],
        store,
        gateway,
        clock=clock,
    )

    # Nothing due at the anchor time itself (slot is strictly after anchor).
    assert asyncio.run(scheduler.tick_once()) == []

    now[0] = now[0] + timedelta(seconds=120)
    records = asyncio.run(scheduler.tick_once())
    assert len(records) == 1
    rec = records[0]
    assert rec.state == "completed"
    assert rec.trigger_id == "daily-check"
    assert rec.bot_id == "ops-bot"
    assert rec.idempotency_key.startswith("trigger:ops-bot:daily-check:")
    assert len(gateway.calls) == 1
    env = gateway.calls[0]
    assert env.origin == "cron"
    assert env.unattended_policy == "read_only"
    assert env.deliver_to == DeliveryTarget(channel_id="mock-1", chat_id="c1")
    assert env.tenant_id == "t1" and env.project_id == "p1"

    # Re-running the same slot never double-fires (idempotency key / anchor).
    assert asyncio.run(scheduler.tick_once()) == []
    assert len(gateway.calls) == 1

    # A later minute fires exactly once more.
    now[0] = now[0] + timedelta(seconds=60)
    later = asyncio.run(scheduler.tick_once())
    assert len(later) == 1
    assert len(gateway.calls) == 2
    assert store.get_trigger_run_by_key(later[0].idempotency_key) is not None


def test_scheduler_uses_trigger_timezone(tmp_path: Path) -> None:
    import os
    import time

    old_tz = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    try:
        now = [datetime(2026, 1, 1, 0, 0, 10, tzinfo=UTC)]
        store = BotStore(tmp_path / "gateway.db")
        gateway = _RecordingGateway()
        scheduler = TriggerScheduler(
            [
                _bot(
                    triggers=[
                        _trigger(
                            schedule="daily 09:30", timezone="Asia/Shanghai"
                        )
                    ]
                )
            ],
            store,
            gateway,
            clock=lambda: now[0],
        )

        now[0] = datetime(2026, 1, 1, 1, 0, 10, tzinfo=UTC)
        assert asyncio.run(scheduler.tick_once()) == []
        now[0] = datetime(2026, 1, 1, 1, 30, 10, tzinfo=UTC)
        records = asyncio.run(scheduler.tick_once())
        assert len(records) == 1
        assert records[0].scheduled_at == datetime(2026, 1, 1, 1, 30, tzinfo=UTC)
    finally:
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        time.tzset()


def test_scheduler_skips_quiet_hours_with_audit(tmp_path: Path) -> None:
    now = [datetime(2026, 1, 1, 10, 0, 10, tzinfo=UTC)]
    store = BotStore(tmp_path / "gateway.db")
    gateway = _RecordingGateway()
    scheduler = TriggerScheduler(
        [_bot(triggers=[_trigger(quiet_hours="09:00-11:00")])],
        store,
        gateway,
        clock=lambda: now[0],
    )
    now[0] = now[0] + timedelta(seconds=120)
    records = asyncio.run(scheduler.tick_once())
    assert len(records) == 1
    assert records[0].state == "skipped_quiet_hours"
    assert gateway.calls == []
    audits = store.query_audit_logs(event_type="trigger.skipped_quiet_hours")
    assert len(audits) == 1


def test_same_trigger_id_on_two_bots_fires_both(tmp_path: Path) -> None:
    now = [datetime(2026, 1, 1, 10, 0, 10, tzinfo=UTC)]
    store = BotStore(tmp_path / "gateway.db")
    gateway = _RecordingGateway()
    scheduler = TriggerScheduler(
        [
            _bot("bot-a", triggers=[_trigger()]),
            _bot("bot-b", triggers=[_trigger()]),
        ],
        store,
        gateway,
        clock=lambda: now[0],
    )

    now[0] += timedelta(seconds=120)
    records = asyncio.run(scheduler.tick_once())

    assert {record.bot_id for record in records} == {"bot-a", "bot-b"}
    assert all(record.state == "completed" for record in records)
    assert len(gateway.calls) == 2
    assert len({record.idempotency_key for record in records}) == 2
    assert all(record.bot_id in record.idempotency_key for record in records)


def test_trigger_anchor_is_scoped_by_bot(tmp_path: Path) -> None:
    now = [datetime(2026, 1, 1, 10, 0, 10, tzinfo=UTC)]
    store = BotStore(tmp_path / "gateway.db")
    gateway = _RecordingGateway()
    scheduler = TriggerScheduler(
        [
            _bot("bot-a", triggers=[_trigger()]),
            _bot("bot-b", triggers=[_trigger()]),
        ],
        store,
        gateway,
        clock=lambda: now[0],
    )
    later = now[0] + timedelta(seconds=120)
    assert store.record_trigger_run_if_new(
        trigger_id="daily-check",
        bot_id="bot-a",
        idempotency_key="seed-a",
        scheduled_at=later,
        started_at=later,
        state="completed",
    )
    now[0] = later

    records = asyncio.run(scheduler.tick_once())

    assert [record.bot_id for record in records] == ["bot-b"]
    assert [call.bot_id for call in gateway.calls] == ["bot-b"]


def test_tick_once_runs_due_items_concurrently(tmp_path: Path) -> None:
    async def scenario() -> None:
        now = [datetime(2026, 1, 1, 10, 0, 10, tzinfo=UTC)]
        store = BotStore(tmp_path / "gateway.db")
        both_started = asyncio.Event()
        started: list[str] = []

        async def handle(env: TriggerEnvelope) -> str:
            started.append(env.trigger_id)
            if len(started) == 2:
                both_started.set()
            await asyncio.wait_for(both_started.wait(), timeout=0.5)
            return "ok"

        class ConcurrentGateway:
            async def handle_trigger(self, env: TriggerEnvelope) -> str:
                return await handle(env)

        scheduler = TriggerScheduler(
            [
                _bot(
                    triggers=[
                        _trigger("first"),
                        _trigger("second"),
                    ]
                )
            ],
            store,
            ConcurrentGateway(),
            clock=lambda: now[0],
        )
        now[0] += timedelta(seconds=120)
        records = await asyncio.wait_for(scheduler.tick_once(), timeout=2.0)
        assert {record.trigger_id for record in records} == {"first", "second"}
        assert all(record.state == "completed" for record in records)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("outcome", "state"),
    [
        ("failed: quota exhausted", "failed"),
        ("skipped: session busy", "skipped_busy"),
    ],
)
def test_outcome_string_marks_run_not_completed(
    tmp_path: Path, outcome: str, state: str
) -> None:
    class OutcomeGateway:
        async def handle_trigger(self, env: TriggerEnvelope) -> str:
            return outcome

    now = [datetime(2026, 1, 1, 10, 0, 10, tzinfo=UTC)]
    store = BotStore(tmp_path / "gateway.db")
    scheduler = TriggerScheduler(
        [_bot(triggers=[_trigger()])],
        store,
        OutcomeGateway(),
        clock=lambda: now[0],
    )
    now[0] += timedelta(seconds=120)
    records = asyncio.run(scheduler.tick_once())
    assert len(records) == 1
    assert records[0].state == state
    if state == "failed":
        assert records[0].error == "quota exhausted"


def test_start_recovers_stale_running_runs(tmp_path: Path) -> None:
    async def scenario() -> None:
        now = datetime(2026, 1, 1, 10, 0, 10, tzinfo=UTC)
        stale_at = now - timedelta(hours=1)
        store = BotStore(tmp_path / "gateway.db")
        assert store.record_trigger_run_if_new(
            trigger_id="daily-check",
            bot_id="ops-bot",
            idempotency_key="stale-run",
            scheduled_at=stale_at,
            started_at=stale_at,
            state="running",
        )
        scheduler = TriggerScheduler(
            [_bot(triggers=[_trigger(schedule="daily 09:30")])],
            store,
            _RecordingGateway(),
            clock=lambda: now,
        )
        await scheduler.start()
        try:
            record = store.get_trigger_run_by_key("stale-run")
            assert record is not None
            assert record.state == "failed"
            assert record.ended_at is not None
            assert record.summary
            assert record.error
        finally:
            await scheduler.stop()

    asyncio.run(scenario())


def test_start_does_not_recover_a_fresh_active_run(tmp_path: Path) -> None:
    async def scenario() -> None:
        now = [datetime(2026, 1, 1, 10, 0, 10, tzinfo=UTC)]
        store = BotStore(tmp_path / "gateway.db")
        started = asyncio.Event()
        release = asyncio.Event()

        class BlockingGateway:
            async def handle_trigger(self, env: TriggerEnvelope) -> str:
                started.set()
                await release.wait()
                return "ok"

        first = TriggerScheduler(
            [_bot("bot-b", triggers=[_trigger()])],
            store,
            BlockingGateway(),
            clock=lambda: now[0],
        )
        now[0] += timedelta(seconds=120)
        tick = asyncio.create_task(first.tick_once())
        await asyncio.wait_for(started.wait(), timeout=1.0)
        active = store.get_active_trigger_run("daily-check", bot_id="bot-b")
        assert active is not None and active.state == "running"
        now[0] += timedelta(seconds=400)

        second = TriggerScheduler(
            [_bot("bot-a", triggers=[_trigger()])],
            store,
            _RecordingGateway(),
            clock=lambda: now[0],
        )
        await second.start()
        try:
            still_running = store.get_trigger_run(active.id)
            assert still_running is not None
            assert still_running.state == "running"
        finally:
            await second.stop()
        release.set()
        records = await asyncio.wait_for(tick, timeout=1.0)
        assert records[0].state == "completed"

    asyncio.run(scenario())


def test_cancelling_a_queued_due_item_records_cancelled(tmp_path: Path) -> None:
    async def scenario() -> None:
        now = [datetime(2026, 1, 1, 10, 0, 10, tzinfo=UTC)]
        store = BotStore(tmp_path / "gateway.db")
        started = asyncio.Event()
        release = asyncio.Event()

        class BlockingGateway:
            async def handle_trigger(self, env: TriggerEnvelope) -> str:
                if env.trigger_id == "first":
                    started.set()
                    await release.wait()
                return "ok"

        scheduler = TriggerScheduler(
            [
                _bot(
                    triggers=[
                        _trigger("first"),
                        _trigger("second"),
                    ]
                )
            ],
            store,
            BlockingGateway(),
            max_concurrent_triggers=1,
            clock=lambda: now[0],
        )
        now[0] += timedelta(seconds=120)
        tick = asyncio.create_task(scheduler.tick_once())
        await asyncio.wait_for(started.wait(), timeout=1.0)
        await asyncio.sleep(0.05)  # second item is waiting on the semaphore
        tick.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tick
        release.set()
        await asyncio.sleep(0.05)

        states = {
            record.trigger_id: record.state
            for record in store.list_trigger_runs(bot_id="ops-bot")
        }
        assert states == {"first": "cancelled", "second": "cancelled"}

    asyncio.run(scenario())


def test_scheduler_concurrency_skip_and_replace(tmp_path: Path) -> None:
    async def scenario() -> None:
        # skip: a running slot causes the next due slot to be skipped_busy
        now = [datetime(2026, 1, 1, 10, 0, 10, tzinfo=UTC)]
        store = BotStore(tmp_path / "skip.db")
        gw = _RecordingGateway()
        gw.release = asyncio.Event()
        sched = TriggerScheduler(
            [_bot(triggers=[_trigger(concurrency="skip")])],
            store,
            gw,
            max_concurrent_triggers=2,
            clock=lambda: now[0],
        )
        now[0] += timedelta(seconds=120)
        first = asyncio.create_task(sched.tick_once())
        await asyncio.wait_for(gw.started.wait(), timeout=1.0)
        now[0] += timedelta(seconds=60)
        second = await sched.tick_once()
        assert len(second) == 1
        assert second[0].state == "skipped_busy"
        gw.release.set()
        first_records = await first
        assert first_records[0].state == "completed"

        # replace: cancels the in-flight task and starts a new run
        now2 = [datetime(2026, 1, 1, 10, 0, 10, tzinfo=UTC)]
        store2 = BotStore(tmp_path / "replace.db")
        gw2 = _RecordingGateway()
        first_started = asyncio.Event()
        unblock_first = asyncio.Event()
        starts = 0

        async def blocking(env: TriggerEnvelope) -> str:
            nonlocal starts
            starts += 1
            if starts == 1:
                first_started.set()
                await unblock_first.wait()
            return f"ok:{starts}"

        gw2.handle_trigger = blocking  # type: ignore[method-assign]
        sched2 = TriggerScheduler(
            [_bot(triggers=[_trigger(concurrency="replace")])],
            store2,
            gw2,
            max_concurrent_triggers=2,
            clock=lambda: now2[0],
        )
        now2[0] += timedelta(seconds=120)
        first_task = asyncio.create_task(sched2.tick_once())
        await asyncio.wait_for(first_started.wait(), timeout=1.0)
        now2[0] += timedelta(seconds=60)
        records = await asyncio.wait_for(sched2.tick_once(), timeout=1.0)
        assert records and records[0].state == "completed"
        assert starts == 2
        # The superseded first tick was cancelled cleanly.
        try:
            await first_task
        except asyncio.CancelledError:
            pass
        assert store2.list_trigger_runs(state="cancelled")
        unblock_first.set()

    asyncio.run(scenario())


def test_scheduler_completed_run_and_manual_now(tmp_path: Path) -> None:
    store = BotStore(tmp_path / "gateway.db")
    gateway = _RecordingGateway()
    now = datetime(2026, 1, 1, 10, 0, 10, tzinfo=UTC)
    scheduler = TriggerScheduler(
        [_bot(triggers=[_trigger()])], store, gateway, clock=lambda: now
    )
    rec = asyncio.run(scheduler.run_trigger_now("daily-check", now=now))
    assert rec is not None and rec.state == "completed"
    assert gateway.calls[0].idempotency_key.startswith(
        "trigger:ops-bot:daily-check:manual:"
    )
    rows = scheduler.list_triggers()
    assert rows[0]["trigger_id"] == "daily-check"
    assert rows[0]["last_state"] == "completed"
    with pytest.raises(KeyError):
        asyncio.run(scheduler.run_trigger_now("missing"))


def test_event_trigger_enqueue(tmp_path: Path) -> None:
    store = BotStore(tmp_path / "gateway.db")
    gateway = _RecordingGateway()
    spec = _bot(
        triggers=[
            {
                "id": "on-deploy",
                "type": "event",
                "prompt": "部署完成，检查健康",
                "deliver_to": {"channel_id": "mock-1", "target_id": "c1"},
            }
        ]
    )
    scheduler = TriggerScheduler(
        [spec], store, gateway, clock=lambda: datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
    )
    rec = asyncio.run(scheduler.enqueue_event("on-deploy", origin="webhook"))
    assert rec is not None and rec.state == "completed"
    assert gateway.calls[0].origin == "webhook"
    # {trigger} (event type with no schedule) never fires from tick_once.
    assert asyncio.run(scheduler.tick_once()) == []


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
        self.gate = _FakeGate()


class _FakeGate:
    def __init__(self, mode: str = "auto") -> None:
        self.mode = mode

    def set_mode(self, mode: str) -> None:
        self.mode = mode


class _FakeAdapter:
    channel_type = "mock"
    account_id = "mock-1"
    capabilities = ChannelCapabilities(supports_interactive_cards=True)

    def __init__(self) -> None:
        self.sent: list[OutboundEnvelope] = []

    async def send(self, envelope: OutboundEnvelope) -> DeliveryReceipt:
        self.sent.append(envelope)
        return DeliveryReceipt(status="ok", message_id=f"m_{len(self.sent)}")

    async def health(self) -> ChannelHealth:
        return ChannelHealth(status="healthy")

    async def start(self, on_message: Any, on_interaction: Any) -> None:
        self.on_message = on_message
        self.on_interaction = on_interaction

    async def stop(self) -> None:
        return None


def _fake_slot_factory():
    async def factory(spec: BotSpec, session_key: str, session_path: Path) -> BotSlot:
        return BotSlot(
            key=session_key,
            root=session_path.parent,
            project_key=f"{spec.metadata.tenant_id}:{spec.metadata.project_id}",
            session_path=str(session_path),
            bot_id=spec.metadata.id,
            runtime=_FakeRuntime(),
        )

    return factory


def test_gateway_handle_trigger_enforces_unattended_read_only(tmp_path: Path) -> None:
    async def scenario() -> None:
        store = BotStore(tmp_path / "gateway.db")
        adapter = _FakeAdapter()
        seen: list[TurnContext] = []

        async def runner(ctx: TurnContext) -> None:
            seen.append(ctx)
            runtime = ctx.slot.runtime
            hook = runtime.agent.before_tool_call
            assert hook is not None
            # Write tool is blocked by the unattended read-only policy hook.
            blocked = await hook("bash", {"command": "rm -rf x"}, None)
            assert blocked and blocked.get("block") is True
            assert "read_only" in str(blocked.get("reason"))
            # Read-only tool passes through the policy hook.
            allowed = await hook("read_file", {"path": "a.txt"}, None)
            assert allowed is None
            # delegate_to_bot is injected when capabilities allow it / default.
            assert any(t.name == DELEGATE_TOOL_NAME for t in runtime.agent.tools)
            # SDK-level read_only flag is forced while the unattended turn runs.
            assert runtime._options.read_only is True
            await ctx.emit(
                # minimal agent_end flush
                _agent_end()
            )

        gw = BotGateway(
            [_bot(read_only=True, triggers=[_trigger()])],
            store=store,
            data_dir=tmp_path / "data",
            slot_factory=_fake_slot_factory(),
            turn_runner=runner,
        )
        gw.register_adapter(adapter)
        now = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
        sched = TriggerScheduler(
            gw.router.list_bots(), store, gw, clock=lambda: now
        )
        gw.attach_trigger_scheduler(sched)
        await gw.start()
        try:
            env = sched.make_envelope(
                sched.get_trigger("daily-check"),  # type: ignore[arg-type]
                0.0,
                idempotency_key="trigger:k:1",
            )
            outcome = await gw.handle_trigger(env)
            assert outcome == "completed"
            assert seen and seen[0].unattended_policy == "read_only"
            runtime = seen[0].slot.runtime
            # Policy hook restored once the turn ends.
            assert runtime.agent.before_tool_call is None
            today = datetime.now(UTC).strftime("%Y-%m-%d")
            assert gw.store.get_usage_daily("ops-bot", today) is not None
        finally:
            await gw.stop()
        # route recorded for session observability
        routes = store.list_session_routes(bot_id="ops-bot")
        assert any(":trigger:daily-check" in r.session_key for r in routes)

        # human origin is refused outright
        human = TriggerEnvelope(
            trigger_id="x",
            origin="human",  # type: ignore[arg-type]
            idempotency_key="k",
            bot_id="ops-bot",
            tenant_id="t1",
            project_id="p1",
            prompt="hi",
            deliver_to=DeliveryTarget(channel_id="mock-1", chat_id="c1"),
        )
        with pytest.raises(ValueError, match="non-human"):
            await gw.handle_trigger(human)

    asyncio.run(scenario())


def test_ask_approval_forces_gate_mode_and_restores(tmp_path: Path) -> None:
    async def scenario() -> None:
        store = BotStore(tmp_path / "gateway.db")
        adapter = _FakeAdapter()
        seen: list[TurnContext] = []

        async def runner(ctx: TurnContext) -> None:
            seen.append(ctx)
            runtime = ctx.slot.runtime
            assert runtime.gate.mode == "ask"
            assert runtime.agent.before_tool_call is None
            await ctx.emit(_agent_end())

        gw = BotGateway(
            [
                _bot(
                    approval_mode="auto",
                    triggers=[_trigger(unattended_policy="ask")],
                )
            ],
            store=store,
            data_dir=tmp_path / "data",
            slot_factory=_fake_slot_factory(),
            turn_runner=runner,
        )
        gw.register_adapter(adapter)
        now = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
        sched = TriggerScheduler(
            gw.router.list_bots(), store, gw, clock=lambda: now
        )
        gw.attach_trigger_scheduler(sched)
        await gw.start()
        try:
            env = sched.make_envelope(
                sched.get_trigger("daily-check"),  # type: ignore[arg-type]
                0.0,
                idempotency_key="trigger:ask:1",
            )
            outcome = await gw.handle_trigger(env)
            assert outcome == "completed"
            assert seen and seen[0].unattended_policy == "ask_approval"
            assert seen[0].slot.runtime.gate.mode == "auto"
        finally:
            await gw.stop()

    asyncio.run(scenario())


def test_ask_approval_preserves_read_only_gate_flag(tmp_path: Path) -> None:
    from zenagent.app.permissions import PermissionBroker, PermissionGate

    inner = PermissionGate(mode="auto", read_only=True)
    broker = PermissionBroker(inner)
    gw = BotGateway(
        [_bot(approval_mode="auto")],
        store=BotStore(tmp_path / "gateway.db"),
        data_dir=tmp_path / "data",
    )
    runtime = _FakeRuntime()
    runtime.gate = broker
    slot = BotSlot(
        key="session-1",
        root=tmp_path,
        project_key="t1:p1",
        session_path=str(tmp_path / "session.jsonl"),
        bot_id="ops-bot",
        runtime=runtime,
    )

    gw._apply_unattended_policy(
        slot,
        "ask_approval",
        session_key="session-1",
        trace_id="trace-1",
        bot_id="ops-bot",
    )
    assert broker.mode == "ask"
    assert inner.read_only is True
    gw._reset_unattended_policy(slot)
    assert broker.mode == "auto"
    assert inner.read_only is True


def test_read_only_policy_does_not_clear_gate_read_only(tmp_path: Path) -> None:
    from zenagent.app.permissions import PermissionBroker, PermissionGate

    inner = PermissionGate(mode="auto", read_only=True)
    broker = PermissionBroker(inner)
    gw = BotGateway(
        [_bot()],
        store=BotStore(tmp_path / "gateway.db"),
        data_dir=tmp_path / "data",
    )
    runtime = _FakeRuntime()
    runtime.gate = broker
    slot = BotSlot(
        key="session-1",
        root=tmp_path,
        project_key="t1:p1",
        session_path=str(tmp_path / "session.jsonl"),
        bot_id="ops-bot",
        runtime=runtime,
    )

    gw._apply_unattended_policy(
        slot,
        "read_only",
        session_key="session-1",
        trace_id="trace-1",
        bot_id="ops-bot",
    )
    assert inner.read_only is True
    gw._reset_unattended_policy(slot)
    assert broker.mode == "auto"
    assert inner.read_only is True


def test_ask_approval_fails_closed_without_gate(tmp_path: Path) -> None:
    gw = BotGateway(
        [_bot(approval_mode="auto")],
        store=BotStore(tmp_path / "gateway.db"),
        data_dir=tmp_path / "data",
    )
    runtime = _FakeRuntime()
    runtime.gate = None
    slot = BotSlot(
        key="session-1",
        root=tmp_path,
        project_key="t1:p1",
        session_path=str(tmp_path / "session.jsonl"),
        bot_id="ops-bot",
        runtime=runtime,
    )

    with pytest.raises(RuntimeError, match="ask_approval requires"):
        gw._apply_unattended_policy(
            slot,
            "ask_approval",
            session_key="session-1",
            trace_id="trace-1",
            bot_id="ops-bot",
        )
    gw._reset_unattended_policy(slot)
    assert runtime.agent.before_tool_call is None
    assert slot.unattended_policy is None


def test_trigger_setup_failure_releases_slot_and_restores_gate(tmp_path: Path) -> None:
    async def scenario() -> None:
        created: list[BotSlot] = []

        class FailingAskGate(_FakeGate):
            def set_mode(self, mode: str) -> None:
                if mode == "ask":
                    raise RuntimeError("gate boom")
                self.mode = mode

        async def factory(spec: BotSpec, session_key: str, session_path: Path) -> BotSlot:
            runtime = _FakeRuntime()
            runtime.gate = FailingAskGate("auto")
            slot = BotSlot(
                key=session_key,
                root=tmp_path,
                project_key="t1:p1",
                session_path=str(session_path),
                bot_id=spec.metadata.id,
                runtime=runtime,
            )
            created.append(slot)
            return slot

        async def runner(ctx: TurnContext) -> None:
            raise AssertionError("runner must not run when setup fails")

        store = BotStore(tmp_path / "gateway.db")
        gw = BotGateway(
            [
                _bot(
                    approval_mode="auto",
                    triggers=[_trigger(unattended_policy="ask")],
                )
            ],
            store=store,
            data_dir=tmp_path / "data",
            slot_factory=factory,
            turn_runner=runner,
        )
        gw.register_adapter(_FakeAdapter())
        envelope = TriggerEnvelope(
            trigger_id="daily-check",
            origin="cron",
            idempotency_key="setup-fail",
            bot_id="ops-bot",
            tenant_id="t1",
            project_id="p1",
            prompt="check",
            deliver_to=DeliveryTarget(channel_id="mock-1", chat_id="c1"),
            unattended_policy="ask_approval",
            trace_id="setup-fail",
        )
        with pytest.raises(RuntimeError, match="gate boom"):
            await gw.handle_trigger(envelope)
        assert created
        slot = created[0]
        assert slot.busy is False
        assert slot.unattended_policy is None
        assert slot.runtime.agent.before_tool_call is None
        assert slot.runtime.gate.mode == "auto"
        state = gw._sessions["t1:p1:ops-bot:trigger:daily-check"]
        assert state.active_slot is None
        assert state.abort_token is None

    asyncio.run(scenario())


def _agent_end():
    from zenagent.events import AgentEvent

    return AgentEvent(type="agent_end", termination="stop", turns=1)


def test_cli_bot_triggers_list_and_run(tmp_path: Path, capsys: Any) -> None:
    import json

    from zenagent.cli.bot_cmd import main

    config = tmp_path / "bots" / "ops-bot.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        json.dumps(
            {
                "apiVersion": "zenbot/v1",
                "kind": "BotSpec",
                "metadata": {"id": "ops-bot", "name": "OpsBot"},
                "channels": [
                    {"id": "mock-1", "type": "mock", "routing": {"group_policy": "all"}}
                ],
                "triggers": [
                    {
                        "id": "daily-check",
                        "type": "cron",
                        "schedule": "every 5m",
                        "prompt": "检查",
                        "deliver_to": {"channel_id": "mock-1", "target_id": "c1"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    import tempfile

    data_dir = Path(tempfile.mkdtemp(prefix="zbt-"))

    code = main(
        [
            "triggers",
            "list",
            "--config",
            str(config),
            "--data-dir",
            str(data_dir),
            "--json",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["triggers"][0]["trigger_id"] == "daily-check"
    assert payload["triggers"][0]["bot_id"] == "ops-bot"

    code = main(
        [
            "triggers",
            "run",
            "daily-check",
            "--config",
            str(config),
            "--data-dir",
            str(data_dir),
            "--socket",
            str(data_dir / "control.sock"),
            "--json",
        ]
    )
    out = capsys.readouterr().out
    result = json.loads(out)
    # Without a configured model key the real runtime can only fail here; either
    # outcome is valid as long as the run is recorded and reported honestly.
    assert result["trigger_id"] == "daily-check"
    assert result["state"] in ("completed", "failed")
    assert code == (0 if result["state"] == "completed" else 1)
    assert result.get("run_id")

    code = main(["triggers", "run", "missing", "--config", str(config), "--data-dir", str(data_dir)])
    assert code == 1
