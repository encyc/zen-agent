"""Task-4: Swarm tier routing, strict escalation, and member wire fields."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from zenagent.providers.catalog import Model, ProviderConfig
from zenagent.providers.compat import CompatFlags
from zenagent.providers.router import ProviderRouter, RouterConfig
from zenagent.swarm.board import BoardStore
from zenagent.swarm.runtime import SwarmSession
from zenagent.swarm.store import SwarmStore
from zenagent.swarm.types import MemberRecord
from zenagent.swarm.workspace import SwarmWorkspaceManager
from zenagent.types import AssistantMessage, Cost, TextContent, Usage


def _model(provider: str, model_id: str, *, reasoning: bool = False) -> Model:
    return Model(
        id=model_id,
        provider=provider,
        api="openai-completions",
        base_url=f"https://{provider}.test/v1",
        context_window=128_000,
        max_tokens=16_384,
        reasoning=reasoning,
        cost=Cost(),
        compat=CompatFlags(),
    )


def _catalog() -> dict[str, ProviderConfig]:
    return {
        "openai": ProviderConfig(
            id="openai",
            name="OpenAI",
            base_url="https://openai.test/v1",
            api_key_env="OPENAI_API_KEY",
            adapter="openai-completions",
            models=[_model("openai", "gpt-5", reasoning=True)],
        ),
        "google": ProviderConfig(
            id="google",
            name="Google",
            base_url="https://google.test/v1",
            api_key_env="GOOGLE_API_KEY",
            adapter="openai-completions",
            models=[_model("google", "gemini-2.5-flash")],
        ),
        "anthropic": ProviderConfig(
            id="anthropic",
            name="Anthropic",
            base_url="https://anthropic.test/v1",
            api_key_env="ANTHROPIC_API_KEY",
            adapter="openai-completions",
            models=[_model("anthropic", "claude-sonnet-4-5", reasoning=True)],
        ),
        "zai": ProviderConfig(
            id="zai",
            name="Zai",
            base_url="https://zai.test/v1",
            api_key_env="ZAI_API_KEY",
            adapter="openai-completions",
            models=[_model("zai", "glm-5.3")],
        ),
    }


def _keys(keys: dict[str, str] | None = None):
    default = {
        "OPENAI_API_KEY": "ok",
        "GOOGLE_API_KEY": "gk",
        "ANTHROPIC_API_KEY": "ak",
        "ZAI_API_KEY": "zk",
    }
    if keys:
        default.update(keys)

    def resolve_key(catalog, model):
        provider = catalog.get(model.provider)
        if provider is None:
            return None
        return default.get(provider.api_key_env) or None

    return resolve_key


def _router_config(**overrides) -> RouterConfig:
    base = {
        "enabled": True,
        "fast": "google/gemini-2.5-flash",
        "balanced": "zai/glm-5.3",
        "strong": "anthropic/claude-sonnet-4-5",
    }
    base.update(overrides)
    return RouterConfig(**base)


class FakeWorker:
    def __init__(self, member: MemberRecord, text: str = "done") -> None:
        self.member = member
        self.model = member.model
        self.prompts: list[str] = []
        self._messages: list[Any] = []
        self.aborted = False
        self._text = text

    @property
    def messages(self) -> list[Any]:
        return self._messages

    def abort(self) -> None:
        self.aborted = True

    async def prompt(self, text: str) -> None:
        self.prompts.append(text)
        self._messages.append(
            AssistantMessage(
                content=[TextContent(text=self._text)],
                provider="test",
                model=self.model,
                usage=Usage(),
                stop_reason="stop",
                timestamp=1,
            )
        )


class FakeCallbacks:
    """Host callbacks with a ProviderRouter-backed resolve_worker_route."""

    def __init__(
        self,
        *,
        coordinator_model: str = "openai/gpt-5",
        router_config: RouterConfig | None = None,
        catalog: dict[str, ProviderConfig] | None = None,
        resolve_key=None,
        events: list | None = None,
    ) -> None:
        self.coordinator_model = coordinator_model
        self.router_config = router_config or _router_config()
        self.catalog = catalog or _catalog()
        self.resolve_key = resolve_key or _keys()
        self.events: list[tuple[str, dict[str, Any]]] = events if events is not None else []
        self.created: dict[str, list[FakeWorker]] = {}

    def create_worker_agent(self, member, *, system_prompt, tools, messages):
        agent = FakeWorker(member)
        self.created.setdefault(member.name, []).append(agent)
        return agent

    def list_models(self, *, all: bool = False):
        return [
            {"id": f"{p.id}/{m.id}", "name": m.id}
            for p in self.catalog.values()
            for m in p.models
        ]

    def resolve_model(self, model_spec: str) -> str:
        from zenagent.providers.catalog import resolve_model_ref

        m = resolve_model_ref(self.catalog, model_spec)
        return f"{m.provider}/{m.id}"

    def resolve_worker_route(
        self,
        model_spec: str | None,
        tier: str | None,
        *,
        fallback_model_ref: str,
        strict: bool = False,
    ) -> tuple[str, str, str]:
        from zenagent.providers.catalog import resolve_model_ref

        fallback_model = resolve_model_ref(self.catalog, fallback_model_ref)
        fallback_key = self.resolve_key(self.catalog, fallback_model) or ""
        decision = ProviderRouter.resolve(
            catalog=self.catalog,
            config=self.router_config,
            fallback_model=fallback_model,
            fallback_api_key=fallback_key,
            explicit_model=model_spec or "",
            tier=tier or "",
            strict=strict,
            resolve_key=self.resolve_key,
        )
        resolved_ref = f"{decision.model.provider}/{decision.model.id}"
        effective_tier = decision.requested_tier if decision.source == "tier" else ""
        fallback = (
            f"{decision.requested_tier}:{decision.fallback_reason}"
            if decision.fallback_reason and decision.requested_tier
            else ""
        )
        return resolved_ref, effective_tier or "", fallback

    def get_coordinator_messages(self):
        return []

    def get_coordinator_model(self):
        return self.coordinator_model

    async def on_coordinator_wake(self, messages):
        return None

    async def on_swarm_event(self, event_type, payload):
        self.events.append((event_type, dict(payload)))

    def is_read_only(self):
        return False


def _make_session(
    tmp_path: Path, callbacks: FakeCallbacks, *, swarm_id: str = "swarm-router-1"
) -> SwarmSession:
    store = SwarmStore(tmp_path / "swarm_data")
    return SwarmSession(
        swarm_id=swarm_id,
        base_dir=tmp_path,
        store=store,
        board=BoardStore(store.board_path),
        workspace_manager=SwarmWorkspaceManager(),
        callbacks=callbacks,
    )


def _swarm_tool(session: SwarmSession, caller: str = "coordinator"):
    from zenagent.swarm.tools import build_swarm_tools

    return build_swarm_tools(session, caller=caller)[0]


@pytest.mark.asyncio
async def test_swarm_add_with_tier_routes_and_persists_member_tier(tmp_path):
    cb = FakeCallbacks()
    session = _make_session(tmp_path, cb)
    try:
        tool = _swarm_tool(session)
        res = await tool.execute(
            "c1",
            {"action": "add", "name": "alice", "brief": "parse logs", "tier": "fast"},
            None,
            lambda *a: None,
        )
        assert not res.is_error, res.content[0].text
        payload = json.loads(res.content[0].text)
        member = payload["added"][0]
        assert member["model"] == "google/gemini-2.5-flash"
        assert member["tier"] == "fast"
        assert member["route_fallback"] == ""
        # persisted state carries the fields
        reloaded = SwarmStore(tmp_path / "swarm_data").load_state()
        assert reloaded is not None
        assert reloaded.members["alice"].tier == "fast"
        assert reloaded.members["alice"].model == "google/gemini-2.5-flash"
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_swarm_add_tier_fallback_uses_caller_model_and_clears_tier(tmp_path):
    cb = FakeCallbacks(router_config=_router_config(enabled=False))
    session = _make_session(tmp_path, cb)
    try:
        tool = _swarm_tool(session)
        res = await tool.execute(
            "c1",
            {"action": "add", "name": "bob", "brief": "look up", "tier": "fast"},
            None,
            lambda *a: None,
        )
        assert not res.is_error, res.content[0].text
        payload = json.loads(res.content[0].text)
        member = payload["added"][0]
        assert member["model"] == "openai/gpt-5"
        assert member["tier"] == ""
        assert member["route_fallback"] == "fast:router_disabled"
        payload_note = payload["note"]
        assert "unavailable" in payload_note and "openai/gpt-5" in payload_note
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_swarm_worker_helper_fallback_uses_worker_model_not_coordinator(tmp_path):
    cb = FakeCallbacks(router_config=_router_config(enabled=False))
    session = _make_session(tmp_path, cb)
    try:
        await session.add_members(
            "coordinator", name="alice", brief="lead", model="anthropic/claude-sonnet-4-5"
        )
        # Worker alice spawns a helper with a tier; router disabled → falls back
        # to alice's model, not the coordinator's.
        rec = await session.add_members("alice", name="helper", brief="sub", tier="fast")
        assert len(rec) == 1
        assert rec[0].model == "anthropic/claude-sonnet-4-5"
        assert rec[0].tier == ""
        assert rec[0].route_fallback == "fast:router_disabled"
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_swarm_model_switch_with_tier_strict_errors_without_restarting(tmp_path):
    cb = FakeCallbacks(router_config=_router_config(enabled=True, strong=""))
    session = _make_session(tmp_path, cb)
    try:
        await session.add_members(
            "coordinator", name="alice", brief="work", model="zai/glm-5.3"
        )
        # Wait for alice's worker to settle to waiting
        import asyncio as _asyncio

        for _ in range(200):
            if session.state.members["alice"].state != "working":
                break
            await _asyncio.sleep(0.01)
        before = session.state.members["alice"]
        model_before = before.model
        workers_before = len(cb.created.get("alice", []))

        tool = _swarm_tool(session)
        res = await tool.execute(
            "c1",
            {"action": "model", "name": "alice", "tier": "strong"},
            None,
            lambda *a: None,
        )
        assert res.is_error is True
        assert "strong" in res.content[0].text
        rec = session.state.members["alice"]
        assert rec.model == model_before
        assert rec.tier == ""
        assert len(cb.created.get("alice", [])) == workers_before
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_swarm_model_switch_with_tier_updates_member_tier_and_clears_fallback(
    tmp_path,
):
    cb = FakeCallbacks()
    session = _make_session(tmp_path, cb)
    try:
        await session.add_members(
            "coordinator", name="alice", brief="work", model="zai/glm-5.3"
        )
        import asyncio as _asyncio

        for _ in range(200):
            if session.state.members["alice"].state != "working":
                break
            await _asyncio.sleep(0.01)

        tool = _swarm_tool(session)
        res = await tool.execute(
            "c1",
            {"action": "model", "name": "alice", "tier": "strong"},
            None,
            lambda *a: None,
        )
        assert not res.is_error, res.content[0].text
        payload = json.loads(res.content[0].text)
        assert payload["model"] == "anthropic/claude-sonnet-4-5"
        assert payload["tier"] == "strong"
        rec = session.state.members["alice"]
        assert rec.model == "anthropic/claude-sonnet-4-5"
        assert rec.tier == "strong"
        assert rec.route_fallback == ""
        # schema advertises tier on the tool
        assert tool.parameters["properties"]["tier"]["enum"] == [
            "fast",
            "balanced",
            "strong",
        ]
    finally:
        await session.shutdown()


def test_member_record_backward_compat_deserialization():
    legacy = {
        "name": "alice",
        "owner": "coordinator",
        "model": "openai/gpt-5",
        "workspace": "inherit",
        "state": "waiting",
    }
    rec = MemberRecord.from_json(legacy)
    assert rec.tier == ""
    assert rec.route_fallback == ""
    # round-trip keeps the new fields
    rec2 = MemberRecord.from_json({**legacy, "tier": "fast", "route_fallback": "x"})
    assert rec2.tier == "fast"
    assert rec2.route_fallback == "x"
    assert rec2.to_json()["tier"] == "fast"
    assert rec2.to_json()["route_fallback"] == "x"


@pytest.mark.asyncio
async def test_swarm_model_action_treats_tier_name_in_model_as_strict(tmp_path):
    """model="strong" on action='model' is a tier alias and must be strict."""
    cb = FakeCallbacks(router_config=_router_config(enabled=True, strong=""))
    session = _make_session(tmp_path, cb)
    try:
        await session.add_members(
            "coordinator", name="alice", brief="work", model="zai/glm-5.3"
        )
        import asyncio as _asyncio

        for _ in range(200):
            if session.state.members["alice"].state != "working":
                break
            await _asyncio.sleep(0.01)
        model_before = session.state.members["alice"].model
        workers_before = len(cb.created.get("alice", []))

        tool = _swarm_tool(session)
        res = await tool.execute(
            "c1",
            {"action": "model", "name": "alice", "model": "strong"},
            None,
            lambda *a: None,
        )
        assert res.is_error is True
        assert "strong" in res.content[0].text
        assert session.state.members["alice"].model == model_before
        assert session.state.members["alice"].tier == ""
        assert len(cb.created.get("alice", [])) == workers_before
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_swarm_model_action_returns_resolved_model_for_group_and_self(tmp_path):
    cb = FakeCallbacks()
    session = _make_session(tmp_path, cb)
    try:
        await session.add_members(
            "coordinator", name="worker", brief="w", n=2, model="zai/glm-5.3"
        )
        import asyncio as _asyncio

        for _ in range(200):
            if all(
                m.state != "working" for m in session.state.members.values()
            ):
                break
            await _asyncio.sleep(0.01)

        tool = _swarm_tool(session)
        res = await tool.execute(
            "c1",
            {"action": "model", "name": "all", "tier": "strong"},
            None,
            lambda *a: None,
        )
        assert not res.is_error, res.content[0].text
        payload = json.loads(res.content[0].text)
        assert payload["model"] == "anthropic/claude-sonnet-4-5"
        assert sorted(payload["switched"]) == ["worker-1", "worker-2"]
        assert payload["tier"] == "strong"

        # self switch without name resolves to the caller's member record
        res_self = await tool.execute(
            "c2",
            {"action": "model", "tier": "fast"},
            None,
            lambda *a: None,
        )
        assert not res_self.is_error, res_self.content[0].text
        payload_self = json.loads(res_self.content[0].text)
        assert payload_self["model"] == "google/gemini-2.5-flash"
        assert payload_self["switched"] == ["coordinator"]
    finally:
        await session.shutdown()
