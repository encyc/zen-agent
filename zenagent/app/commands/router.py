"""The ``/router`` slash command: show or toggle the Provider Router."""

from __future__ import annotations

from pathlib import Path

from zenagent import config as _config_mod
from zenagent.app.commands.types import CommandResult
from zenagent.app.runtime.provider_reload import (
    is_pending_provider_rebind,
    reload_providers,
)
from zenagent.app.support import api_key_for
from zenagent.providers.catalog import ModelRefError, resolve_model_ref
from zenagent.providers.config_store import upsert_router_config
from zenagent.providers.router import VALID_TIERS, RouterConfig

__all__ = ["run_router_command"]


def _tier_detail(runtime, target: str) -> str:
    """Inline hint for a configured target: missing key or absent from catalog.

    Mirrors the Desktop Model Router card's inline warnings so a TUI user sees
    why a tier will fall back at dispatch time.
    """
    catalog = getattr(runtime, "catalog", None) or {}
    try:
        model = resolve_model_ref(catalog, target)
    except ModelRefError:
        return " (not in catalog)"
    key = api_key_for(catalog, model)
    if key is None:
        provider = catalog.get(model.provider)
        env = provider.api_key_env if provider is not None else ""
        return f" (missing key{': ' + env if env else ''})"
    return ""


def _status_text(
    runtime, config: RouterConfig, pending: bool
) -> str:
    state = "on" if config.enabled else "off"
    lines = [f"Provider Router: {state}"]
    for tier in VALID_TIERS:
        target = config.target_for(tier).strip()
        if target:
            lines.append(f"  {tier}: {target}{_tier_detail(runtime, target)}")
        else:
            lines.append(f"  {tier}: (unconfigured)")
    if pending:
        lines.append("Applies after the current run finishes.")
    return "\n".join(lines)


async def run_router_command(runtime, argument: str) -> CommandResult:
    """``/router`` (status), ``/router on``, ``/router off``."""
    raw = argument.strip().lower()
    config: RouterConfig = getattr(runtime.user_config, "router", RouterConfig())
    if raw not in ("", "on", "off"):
        return CommandResult(
            message="Usage: /router [on|off]"
        )
    if raw in ("on", "off"):
        new_cfg = RouterConfig(
            enabled=(raw == "on"),
            fast=config.fast,
            balanced=config.balanced,
            strong=config.strong,
        )
        upsert_router_config(Path(_config_mod.config_path()), new_cfg)
        reload_providers(runtime)
        config = getattr(runtime.user_config, "router", new_cfg)
    pending = is_pending_provider_rebind(runtime)
    return CommandResult(message=_status_text(runtime, config, pending))
