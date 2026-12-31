"""Streaming-safe provider catalog hot-reload for a live Runtime."""

from __future__ import annotations

import asyncio
from typing import Any
from weakref import WeakKeyDictionary, WeakSet

from zenagent.app.support import (
    api_key_for,
    model_api_of,
    model_window_of,
    session_id_for,
)
from zenagent.config import apply_user_config, load_user_config
from zenagent.providers.catalog import Model, ProviderConfig, load_catalog

__all__ = [
    "apply_pending_provider_rebind",
    "is_pending_provider_rebind",
    "reload_providers",
    "set_provider_overrides",
]

_PROVIDER_OVERRIDES: WeakKeyDictionary[Any, dict[str, ProviderConfig]] = (
    WeakKeyDictionary()
)
_PENDING_REBIND: WeakSet[Any] = WeakSet()
_REBIND_TASKS: WeakKeyDictionary[Any, asyncio.Task[None]] = WeakKeyDictionary()


def set_provider_overrides(
    runtime: Any, overrides: dict[str, ProviderConfig] | None
) -> None:
    """Remember host/app-supplied provider overrides for future reloads."""
    _PROVIDER_OVERRIDES[runtime] = dict(overrides or {})


def is_pending_provider_rebind(runtime: Any) -> bool:
    return runtime in _PENDING_REBIND


def _pick_fallback_model(runtime: Any, prev_provider_id: str) -> Model | None:
    same_provider = runtime.catalog.get(prev_provider_id)
    if same_provider is not None:
        for candidate in same_provider.models:
            if api_key_for(runtime.catalog, candidate) is not None:
                return candidate
    for prov in runtime.catalog.values():
        for candidate in prov.models:
            if api_key_for(runtime.catalog, candidate) is not None:
                return candidate
    return None


def _recompose_router_prompt(runtime: Any) -> None:
    """Re-render the system prompt so router guidance follows ``[router]``.

    Called after the model rebind; the streaming path defers the whole
    reconcile (see :func:`reload_providers`), so this never runs mid-stream.
    """
    if not hasattr(runtime, "agent"):
        return
    try:
        from zenagent.app.runtime.skills_recompose import recompose

        recompose(runtime)
    except Exception:  # noqa: BLE001 - prompt refresh must never break reload
        return


def _reconcile_model_after_reload(runtime: Any) -> None:
    if runtime.model is not None:
        provider = runtime.catalog.get(runtime.model.provider)
        matched = (
            next((m for m in provider.models if m.id == runtime.model.id), None)
            if provider is not None
            else None
        )
        runtime.model = (
            matched
            if matched is not None
            else _pick_fallback_model(runtime, runtime.model.provider)
        )

    if hasattr(runtime, "guard"):
        window = model_window_of(runtime.model)
        api = model_api_of(runtime.model)
        if hasattr(runtime.guard, "set_model"):
            runtime.guard.set_model(window, api)
        else:
            runtime.guard.context_window = window
            runtime.guard.api = api
    if not hasattr(runtime, "agent"):
        return

    runtime.agent.model = runtime.model
    if runtime.model is None:
        runtime.agent.api_key = ""
        runtime.agent.thinking = "off"
        runtime.agent.session_id = None
        runtime.missing_api_key = None
        return

    runtime.agent.thinking = (
        "off" if not runtime.model.reasoning else (runtime.agent.thinking or "medium")
    )
    runtime.agent.session_id = session_id_for(runtime.model)
    if not runtime.reload_api_key():
        provider = runtime.catalog.get(runtime.model.provider)
        runtime.agent.api_key = ""
        runtime.missing_api_key = (
            provider.api_key_env if provider and provider.api_key_env else None
        )


async def _wait_and_rebind(runtime: Any) -> None:
    try:
        agent = getattr(runtime, "agent", None)
        wait_fn = getattr(agent, "wait_for_idle", None)
        if callable(wait_fn):
            await wait_fn()
        apply_pending_provider_rebind(runtime)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - background rebind must not crash the loop
        return


def _apply_app_providers(
    catalog: dict[str, ProviderConfig],
    app: object | None,
    *,
    runtime_overrides: dict[str, ProviderConfig] | None = None,
) -> dict[str, ProviderConfig]:
    if app is not None:
        raw = getattr(app, "providers", ())
        items = raw() if callable(raw) else raw
        for provider in items:
            catalog[provider.id] = provider
    if runtime_overrides:
        catalog.update(runtime_overrides)
    return catalog


def reload_providers(runtime: Any) -> Model | None:
    """Reload ``config.toml`` + catalog and rebind the active model when idle."""
    runtime_options = getattr(runtime, "_options", None)
    app = getattr(runtime_options, "app", None)
    overrides = _PROVIDER_OVERRIDES.get(runtime) or None

    runtime.user_config = load_user_config(cwd=runtime.root)
    base_catalog = _apply_app_providers(
        load_catalog(), app, runtime_overrides=overrides
    )
    runtime.catalog = apply_user_config(
        base_catalog, runtime.user_config, runtime.warnings
    )

    agent = getattr(runtime, "agent", None)
    if agent is not None and getattr(agent, "is_streaming", False):
        _PENDING_REBIND.add(runtime)
        if runtime not in _REBIND_TASKS or _REBIND_TASKS[runtime].done():
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is not None:
                _REBIND_TASKS[runtime] = loop.create_task(_wait_and_rebind(runtime))
        return runtime.model

    _PENDING_REBIND.discard(runtime)
    _reconcile_model_after_reload(runtime)
    _recompose_router_prompt(runtime)
    return runtime.model


def apply_pending_provider_rebind(runtime: Any) -> None:
    if runtime not in _PENDING_REBIND:
        return
    _PENDING_REBIND.discard(runtime)
    _reconcile_model_after_reload(runtime)
    _recompose_router_prompt(runtime)
