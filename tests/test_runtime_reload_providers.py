from pathlib import Path

import pytest

from zenagent.app.runtime.core import Runtime
from zenagent.app.runtime.types import RuntimeOptions
from zenagent.providers.config_store import delete_custom_provider, upsert_custom_provider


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
        rt.reload_providers()
        assert "my-llm" in rt.catalog
        assert rt.catalog["my-llm"].models[0].id == "llama3"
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
        rt.reload_providers()
        assert rt.agent.model is before_model
        assert rt._pending_provider_rebind is True
    finally:
        await rt.close()


@pytest.mark.asyncio
async def test_reload_providers_falls_back_when_active_model_deleted(tmp_path: Path, monkeypatch):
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
        models=[{"id": "temp-1"}],
    )
    rt = await Runtime.bootstrap(
        RuntimeOptions(root=tmp_path, model_id="temp-llm/temp-1"), allow_missing_key=True
    )
    try:
        assert rt.model is not None and rt.model.provider == "temp-llm"
        delete_custom_provider(cfg, "temp-llm")
        rt.reload_providers()
        assert "temp-llm" not in rt.catalog
        assert rt.model is None or rt.model.provider != "temp-llm"
    finally:
        await rt.close()
