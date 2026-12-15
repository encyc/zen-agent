from pathlib import Path
from unittest.mock import patch

import pytest

from zenagent.app.runtime.core import Runtime
from zenagent.app.runtime.types import RuntimeOptions
from zenagent.cli.rpc.ops_providers import validate_models_input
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
        await server._providers({"type": "providers", "op": "list"}, "req-1")
        res = frames.pop()
        assert res["ok"] is True
        configured_ids = {p["id"] for p in res["configured"]}
        builtin_ids = {p["id"] for p in res["available_builtins"]}
        assert "deepseek" in (configured_ids | builtin_ids)

        # 2. save custom provider
        await server._providers(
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
        await server._providers(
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
        await server._providers(
            {"type": "providers", "op": "reset", "provider_id": "deepseek", "clear_key": True},
            "req-4",
        )
        res = frames.pop()
        assert res["ok"] is True
        assert "deepseek" not in cfg.read_text(encoding="utf-8")

        # 5. delete custom
        await server._providers(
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
            await server._providers(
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
    finally:
        await rt.close()
