import asyncio
from pathlib import Path

import pytest

from zenagent.app.runtime.core import Runtime
from zenagent.app.runtime.provider_reload import (
    apply_pending_provider_rebind,
    is_pending_provider_rebind,
    reload_providers,
)
from zenagent.app.runtime.types import RuntimeOptions
from zenagent.providers.config_store import (
    delete_custom_provider,
    upsert_custom_provider,
)


@pytest.mark.asyncio
async def test_reload_providers_updates_catalog_and_active_model(tmp_path: Path, monkeypatch):
    cfg = tmp_path / "config.toml"
    monkeypatch.setattr("zenagent.config.config_path", lambda: cfg)
    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    rt = await Runtime.bootstrap(RuntimeOptions(root=tmp_path), allow_missing_key=True)
    try:
        upsert_custom_provider(
            cfg,
            provider_id="my-llm",
            name="My LLM",
            base_url="http://localhost:11434/v1",
            adapter="openai-completions",
            api_key_env="",
            models=[{"id": "llama3"}],
        )
        reload_providers(rt)
        assert "my-llm" in rt.catalog
        assert rt.catalog["my-llm"].models[0].id == "llama3"
        assert rt.guard.api == (rt.model.api if rt.model is not None else "")
    finally:
        await rt.close()


@pytest.mark.asyncio
async def test_reload_providers_defers_model_rebind_while_streaming(tmp_path: Path, monkeypatch):
    cfg = tmp_path / "config.toml"
    monkeypatch.setattr("zenagent.config.config_path", lambda: cfg)
    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    rt = await Runtime.bootstrap(RuntimeOptions(root=tmp_path), allow_missing_key=True)
    try:
        before_model = rt.agent.model
        monkeypatch.setattr(type(rt.agent), "is_streaming", property(lambda self: True))
        reload_providers(rt)
        assert rt.agent.model is before_model
        assert is_pending_provider_rebind(rt) is True
        apply_pending_provider_rebind(rt)
        assert is_pending_provider_rebind(rt) is False
    finally:
        await rt.close()


@pytest.mark.asyncio
async def test_reload_providers_prefers_same_provider_and_syncs_thinking(
    tmp_path: Path, monkeypatch
):
    cfg = tmp_path / "config.toml"
    monkeypatch.setattr("zenagent.config.config_path", lambda: cfg)
    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    upsert_custom_provider(
        cfg,
        provider_id="temp-llm",
        name="Temp",
        base_url="http://localhost:11434/v1",
        adapter="openai-completions",
        api_key_env="",
        models=[
            {"id": "reason-1", "reasoning": True},
            {"id": "plain-2", "reasoning": False},
        ],
    )
    rt = await Runtime.bootstrap(
        RuntimeOptions(root=tmp_path, model_id="temp-llm/reason-1"), allow_missing_key=True
    )
    try:
        rt.agent.thinking = "high"
        # Remove reason-1 but keep plain-2 on the same provider
        upsert_custom_provider(
            cfg,
            provider_id="temp-llm",
            name="Temp",
            base_url="http://localhost:11434/v1",
            adapter="openai-completions",
            api_key_env="",
            models=[{"id": "plain-2", "reasoning": False}],
        )
        reload_providers(rt)
        assert rt.model is not None
        assert rt.model.provider == "temp-llm"
        assert rt.model.id == "plain-2"
        assert rt.agent.thinking == "off"

        # Now delete the entire custom provider
        delete_custom_provider(cfg, "temp-llm")
        reload_providers(rt)
        await asyncio.sleep(0)
        assert "temp-llm" not in rt.catalog
        assert rt.model is None or rt.model.provider != "temp-llm"
    finally:
        await rt.close()
