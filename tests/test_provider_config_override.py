from pathlib import Path

from zenagent.config import apply_user_config, load_user_config
from zenagent.providers.catalog import load_catalog, model_from_mapping


def test_model_from_mapping_fills_defaults_for_id_only():
    model = model_from_mapping(
        "custom", "https://example.com/v1", "openai-completions", {"id": "gpt-4.1"}
    )
    assert model.id == "gpt-4.1"
    assert model.context_window == 128000
    assert model.max_tokens == 16384
    assert model.reasoning is False
    assert model.supports_vision is False


def test_builtin_override_replaces_models_and_preserves_packaged_compat(tmp_path: Path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[providers.deepseek]\n'
        'base_url = "https://proxy.example.com"\n'
        '[[providers.deepseek.models]]\n'
        'id = "deepseek-v4-pro"\n'
        '[[providers.deepseek.models]]\n'
        'id = "deepseek-custom"\n',
        encoding="utf-8",
    )
    cfg = load_user_config(path=cfg_file)
    catalog = apply_user_config(load_catalog(), cfg)
    ds = catalog["deepseek"]
    assert ds.base_url == "https://proxy.example.com"
    assert [m.id for m in ds.models] == ["deepseek-v4-pro", "deepseek-custom"]
    v4 = ds.models[0]
    assert v4.base_url == "https://proxy.example.com"
    assert v4.compat.thinking_format == "deepseek"
    assert v4.compat.requires_reasoning_content_on_assistant is True
    assert ds.models[1].context_window == 128000


def test_project_layer_merges_provider_overrides_per_field(tmp_path: Path, monkeypatch):
    global_cfg = tmp_path / "global.toml"
    global_cfg.write_text(
        '[providers.deepseek]\n'
        '[[providers.deepseek.models]]\n'
        'id = "my-ds"\n',
        encoding="utf-8",
    )
    proj_dir = tmp_path / "repo" / ".zenagent"
    proj_dir.mkdir(parents=True)
    (proj_dir / "config.toml").write_text(
        '[providers.deepseek]\nbase_url = "https://proj.example.com"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr("zenagent.config.config_path", lambda: global_cfg)
    cfg = load_user_config(cwd=tmp_path / "repo")
    assert cfg.provider_overrides["deepseek"]["base_url"] == "https://proj.example.com"
    assert cfg.provider_overrides["deepseek"]["models"] == [{"id": "my-ds"}]


def test_builtin_override_preserves_per_model_base_url(tmp_path: Path):
    base_catalog = load_catalog()
    opencode = base_catalog.get("opencode-go")
    assert opencode is not None
    # Find a model in opencode-go whose base_url differs from provider.base_url (if any),
    # or simulate by mutating one packaged model's base_url before apply_user_config.
    opencode.models[0].base_url = "https://special-endpoint.example.com/v1"
    target_id = opencode.models[0].id

    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        "[providers.opencode-go]\n"
        "[[providers.opencode-go.models]]\n"
        f'id = "{target_id}"\n',
        encoding="utf-8",
    )
    cfg = load_user_config(path=cfg_file)
    updated = apply_user_config(base_catalog, cfg)
    assert updated["opencode-go"].models[0].base_url == "https://special-endpoint.example.com/v1"
