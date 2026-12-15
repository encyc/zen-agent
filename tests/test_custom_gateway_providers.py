import pytest

from zenagent.app.models import ModelManager
from zenagent.app.runtime.app_spec import ZenAppSpec
from zenagent.app.runtime.core import Runtime, RuntimeOptions
from zenagent.app.support import api_key_for, resolve_task_model
from zenagent.config import load_user_config
from zenagent.providers.catalog import Model, ProviderConfig
from zenagent.providers.compat import CompatFlags
from zenagent.types import Cost


def test_custom_provider_allows_per_model_adapter_and_empty_api_key_env(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        """
[providers.custom.gateway]
name = "Multi Gateway"
base_url = "https://gw.example/v1"
api_key_env = ""

[[providers.custom.gateway.models]]
id = "claude-sonnet"
adapter = "anthropic-messages"
context_window = 200000
max_tokens = 8192
reasoning = true

[[providers.custom.gateway.models]]
id = "deepseek-chat"
adapter = "openai-completions"
context_window = 128000
max_tokens = 8192
reasoning = false
""",
        encoding="utf-8",
    )
    cfg = load_user_config(cfg_file)
    gw = cfg.custom_providers["gateway"]
    assert gw.adapter == ""
    assert gw.api_key_env == ""
    assert [m.api for m in gw.models] == ["anthropic-messages", "openai-completions"]


def test_custom_provider_missing_both_top_and_model_adapter_fails(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        """
[providers.custom.badgw]
base_url = "https://gw.example/v1"
[[providers.custom.badgw.models]]
id = "m1"
context_window = 8192
max_tokens = 2048
reasoning = false
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="adapter"):
        load_user_config(cfg_file)


async def test_app_providers_and_empty_key_env_allow_boot_switch_and_task_resolve(
    tmp_path,
):
    model = Model(
        id="lingqi-pro",
        provider="lingqi",
        api="openai-completions",
        base_url="https://api.lingqi.invalid/v1",
        context_window=128000,
        max_tokens=4096,
        reasoning=False,
        cost=Cost(),
        compat=CompatFlags(),
    )
    provider = ProviderConfig(
        id="lingqi",
        name="Lingqi Cloud",
        base_url=model.base_url,
        api_key_env="",
        adapter="",
        models=[model],
    )
    spec = ZenAppSpec(id="lingqi", name="Lingqi", providers=(provider,))
    rt = await Runtime.bootstrap(
        RuntimeOptions(root=tmp_path, app=spec, model_id="lingqi/lingqi-pro"),
        stream_fn=lambda *a, **kw: None,
        allow_missing_key=False,
    )
    try:
        assert api_key_for(rt.catalog, model) == ""
        assert rt.missing_api_key is None
        mm = ModelManager(rt)
        lingqi_entry = next(e for e in mm.entries() if e.provider == "lingqi")
        assert lingqi_entry.available is True
        assert mm.switch("lingqi/lingqi-pro").ok is True
        resolved_model, resolved_key = resolve_task_model(
            rt.catalog, "lingqi/lingqi-pro"
        )
        assert resolved_model.id == "lingqi-pro" and resolved_key == ""
    finally:
        await rt.close()
