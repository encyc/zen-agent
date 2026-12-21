"""Provider Router wire ops: ``router_get`` and ``router_save``."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from zenagent import config as _config_mod
from zenagent.app.runtime.provider_reload import (
    is_pending_provider_rebind,
    reload_providers,
)
from zenagent.cli.rpc.errors import failure_frame
from zenagent.config import _load_config_file, apply_user_config
from zenagent.providers.catalog import (
    ModelRefError,
    ProviderConfig,
    load_catalog,
    resolve_model_ref,
)
from zenagent.providers.config_store import upsert_router_config
from zenagent.providers.router import VALID_TIERS, RouterConfig

__all__ = ["dispatch_router_op"]

_log = logging.getLogger(__name__)


def _global_catalog(global_cfg: Any) -> dict[str, ProviderConfig]:
    """Packaged + global-layer custom providers and overrides (no project layer)."""
    return apply_user_config(load_catalog(), global_cfg)


def _router_payload(config: RouterConfig) -> dict[str, Any]:
    return {
        "enabled": config.enabled,
        "fast": config.fast,
        "balanced": config.balanced,
        "strong": config.strong,
    }


def _parse_save_request(request: dict[str, Any]) -> RouterConfig:
    raw_enabled = request.get("enabled", False)
    if not isinstance(raw_enabled, bool):
        raise TypeError("router save: 'enabled' must be a boolean")
    values: dict[str, str] = {}
    for tier in VALID_TIERS:
        raw = request.get(tier, "")
        if raw is None:
            raw = ""
        if not isinstance(raw, str):
            raise TypeError(f"router save: {tier!r} must be a string")
        cleaned = raw.strip()
        if cleaned and "/" not in cleaned:
            raise ValueError(
                f"router save: {tier} must use provider/model-id (got {cleaned!r})"
            )
        values[tier] = cleaned
    return RouterConfig(enabled=raw_enabled, **values)


def _validate_targets(config: RouterConfig, global_cfg: Any) -> None:
    """Reject unknown tier targets only while the router is enabled.

    A disabled router accepts stale/removed models so a user can always turn
    it off or clear entries without being trapped; a missing API key never
    blocks a save (runtime falls back gracefully).
    """
    if not config.enabled:
        return
    catalog = _global_catalog(global_cfg)
    for tier in VALID_TIERS:
        target = config.target_for(tier)
        if not target:
            continue
        try:
            resolve_model_ref(catalog, target)
        except ModelRefError as exc:
            raise ValueError(f"router {tier}: {exc}") from exc


def _reload_and_broadcast(server: Any, host: Any) -> bool:
    """Reload live coding runtimes + in-process bot slots; return any pending."""
    pending = False
    runtime = getattr(server, "runtime", None)
    if runtime is not None:
        reload_providers(runtime)
        pending = pending or is_pending_provider_rebind(runtime)
        chat = getattr(server, "chat", None)
        if chat is not None and getattr(runtime, "missing_api_key", None) is None:
            chat.clear_last_error()
    if host is None:
        return pending
    for slot in list(host.slots.values()):
        if getattr(slot, "server", None) is server:
            continue
        try:
            reload_providers(slot.runtime)
        except (OSError, ValueError):
            continue
        pending = pending or is_pending_provider_rebind(slot.runtime)
    bot_reload = getattr(host, "reload_providers", None)
    if bot_reload is None:
        try:
            from zenagent.cli.rpc.bot_host import bot_host_for

            bot_host = bot_host_for(host)
            bot_reload = (
                getattr(bot_host, "reload_providers", None)
                if bot_host is not None
                else None
            )
        except Exception:  # noqa: BLE001 - optional bot host lookup
            bot_reload = None
    if callable(bot_reload):
        try:
            if bot_reload():
                pending = True
        except Exception as exc:  # noqa: BLE001 - bot reload must not break save
            _log.debug("bot router reload failed: %s", exc)
    return pending


def _handle_get(server: Any, request_id: Any) -> None:
    cfg_path = _config_mod.config_path()
    try:
        global_cfg = _load_config_file(cfg_path)
        router_cfg = global_cfg.router
    except (ValueError, OSError):
        router_cfg = RouterConfig()
    server._send(
        {
            "type": "result",
            "id": request_id,
            "ok": True,
            "router": _router_payload(router_cfg),
        }
    )


def _handle_save(
    server: Any, request: dict[str, Any], request_id: Any, host: Any
) -> None:
    cfg_path = _config_mod.config_path()
    new_cfg = _parse_save_request(request)
    global_cfg = _load_config_file(cfg_path)
    _validate_targets(new_cfg, global_cfg)
    upsert_router_config(Path(cfg_path), new_cfg)
    apply_pending = _reload_and_broadcast(server, host)
    server._send(
        {
            "type": "result",
            "id": request_id,
            "ok": True,
            "router": _router_payload(new_cfg),
            "apply_pending": apply_pending,
        }
    )


async def dispatch_router_op(
    server: Any,
    request: dict[str, Any],
    request_id: Any,
    *,
    op: str,
    host: Any = None,
) -> None:
    """Dispatch one provider-router op with sanitized error handling."""
    try:
        if op == "router_get":
            _handle_get(server, request_id)
            return
        if op == "router_save":
            _handle_save(server, request, request_id, host)
            return
        server._send(
            {
                "type": "error",
                "id": request_id,
                "message": f"unknown providers op: {op}",
            }
        )
    except (ValueError, TypeError, OSError) as exc:
        # Router validation messages are authored here (path-free, actionable):
        # send them as the error message so the UI can show what to fix.
        if isinstance(exc, ValueError) and str(exc).startswith("router "):
            server._send(
                {
                    "type": "error",
                    "id": request_id,
                    "message": str(exc),
                    "code": "config_failed",
                }
            )
            return
        server._send(
            failure_frame(
                request_id,
                code="config_failed",
                message="providers operation failed",
                exc=exc,
                op=op,
            )
        )

