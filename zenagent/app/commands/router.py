"""The ``/router`` slash command: show or toggle the Provider Router."""

from __future__ import annotations

from pathlib import Path

from zenagent import config as _config_mod
from zenagent.app.commands.types import CommandResult
from zenagent.app.runtime.provider_reload import (
    is_pending_provider_rebind,
    reload_providers,
)
from zenagent.providers.config_store import upsert_router_config
from zenagent.providers.router import RouterConfig

__all__ = ["run_router_command"]


def _status_text(config: RouterConfig, pending: bool) -> str:
    state = "on" if config.enabled else "off"
    lines = [f"Provider Router: {state}"]
    for tier in ("fast", "balanced", "strong"):
        target = config.target_for(tier)  # type: ignore[arg-type]
        lines.append(f"  {tier}: {target or '(unconfigured)'}")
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
    return CommandResult(message=_status_text(config, pending))
