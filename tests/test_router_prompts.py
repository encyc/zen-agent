"""Task-5: dynamic router prompts and idle-safe system prompt recompose."""

from __future__ import annotations

from pathlib import Path

import pytest

from zenagent.prompts import PromptContext, compose_system
from zenagent.prompts.spec import BLOCKS, SYSTEM_BLOCK_ORDER
from zenagent.providers.router import RouterConfig
from zenagent.swarm.prompts import build_coordinator_prompt, build_worker_prompt
from zenagent.swarm.types import MemberRecord, SwarmSnapshot


def _snapshot() -> SwarmSnapshot:
    return SwarmSnapshot(
        swarm_id="s1",
        title="T",
        status="active",
        created_at=0.0,
        updated_at=0.0,
        coordinator_model="openai/gpt-5",
        members=[
            MemberRecord(
                name="alice", owner="coordinator", model="openai/gpt-5", state="waiting"
            )
        ],
    )


def test_coordinator_prompt_disabled_preserves_legacy_model_choice_rule():
    text = build_coordinator_prompt(_snapshot())
    assert "Always omit `model` on `add`" in text
    assert "Never pick a different model on your own initiative" in text
    assert "tier=" not in text


def test_coordinator_prompt_enabled_injects_tier_guidance_and_removes_prohibition():
    cfg = RouterConfig(
        enabled=True,
        fast="google/gemini-2.5-flash",
        balanced="zai/glm-5.3",
        strong="anthropic/claude-sonnet-4-5",
    )
    text = build_coordinator_prompt(_snapshot(), router_config=cfg)
    assert "Never pick a different model on your own initiative" not in text
    assert "Always omit `model` on `add`" not in text
    assert "tier" in text
    assert "`fast`" in text and "`balanced`" in text
    assert "swarm(action='model'" in text or 'swarm(action="model"' in text
    # unconfigured tiers are not advertised
    cfg2 = RouterConfig(enabled=True, fast="google/gemini-2.5-flash")
    text2 = build_coordinator_prompt(_snapshot(), router_config=cfg2)
    assert "`fast`" in text2
    assert "`balanced`" not in text2


def test_worker_prompt_enabled_mentions_tier_for_helpers():
    member = MemberRecord(name="alice", owner="coordinator", model="openai/gpt-5")
    legacy = build_worker_prompt(member, "brief")
    assert "tier" not in legacy
    enabled = build_worker_prompt(
        member, "brief", router_config=RouterConfig(enabled=True, fast="google/gemini-2.5-flash")
    )
    assert "tier" in enabled
    assert "swarm(action='add'" in enabled or 'swarm(action="add"' in enabled


def test_system_prompt_includes_subagent_router_block_only_when_enabled():
    ctx = PromptContext(cwd=Path("/repo"), tool_names=("subagent", "subagent_control"))
    off = compose_system(ctx)
    assert all(b.id != "system.subagent_router" for b in off.blocks)
    assert "tier" not in off.text
    on = compose_system(
        PromptContext(
            cwd=Path("/repo"),
            tool_names=("subagent", "subagent_control"),
            router_enabled=True,
        )
    )
    assert any(b.id == "system.subagent_router" for b in on.blocks)
    assert "tier" in on.text
    assert "`fast`" in on.text and "`balanced`" in on.text and "`strong`" in on.text
    # Only when a spawn tool exists
    no_tools = compose_system(
        PromptContext(cwd=Path("/repo"), tool_names=("read_file",), router_enabled=True)
    )
    assert all(b.id != "system.subagent_router" for b in no_tools.blocks)


def test_prompt_registry_budgets_and_specs_valid():
    spec = BLOCKS["system.subagent_router"]
    assert spec.optional is True
    assert spec.cache_class == "session"
    assert all(b in SYSTEM_BLOCK_ORDER for b in ("system.subagent_router",))
    from zenagent.prompts.registry import read_block

    assert len(read_block("system.subagent_router")) <= spec.budget_chars
    for bid in ("swarm_coordinator", "swarm_worker"):
        assert BLOCKS[bid].version == BLOCKS["system.subagent_router"].version


@pytest.mark.asyncio
async def test_reload_providers_defers_prompt_recompose_while_streaming(
    tmp_path: Path, monkeypatch
):
    from zenagent.app.runtime.core import Runtime
    from zenagent.app.runtime.provider_reload import (
        is_pending_provider_rebind,
        reload_providers,
    )
    from zenagent.app.runtime.types import RuntimeOptions

    cfg = tmp_path / "config.toml"
    cfg.write_text("", encoding="utf-8")
    monkeypatch.setattr("zenagent.config.config_path", lambda: cfg)
    monkeypatch.setattr(
        "zenagent.app.runtime.provider_reload.load_user_config",
        lambda cwd=None: __import__("zenagent.config", fromlist=["load_user_config"]).load_user_config(cfg),
    )
    rt = await Runtime.bootstrap(
        RuntimeOptions(root=tmp_path), allow_missing_key=True
    )
    try:
        assert rt.agent is not None
        before = rt.agent.system_prompt
        assert "tier=" not in before
        cfg.write_text(
            '[router]\nenabled = true\nfast = "deepseek/deepseek-flash"\n',
            encoding="utf-8",
        )
        # streaming → deferred, prompt untouched
        monkeypatch.setattr(type(rt.agent), "is_streaming", property(lambda self: True))
        reload_providers(rt)
        assert is_pending_provider_rebind(rt) is True
        assert "tier=" not in rt.agent.system_prompt
        # back to idle → applied
        monkeypatch.setattr(type(rt.agent), "is_streaming", property(lambda self: False))
        reload_providers(rt)
        assert is_pending_provider_rebind(rt) is False
        assert "tier=" in rt.agent.system_prompt
        # toggling back off removes the guidance
        cfg.write_text("[router]\nenabled = false\n", encoding="utf-8")
        reload_providers(rt)
        assert "tier=" not in rt.agent.system_prompt
    finally:
        await rt.close()
