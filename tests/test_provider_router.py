"""ProviderRouter: tier resolution, explicit overrides, and graceful fallback."""

from __future__ import annotations

import logging
import tomllib
from collections.abc import Callable

import pytest

import zenagent.config as config_module
from zenagent.config import UserConfig, load_user_config
from zenagent.config_errors import UnknownConfigField
from zenagent.providers.catalog import Model, ProviderConfig
from zenagent.providers.compat import CompatFlags
from zenagent.providers.config_store import upsert_router_config
from zenagent.providers.router import (
    VALID_TIERS,
    ProviderRouter,
    RouteDecision,
    RouterConfig,
)
from zenagent.types import Cost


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


def _provider(
    provider_id: str, api_key_env: str, models: list[Model]
) -> ProviderConfig:
    return ProviderConfig(
        id=provider_id,
        name=provider_id.title(),
        base_url=f"https://{provider_id}.test/v1",
        api_key_env=api_key_env,
        adapter="openai-completions",
        models=models,
    )


@pytest.fixture
def catalog() -> dict[str, ProviderConfig]:
    return {
        "google": _provider(
            "google", "GOOGLE_API_KEY", [_model("google", "gemini-2.5-flash")]
        ),
        "deepseek": _provider(
            "deepseek", "DEEPSEEK_API_KEY", [_model("deepseek", "deepseek-flash")]
        ),
        "anthropic": _provider(
            "anthropic",
            "ANTHROPIC_API_KEY",
            [_model("anthropic", "claude-sonnet-4-5", reasoning=True)],
        ),
    }


def _key_resolver(
    keys: dict[str, str],
) -> Callable[[dict[str, ProviderConfig], Model], str | None]:
    def resolve(catalog: dict[str, ProviderConfig], model: Model) -> str | None:
        provider = catalog.get(model.provider)
        if provider is None:
            return None
        return keys.get(provider.api_key_env)

    return resolve


@pytest.fixture
def keys() -> Callable[[dict[str, ProviderConfig], Model], str | None]:
    return _key_resolver(
        {
            "GOOGLE_API_KEY": "google-key",
            "DEEPSEEK_API_KEY": "deepseek-key",
            "ANTHROPIC_API_KEY": "anthropic-key",
        }
    )


@pytest.fixture
def fallback_model(catalog: dict[str, ProviderConfig]) -> Model:
    return catalog["deepseek"].models[0]


def _enabled_config(
    *,
    fast: str = "google/gemini-2.5-flash",
    balanced: str = "deepseek/deepseek-flash",
    strong: str = "anthropic/claude-sonnet-4-5",
) -> RouterConfig:
    return RouterConfig(enabled=True, fast=fast, balanced=balanced, strong=strong)


def test_explicit_model_beats_tier(
    catalog: dict[str, ProviderConfig],
    keys: Callable[[dict[str, ProviderConfig], Model], str | None],
    fallback_model: Model,
) -> None:
    decision = ProviderRouter.resolve(
        catalog=catalog,
        config=_enabled_config(),
        fallback_model=fallback_model,
        fallback_api_key="fallback-key",
        explicit_model="anthropic/claude-sonnet-4-5",
        tier="fast",
        resolve_key=keys,
    )

    assert isinstance(decision, RouteDecision)
    assert decision.model == catalog["anthropic"].models[0]
    assert decision.api_key == "anthropic-key"
    assert decision.source == "explicit"
    assert decision.requested_tier is None
    assert decision.fallback_reason is None


def test_tier_resolves_configured_model_when_enabled(
    catalog: dict[str, ProviderConfig],
    keys: Callable[[dict[str, ProviderConfig], Model], str | None],
    fallback_model: Model,
) -> None:
    config = _enabled_config()
    cases = {
        "fast": ("google", "gemini-2.5-flash", "google-key"),
        "balanced": ("deepseek", "deepseek-flash", "deepseek-key"),
        "strong": ("anthropic", "claude-sonnet-4-5", "anthropic-key"),
    }
    for tier, (provider, model_id, api_key) in cases.items():
        decision = ProviderRouter.resolve(
            catalog=catalog,
            config=config,
            fallback_model=fallback_model,
            fallback_api_key="fallback-key",
            tier=tier,
            resolve_key=keys,
        )
        assert decision.source == "tier"
        assert decision.requested_tier == tier
        assert decision.fallback_reason is None
        assert decision.model.provider == provider
        assert decision.model.id == model_id
        assert decision.api_key == api_key


def test_tier_in_model_arg_normalizes_to_tier(
    catalog: dict[str, ProviderConfig],
    keys: Callable[[dict[str, ProviderConfig], Model], str | None],
    fallback_model: Model,
) -> None:
    decision = ProviderRouter.resolve(
        catalog=catalog,
        config=_enabled_config(),
        fallback_model=fallback_model,
        fallback_api_key="fallback-key",
        explicit_model=" Strong ",
        resolve_key=keys,
    )
    assert decision.source == "tier"
    assert decision.requested_tier == "strong"
    assert decision.model.id == "claude-sonnet-4-5"
    assert decision.api_key == "anthropic-key"

    # An explicit tier argument keeps `model` on the explicit path: a bare
    # word there is not a provider/model-id ref and fails fast.
    with pytest.raises(ValueError, match="provider/model-id"):
        ProviderRouter.resolve(
            catalog=catalog,
            config=_enabled_config(),
            fallback_model=fallback_model,
            fallback_api_key="fallback-key",
            explicit_model="fast",
            tier="strong",
            resolve_key=keys,
        )


def test_tier_falls_back_when_disabled_unconfigured_or_missing_key(
    catalog: dict[str, ProviderConfig],
    keys: Callable[[dict[str, ProviderConfig], Model], str | None],
    fallback_model: Model,
) -> None:
    def resolve(
        config: RouterConfig,
        *,
        tier: str = "fast",
        resolve_key: Callable[[dict[str, ProviderConfig], Model], str | None] = keys,
    ) -> RouteDecision:
        return ProviderRouter.resolve(
            catalog=catalog,
            config=config,
            fallback_model=fallback_model,
            fallback_api_key="fallback-key",
            tier=tier,
            resolve_key=resolve_key,
        )

    disabled = resolve(RouterConfig(enabled=False, fast="google/gemini-2.5-flash"))
    assert disabled.model == fallback_model
    assert disabled.api_key == "fallback-key"
    assert disabled.source == "fallback"
    assert disabled.requested_tier == "fast"
    assert disabled.fallback_reason == "router_disabled"

    unconfigured = resolve(RouterConfig(enabled=True, fast=""))
    assert unconfigured.model == fallback_model
    assert unconfigured.api_key == "fallback-key"
    assert unconfigured.source == "fallback"
    assert unconfigured.requested_tier == "fast"
    assert unconfigured.fallback_reason == "tier_fast_unconfigured"

    keyless = _key_resolver({"DEEPSEEK_API_KEY": "deepseek-key"})
    missing_key = resolve(_enabled_config(), resolve_key=keyless)
    assert missing_key.model == fallback_model
    assert missing_key.api_key == "fallback-key"
    assert missing_key.source == "fallback"
    assert missing_key.requested_tier == "fast"
    assert (
        missing_key.fallback_reason == "tier_fast_unavailable:google/gemini-2.5-flash"
    )

    removed_target = resolve(
        _enabled_config(fast="google/removed-model"), resolve_key=keys
    )
    assert removed_target.model == fallback_model
    assert removed_target.source == "fallback"
    assert removed_target.requested_tier == "fast"
    assert (
        removed_target.fallback_reason == "tier_fast_unavailable:google/removed-model"
    )


def test_strict_mode_raises_when_tier_unavailable(
    catalog: dict[str, ProviderConfig],
    keys: Callable[[dict[str, ProviderConfig], Model], str | None],
    fallback_model: Model,
) -> None:
    def resolve(
        config: RouterConfig,
        *,
        resolve_key: Callable[[dict[str, ProviderConfig], Model], str | None] = keys,
    ) -> RouteDecision:
        return ProviderRouter.resolve(
            catalog=catalog,
            config=config,
            fallback_model=fallback_model,
            fallback_api_key="fallback-key",
            tier="fast",
            strict=True,
            resolve_key=resolve_key,
        )

    with pytest.raises(ValueError, match="router_disabled"):
        resolve(RouterConfig(enabled=False, fast="google/gemini-2.5-flash"))

    with pytest.raises(ValueError, match="tier_fast_unconfigured"):
        resolve(RouterConfig(enabled=True, fast=""))

    keyless = _key_resolver({"DEEPSEEK_API_KEY": "deepseek-key"})
    with pytest.raises(
        ValueError, match="tier_fast_unavailable:google/gemini-2.5-flash"
    ):
        resolve(_enabled_config(), resolve_key=keyless)

    # An available tier still resolves under strict mode.
    ok = resolve(_enabled_config())
    assert ok.source == "tier"
    assert ok.requested_tier == "fast"
    assert ok.model.id == "gemini-2.5-flash"


def test_invalid_tier_raises_value_error(
    catalog: dict[str, ProviderConfig],
    keys: Callable[[dict[str, ProviderConfig], Model], str | None],
    fallback_model: Model,
) -> None:
    assert VALID_TIERS == ("fast", "balanced", "strong")

    for strict in (False, True):
        with pytest.raises(ValueError, match="invalid router tier"):
            ProviderRouter.resolve(
                catalog=catalog,
                config=_enabled_config(),
                fallback_model=fallback_model,
                fallback_api_key="fallback-key",
                tier="turbo",
                strict=strict,
                resolve_key=keys,
            )


def test_no_tier_and_no_explicit_inherits_fallback(
    catalog: dict[str, ProviderConfig],
    keys: Callable[[dict[str, ProviderConfig], Model], str | None],
    fallback_model: Model,
) -> None:
    for explicit_model in ("", "   "):
        decision = ProviderRouter.resolve(
            catalog=catalog,
            config=_enabled_config(),
            fallback_model=fallback_model,
            fallback_api_key="fallback-key",
            explicit_model=explicit_model,
            resolve_key=keys,
        )
        assert decision.model == fallback_model
        assert decision.api_key == "fallback-key"
        assert decision.source == "inherit"
        assert decision.requested_tier is None
        assert decision.fallback_reason is None


def test_router_config_target_for_and_configured_tiers() -> None:
    default = RouterConfig()
    assert default.enabled is False
    assert default.target_for("fast") == ""
    assert default.target_for("balanced") == ""
    assert default.target_for("strong") == ""
    assert default.configured_tiers() == {}

    partial = RouterConfig(
        enabled=True,
        fast="google/gemini-2.5-flash",
        strong="anthropic/claude-sonnet-4-5",
    )
    assert partial.target_for("fast") == "google/gemini-2.5-flash"
    assert partial.target_for("balanced") == ""
    assert partial.target_for("strong") == "anthropic/claude-sonnet-4-5"
    assert partial.configured_tiers() == {
        "fast": "google/gemini-2.5-flash",
        "strong": "anthropic/claude-sonnet-4-5",
    }
    assert list(partial.configured_tiers()) == ["fast", "strong"]


def test_default_resolve_key_uses_app_support_lazily(
    catalog: dict[str, ProviderConfig],
    fallback_model: Model,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "env-google-key")

    decision = ProviderRouter.resolve(
        catalog=catalog,
        config=_enabled_config(),
        fallback_model=fallback_model,
        fallback_api_key="fallback-key",
        tier="fast",
    )

    assert decision.source == "tier"
    assert decision.api_key == "env-google-key"


def test_explicit_model_failures_raise_value_error(
    catalog: dict[str, ProviderConfig],
    keys: Callable[[dict[str, ProviderConfig], Model], str | None],
    fallback_model: Model,
) -> None:
    with pytest.raises(ValueError, match="names no provider"):
        ProviderRouter.resolve(
            catalog=catalog,
            config=_enabled_config(),
            fallback_model=fallback_model,
            fallback_api_key="fallback-key",
            explicit_model="gemini-2.5-flash",
            resolve_key=keys,
        )

    with pytest.raises(ValueError, match="unknown provider 'nope'"):
        ProviderRouter.resolve(
            catalog=catalog,
            config=_enabled_config(),
            fallback_model=fallback_model,
            fallback_api_key="fallback-key",
            explicit_model="nope/model",
            resolve_key=keys,
        )

    keyless = _key_resolver({"DEEPSEEK_API_KEY": "deepseek-key"})
    with pytest.raises(ValueError, match="GOOGLE_API_KEY"):
        ProviderRouter.resolve(
            catalog=catalog,
            config=_enabled_config(),
            fallback_model=fallback_model,
            fallback_api_key="fallback-key",
            explicit_model="google/gemini-2.5-flash",
            resolve_key=keyless,
        )


# ---------------------------------------------------------------------------
# [router] config loading and surgical TOML persistence
# ---------------------------------------------------------------------------


def _write_router_config(tmp_path, text: str):
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_load_user_config_parses_router_section(tmp_path) -> None:
    path = _write_router_config(
        tmp_path,
        'default_model = "deepseek/deepseek-flash"\n\n'
        "[router]\n"
        "enabled = true\n"
        'fast = "google/gemini-2.5-flash"\n'
        'balanced = "anthropic/claude-sonnet-4-5"\n'
        'strong = "anthropic/claude-opus-4-6"\n',
    )
    config = load_user_config(path)
    assert config.router == RouterConfig(
        enabled=True,
        fast="google/gemini-2.5-flash",
        balanced="anthropic/claude-sonnet-4-5",
        strong="anthropic/claude-opus-4-6",
    )

    # A file without [router] (or a partial table) falls back to defaults.
    empty = load_user_config(_write_router_config(tmp_path, ""))
    assert empty.router == RouterConfig() == UserConfig().router
    partial = _write_router_config(tmp_path, "[router]\nfast = 'google/x'\n")
    assert load_user_config(partial).router == RouterConfig(fast="google/x")

    # Type errors are hard config errors, not silent coercion.
    for snippet, match in (
        ('[router]\nenabled = "yes"\n', "enabled"),
        ("[router]\nenabled = 1\n", "enabled"),
        ("[router]\nfast = 7\n", "fast"),
        ("[router]\nbalanced = ['a/b']\n", "balanced"),
        ("[router]\nstrong = true\n", "strong"),
    ):
        with pytest.raises(ValueError, match=match):
            load_user_config(_write_router_config(tmp_path, snippet))


def test_load_user_config_rejects_unknown_router_key(tmp_path) -> None:
    path = _write_router_config(tmp_path, "[router]\nfast = 'google/x'\ntier = 'y'\n")
    with pytest.raises(UnknownConfigField, match=r"\[router\].*tier"):
        load_user_config(path)


def test_load_user_config_warns_on_bare_tier_model_id(tmp_path, caplog) -> None:
    path = _write_router_config(
        tmp_path,
        "[router]\n"
        "enabled = true\n"
        'fast = "gemini-2.5-flash"\n'
        'balanced = "anthropic/claude-sonnet-4-5"\n'
        'strong = "   "\n',
    )
    with caplog.at_level(logging.WARNING, logger="zenagent.config"):
        config = load_user_config(path)

    # Malformed (non-empty, no "/") and blank values are treated as unconfigured.
    assert config.router == RouterConfig(
        enabled=True, fast="", balanced="anthropic/claude-sonnet-4-5", strong=""
    )
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING and record.name == "zenagent.config"
    ]
    assert any("router.fast" in message for message in warnings)
    assert any("provider/model-id" in message for message in warnings)


def test_project_config_rejects_router_section(tmp_path, monkeypatch) -> None:
    global_cfg = tmp_path / "home" / "config.toml"
    global_cfg.parent.mkdir(parents=True)
    global_cfg.write_text(
        "[router]\nenabled = true\nfast = 'google/gemini-2.5-flash'\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "config_path", lambda: global_cfg)

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    project_cfg = repo / ".zenagent" / "config.toml"
    project_cfg.parent.mkdir(parents=True)
    project_cfg.write_text(
        "[router]\nenabled = true\nstrong = 'anthropic/claude-opus-4-6'\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=r"\[router\].*global-only"):
        load_user_config(cwd=repo)
    with pytest.raises(ValueError, match=r"\[router\].*global-only"):
        config_module._load_config_file(project_cfg, project_layer=True)

    # The global layer still loads, and the merge keeps router from the base
    # (global) layer only — a forged project object cannot override it.
    base = config_module._load_config_file(global_cfg)
    assert base.router == RouterConfig(enabled=True, fast="google/gemini-2.5-flash")
    forged = UserConfig(router=RouterConfig(enabled=True, strong="anthropic/claude-opus-4-6"))
    assert config_module._merge_user_configs(base, forged).router == base.router


def test_upsert_router_config_preserves_comments_and_other_tables(tmp_path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        "# header comment stays\n"
        'default_model = "deepseek/deepseek-v4-pro"\n'
        "\n"
        "# subagent block comment\n"
        "[subagent]\n"
        "retries = 1\n"
        "\n"
        "[providers.deepseek]\n"
        'base_url = "https://ds.proxy.com"\n'
        "\n"
        "[limits]\n"
        "max_turns = 20\n",
        encoding="utf-8",
    )
    upsert_router_config(
        path,
        RouterConfig(
            enabled=True,
            fast="google/gemini-2.5-flash",
            balanced="anthropic/claude-sonnet-4-5",
            strong="",
        ),
    )
    text = path.read_text(encoding="utf-8")
    assert "# header comment stays" in text
    assert "# subagent block comment" in text
    parsed = tomllib.loads(text)
    assert parsed["default_model"] == "deepseek/deepseek-v4-pro"
    assert parsed["subagent"] == {"retries": 1}
    assert parsed["providers"]["deepseek"] == {"base_url": "https://ds.proxy.com"}
    assert parsed["limits"] == {"max_turns": 20}
    assert parsed["router"] == {
        "enabled": True,
        "fast": "google/gemini-2.5-flash",
        "balanced": "anthropic/claude-sonnet-4-5",
        "strong": "",
    }
    assert text.count("[router]") == 1

    # Re-upserting replaces the table instead of duplicating it, writing all
    # four keys (empty tiers as "").
    upsert_router_config(path, RouterConfig(enabled=False))
    text = path.read_text(encoding="utf-8")
    assert text.count("[router]") == 1
    assert "# header comment stays" in text
    parsed = tomllib.loads(text)
    assert parsed["router"] == {
        "enabled": False,
        "fast": "",
        "balanced": "",
        "strong": "",
    }
    assert parsed["subagent"] == {"retries": 1}
    assert parsed["limits"] == {"max_turns": 20}

    # A missing file is created with just the [router] table.
    fresh = tmp_path / "nested" / "fresh.toml"
    upsert_router_config(
        fresh, RouterConfig(enabled=True, strong="anthropic/claude-opus-4-6")
    )
    assert tomllib.loads(fresh.read_text(encoding="utf-8"))["router"] == {
        "enabled": True,
        "fast": "",
        "balanced": "",
        "strong": "anthropic/claude-opus-4-6",
    }
