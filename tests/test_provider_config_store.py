import tomllib
from pathlib import Path

from zenagent.providers.config_store import (
    custom_key_env_for,
    delete_builtin_override,
    delete_custom_provider,
    is_managed_custom_key_env,
    slugify_provider_id,
    upsert_builtin_override,
    upsert_custom_provider,
)


def test_slugify_handles_unicode_and_collisions():
    assert slugify_provider_id("My Proxy!", {"openai"}) == "my-proxy"
    assert slugify_provider_id("OpenAI", {"openai"}) == "openai-2"
    slug = slugify_provider_id("我的中转", set())
    assert slug.startswith("custom-") and slug.isascii()


def test_custom_key_env_helpers():
    env = custom_key_env_for("local-ollama")
    assert env == "ZEN_CUSTOM_LOCAL_OLLAMA_API_KEY"
    assert is_managed_custom_key_env(env) is True
    assert is_managed_custom_key_env("OPENAI_API_KEY") is False


def test_upsert_and_delete_preserve_comments_and_other_tables(tmp_path: Path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '# user header comment\ndefault_model = "deepseek/deepseek-v4-pro"\n\n'
        '[limits]\nmax_turns = 50\n',
        encoding="utf-8",
    )
    upsert_custom_provider(
        cfg,
        provider_id="local-ollama",
        name="Ollama",
        base_url="http://localhost:11434/v1",
        adapter="openai-completions",
        api_key_env="",
        models=[{"id": "qwen3:32b", "context_window": 32768}],
    )
    text = cfg.read_text(encoding="utf-8")
    assert "# user header comment" in text
    parsed = tomllib.loads(text)
    assert parsed["limits"]["max_turns"] == 50
    assert parsed["providers"]["custom"]["local-ollama"]["models"][0]["id"] == "qwen3:32b"

    delete_custom_provider(cfg, "local-ollama")
    parsed_after = tomllib.loads(cfg.read_text(encoding="utf-8"))
    assert "custom" not in parsed_after.get("providers", {})
    assert parsed_after["limits"]["max_turns"] == 50


def test_upsert_builtin_preserves_hand_edited_api_key_env(tmp_path: Path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[providers.deepseek]\napi_key_env = "MY_DS_KEY"\n', encoding="utf-8")
    upsert_builtin_override(cfg, "deepseek", base_url="https://ds.proxy.com")
    parsed = tomllib.loads(cfg.read_text(encoding="utf-8"))
    assert parsed["providers"]["deepseek"]["api_key_env"] == "MY_DS_KEY"
    assert parsed["providers"]["deepseek"]["base_url"] == "https://ds.proxy.com"

    delete_builtin_override(cfg, "deepseek")
    assert "deepseek" not in tomllib.loads(cfg.read_text(encoding="utf-8")).get("providers", {})


def test_strip_removes_nested_subtables_and_keeps_next_section_comments(tmp_path: Path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[providers.deepseek]\n'
        'base_url = "https://ds.proxy.com"\n'
        '[[providers.deepseek.models]]\n'
        'id = "deepseek-v4-pro"\n'
        '[providers.deepseek.models.compat]\n'
        'thinking_format = "deepseek"\n'
        '\n'
        '# comment belonging to limits\n'
        '[limits]\n'
        'max_turns = 20\n',
        encoding="utf-8",
    )
    delete_builtin_override(cfg, "deepseek")
    text = cfg.read_text(encoding="utf-8")
    assert "# comment belonging to limits" in text
    parsed = tomllib.loads(text)
    assert "providers" not in parsed
    assert parsed["limits"]["max_turns"] == 20
