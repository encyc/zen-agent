from pathlib import Path
from unittest.mock import patch

import pytest

from zenagent.app.runtime.core import Runtime
from zenagent.app.runtime.types import RuntimeOptions
from zenagent.cli.rpc.ops_providers import (
    dispatch_providers_op,
    validate_models_input,
)
from zenagent.cli.rpc.protocol import validate_registry
from zenagent.cli.rpc.server import RpcServer
from zenagent.providers.discover import FetchModelsResult


def test_validate_models_rejects_empty_and_duplicates():
    with pytest.raises(ValueError, match="at least one"):
        validate_models_input([])
    with pytest.raises(ValueError, match="duplicate"):
        validate_models_input([{"id": "m1"}, {"id": "m1"}])
    with pytest.raises(ValueError, match="non-empty"):
        validate_models_input([{"id": "   "}])


def test_rpc_registry_has_no_structural_errors():
    assert validate_registry() == []


@pytest.mark.asyncio
async def test_providers_rpc_lifecycle(tmp_path: Path, monkeypatch):
    cfg = tmp_path / "config.toml"
    monkeypatch.setattr("zenagent.config.config_path", lambda: cfg)
    monkeypatch.setattr("zenagent.cli.rpc.ops_providers.global_config_path", lambda: cfg)
    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))

    rt = await Runtime.bootstrap(RuntimeOptions(root=tmp_path), allow_missing_key=True)
    frames: list[dict] = []

    async def _noop_read():
        return None

    server = RpcServer(
        rt.agent,
        read_line=_noop_read,
        write_line=lambda line: None,
        runtime=rt,
    )
    server._send = frames.append  # type: ignore[method-assign]

    try:
        # 1. list initially has 0 configured (unless env has keys; clear env vars? check)
        await dispatch_providers_op(server,{"type": "providers", "op": "list"}, "req-1")
        res = frames.pop()
        assert res["ok"] is True
        configured_ids = {p["id"] for p in res["configured"]}
        builtin_ids = {p["id"] for p in res["available_builtins"]}
        assert "deepseek" in (configured_ids | builtin_ids)

        # 2. save custom provider
        await dispatch_providers_op(server,
            {
                "type": "providers",
                "op": "save",
                "kind": "custom",
                "name": "My Proxy",
                "base_url": "https://proxy.example.com/v1",
                "adapter": "openai-completions",
                "api_key": "sk-secret-123",
                "models": [{"id": "gpt-4.1"}, {"id": "o3-mini"}],
            },
            "req-2",
        )
        res = frames.pop()
        assert res["ok"] is True
        assert "sk-secret-123" not in cfg.read_text(encoding="utf-8")
        custom = next(p for p in res["configured"] if p["id"] == "my-proxy")
        assert custom["kind"] == "custom"
        assert custom["configured"] is True
        assert [m["id"] for m in custom["models"]] == ["gpt-4.1", "o3-mini"]

        # 3. save built-in override
        await dispatch_providers_op(server,
            {
                "type": "providers",
                "op": "save",
                "kind": "builtin",
                "provider_id": "deepseek",
                "base_url": "https://ds.example.com",
                "api_key": "sk-ds",
                "models": [{"id": "deepseek-v4-pro"}, {"id": "deepseek-new"}],
            },
            "req-3",
        )
        res = frames.pop()
        assert res["ok"] is True
        ds = next(p for p in res["configured"] if p["id"] == "deepseek")
        assert ds["customized"] is True
        assert [m["id"] for m in ds["models"]] == ["deepseek-v4-pro", "deepseek-new"]

        # 4. reset built-in
        await dispatch_providers_op(server,
            {"type": "providers", "op": "reset", "provider_id": "deepseek", "clear_key": True},
            "req-4",
        )
        res = frames.pop()
        assert res["ok"] is True
        assert "deepseek" not in cfg.read_text(encoding="utf-8")

        # 5. delete custom
        await dispatch_providers_op(server,
            {"type": "providers", "op": "delete", "provider_id": "my-proxy"},
            "req-5",
        )
        res = frames.pop()
        assert res["ok"] is True
        assert all(p["id"] != "my-proxy" for p in res["configured"])

        # 6. fetch_models
        with patch(
            "zenagent.cli.rpc.ops_providers.fetch_provider_models",
            return_value=FetchModelsResult(supported=True, models=["m-a", "m-b"]),
        ):
            await dispatch_providers_op(server,
                {
                    "type": "providers",
                    "op": "fetch_models",
                    "base_url": "https://proxy.example.com/v1",
                    "adapter": "openai-completions",
                },
                "req-6",
            )
            res = frames.pop()
            assert res["ok"] is True
            assert res["supported"] is True
            assert res["models"] == ["m-a", "m-b"]

        # 7. multi-protocol built-in (opencode-go) rejects model missing adapter without writing config.toml
        before_cfg = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
        await dispatch_providers_op(server,
            {
                "type": "providers",
                "op": "save",
                "kind": "builtin",
                "provider_id": "opencode-go",
                "base_url": "https://opencode.ai/inference/go/v1",
                "models": [{"id": "new-model"}],
            },
            "req-7",
        )
        res = frames.pop()
        assert res["type"] == "error"
        assert (cfg.read_text(encoding="utf-8") if cfg.exists() else "") == before_cfg

        # 8. duplicate/blank model IDs and invalid provider_id rejected
        await dispatch_providers_op(server,
            {
                "type": "providers",
                "op": "save",
                "kind": "custom",
                "name": "Bad",
                "base_url": "https://bad.example.com/v1",
                "adapter": "openai-completions",
                "models": [{"id": "m1"}, {"id": "m1"}],
            },
            "req-8",
        )
        assert frames.pop()["type"] == "error"
    finally:
        await rt.close()


@pytest.mark.asyncio
async def test_probe_keyless_custom_provider(tmp_path: Path, monkeypatch):
    from zenagent.app.probes import probe_model_provider
    from zenagent.events import AssistantEvent
    from zenagent.providers.catalog import Model, ProviderConfig
    from zenagent.providers.compat import CompatFlags
    from zenagent.types import AssistantMessage, Cost, Usage

    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    m = Model(
        id="llama3",
        provider="ollama",
        api="openai-completions",
        base_url="http://localhost:11434/v1",
        context_window=128000,
        max_tokens=16384,
        reasoning=False,
        cost=Cost(),
        compat=CompatFlags(),
    )
    cat = {
        "ollama": ProviderConfig(
            id="ollama",
            name="Ollama",
            base_url="http://localhost:11434/v1",
            api_key_env="",
            adapter="openai-completions",
            models=[m],
        )
    }

    async def fake_stream(model, messages, tools, options):
        yield AssistantEvent(
            type="done",
            reason="stop",
            partial=AssistantMessage(
                content=[],
                provider=model.provider,
                model=model.id,
                usage=Usage(),
                stop_reason="stop",
                timestamp=0,
            ),
        )

    res = await probe_model_provider(cat, "ollama", stream_fn=fake_stream)
    assert res.connected is True
