"""Tests for local quota enforcement and pluggable KMS secret backends."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from zenagent.bot.gateway import BotGateway, BotSlot, TurnContext
from zenagent.bot.protocol import (
    ChannelCapabilities,
    ChannelHealth,
    DeliveryReceipt,
    ExternalSender,
    InboundEnvelope,
    OutboundEnvelope,
    TextBlock,
)
from zenagent.bot.quota import QuotaGuard
from zenagent.bot.secrets import (
    REDACTED,
    EnvBackend,
    FileBackend,
    KeychainBackend,
    KmsSecretBackend,
    SecretResolutionError,
    SecretResolver,
)
from zenagent.bot.spec import BotSpec, load_bot_spec_dict
from zenagent.bot.store import BotStore
from zenagent.events import AgentEvent


def _spec(max_daily_usd: float = 1.0) -> BotSpec:
    return load_bot_spec_dict(
        {
            "apiVersion": "zenbot/v1",
            "kind": "BotSpec",
            "metadata": {"id": "ops-bot", "name": "OpsBot"},
            "channels": [
                {
                    "id": "mock-1",
                    "type": "mock",
                    "routing": {"dm_policy": "open", "group_policy": "all"},
                }
            ],
            "governance": {"budget": {"max_daily_usd": max_daily_usd}},
        }
    )


def test_quota_guard_accumulates_and_blocks_over_daily_limit(tmp_path: Path) -> None:
    store = BotStore(tmp_path / "gateway.db")
    now = datetime(2026, 1, 2, 12, 0, tzinfo=UTC)
    guard = QuotaGuard(store, clock=lambda: now)
    spec = _spec(max_daily_usd=1.0)

    first = guard.check(spec)
    assert first.allowed
    guard.record(spec, tokens_in=100, tokens_out=50, cost_usd=0.4)
    rec = store.get_usage_daily("ops-bot", "2026-01-02")
    assert rec is not None
    assert rec.tokens_in == 100 and rec.tokens_out == 50
    assert rec.runs == 1
    assert guard.check(spec).allowed

    guard.record(spec, tokens_in=20, tokens_out=10, cost_usd=0.7)
    rec2 = store.get_usage_daily("ops-bot", "2026-01-02")
    assert rec2 is not None and rec2.cost_usd == pytest.approx(1.1)
    blocked = guard.check(spec)
    assert not blocked.allowed
    assert blocked.reason == "daily_budget_exceeded"
    assert "预算" in blocked.message()

    # Next UTC day starts fresh.
    assert guard.check(spec, now=datetime(2026, 1, 3, 0, 1, tzinfo=UTC)).allowed


def test_quota_guard_blocks_gateway_inbound_turn(tmp_path: Path) -> None:
    async def scenario() -> None:
        store = BotStore(tmp_path / "gateway.db")
        adapter = _QuietAdapter()
        ran: list[TurnContext] = []

        async def runner(ctx: TurnContext) -> None:
            ran.append(ctx)
            await ctx.emit(AgentEvent(type="agent_end", termination="stop", turns=1))

        spec = _spec(max_daily_usd=0.5)
        store.add_usage_daily(bot_id="ops-bot", day=datetime.now(UTC).strftime("%Y-%m-%d"), cost_usd=0.6)
        gw = BotGateway(
            [spec],
            store=store,
            data_dir=tmp_path / "data",
            slot_factory=_noop_slot,
            turn_runner=runner,
        )
        gw.register_adapter(adapter)
        await gw.start()
        try:
            await gw.handle_inbound(
                InboundEnvelope(
                    event_id="e1",
                    channel_type="mock",
                    account_id="mock-1",
                    chat_type="dm",
                    chat_id="c1",
                    message_id="m1",
                    sender=ExternalSender(platform_uid="u1", display_name="u1"),
                    content_blocks=[TextBlock(text="hello")],
                )
            )
            await asyncio.sleep(0.02)
            assert ran == []
            assert any("预算" in (env.text or "") for env in adapter.sent)
            audits = store.query_audit_logs(event_type="quota.rejected")
            assert len(audits) == 1
        finally:
            await gw.stop()

    asyncio.run(scenario())


class _QuietAdapter:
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


async def _noop_slot(spec: BotSpec, session_key: str, session_path: Path) -> BotSlot:
    return BotSlot(
        key=session_key,
        root=session_path.parent,
        project_key=f"{spec.metadata.tenant_id}:{spec.metadata.project_id}",
        session_path=str(session_path),
        bot_id=spec.metadata.id,
    )


def test_env_file_and_keychain_backends(tmp_path: Path) -> None:
    secrets_dir = tmp_path / "secrets"
    (secrets_dir / "team").mkdir(parents=True)
    (secrets_dir / "team" / "db.json").write_text(
        '{"password": "file_pw_12345"}', encoding="utf-8"
    )
    resolver = SecretResolver(
        env={"CUSTOM_REF": "env_value_999"},
        backends=[
            EnvBackend(env={"ZENBOT_SECRET_TEAM_API": "env_team_secret_123"}),
            FileBackend(secrets_dir),
            KeychainBackend(lookup=lambda svc, acct: "kc_value_777" if acct == "shared/k" else None),
        ],
    )
    # env backend resolves via the standard ZENBOT_SECRET_* var name
    assert resolver.resolve("secret://team/api") == "env_team_secret_123"
    # file backend resolves structured JSON secrets
    assert resolver.resolve_dict("secret://team/db") == {"password": "file_pw_12345"}
    # custom backends are consulted after the built-in chain
    assert resolver.resolve("secret://shared/k") == "kc_value_777"
    # resolved backend values are redacted automatically
    assert resolver.redact("leaked env_team_secret_123 and file_pw_12345") == (
        f"leaked {REDACTED} and {REDACTED}"
    )


def test_kms_backend_ttl_cache_and_redaction() -> None:
    now = [100.0]
    fetches: list[str] = []
    resolver = SecretResolver(env={})

    def fetcher(name: str) -> str | None:
        fetches.append(name)
        if name == "prod/api":
            return "kms_plaintext_value_42"
        return None

    kms = KmsSecretBackend(
        fetcher,
        ttl_sec=10.0,
        clock=lambda: now[0],
        on_resolved=resolver.register_secret,
    )
    resolver_with_kms = SecretResolver(env={}, kms_backend=kms)
    kms._on_resolved = resolver_with_kms.register_secret

    assert resolver_with_kms.resolve("secret://prod/api") == "kms_plaintext_value_42"
    assert resolver_with_kms.resolve("secret://prod/api") == "kms_plaintext_value_42"
    assert fetches == ["prod/api"]  # second hit served from TTL cache
    assert resolver_with_kms.redact("value=kms_plaintext_value_42") == f"value={REDACTED}"
    assert resolver_with_kms.kms_backend is kms

    # Negative cache: a missing secret is not re-fetched within TTL.
    with pytest.raises(SecretResolutionError):
        resolver_with_kms.resolve("secret://prod/missing")
    with pytest.raises(SecretResolutionError):
        resolver_with_kms.resolve("secret://prod/missing")
    assert fetches.count("prod/missing") == 1

    # TTL expiry triggers a fresh fetch.
    now[0] += 11.0
    assert resolver_with_kms.resolve("secret://prod/api") == "kms_plaintext_value_42"
    assert fetches.count("prod/api") == 2

    # Manual invalidation clears the cache immediately.
    kms.invalidate("prod/api")
    assert resolver_with_kms.resolve("secret://prod/api") == "kms_plaintext_value_42"
    assert fetches.count("prod/api") == 3
    kms.invalidate()
    assert resolver_with_kms.resolve("secret://prod/api") == "kms_plaintext_value_42"
    assert fetches.count("prod/api") == 4
    assert resolver.redact("nope") == "nope"


def _usage_message(tokens_in: int, tokens_out: int, cost: float):
    from zenagent.types import AssistantMessage, Cost, Usage

    return AssistantMessage(
        content=[],
        provider="test",
        model="test-model",
        usage=Usage(
            input=tokens_in,
            output=tokens_out,
            cost=Cost(total=cost),
        ),
        stop_reason="stop",
        timestamp=0,
    )


def test_record_slot_usage_records_only_turn_deltas(tmp_path: Path) -> None:
    from types import SimpleNamespace

    store = BotStore(tmp_path / "gateway.db")
    spec = _spec(max_daily_usd=50.0)
    gw = BotGateway([spec], store=store, data_dir=tmp_path / "data")
    fixed = datetime(2026, 1, 2, 12, 0, tzinfo=UTC)
    gw._quota = QuotaGuard(store, clock=lambda: fixed)
    runtime = SimpleNamespace(
        agent=SimpleNamespace(messages=[_usage_message(100, 50, 0.4)])
    )
    slot = BotSlot(
        key="session-1",
        root=tmp_path,
        project_key="t1:p1",
        session_path=str(tmp_path / "session.jsonl"),
        bot_id="ops-bot",
        runtime=runtime,
    )

    gw._record_slot_usage(spec, slot)
    rec = store.get_usage_daily("ops-bot", "2026-01-02")
    assert rec is not None
    assert rec.tokens_in == 100
    assert rec.tokens_out == 50
    assert rec.cost_usd == pytest.approx(0.4)
    assert rec.runs == 1

    runtime.agent.messages.append(_usage_message(30, 20, 0.3))
    gw._record_slot_usage(spec, slot)
    rec2 = store.get_usage_daily("ops-bot", "2026-01-02")
    assert rec2 is not None
    assert rec2.tokens_in == 130
    assert rec2.tokens_out == 70
    assert rec2.cost_usd == pytest.approx(0.7)
    assert rec2.runs == 2


def test_new_slot_usage_baseline_does_not_recount_resumed_transcript(tmp_path: Path) -> None:
    from types import SimpleNamespace

    store = BotStore(tmp_path / "gateway.db")
    spec = _spec(max_daily_usd=50.0)
    runtime = SimpleNamespace(
        agent=SimpleNamespace(messages=[_usage_message(40, 20, 0.2)])
    )

    async def factory(_spec, session_key: str, session_path: Path) -> BotSlot:
        return BotSlot(
            key=session_key,
            root=tmp_path,
            project_key="t1:p1",
            session_path=str(session_path),
            bot_id="ops-bot",
            runtime=runtime,
        )

    gw = BotGateway(
        [spec],
        store=store,
        data_dir=tmp_path / "data",
        slot_factory=factory,
    )
    fixed = datetime(2026, 1, 2, 12, 0, tzinfo=UTC)
    gw._quota = QuotaGuard(store, clock=lambda: fixed)

    async def scenario() -> None:
        slot = await gw._get_or_spawn_slot(
            spec, "session-1", tmp_path / "session.jsonl"
        )
        gw._record_slot_usage(spec, slot)
        runtime.agent.messages.append(_usage_message(10, 5, 0.1))
        gw._record_slot_usage(spec, slot)

    asyncio.run(scenario())
    rec = store.get_usage_daily("ops-bot", "2026-01-02")
    assert rec is not None
    assert rec.tokens_in == 10
    assert rec.tokens_out == 5
    assert rec.cost_usd == pytest.approx(0.1)
    assert rec.runs == 2
