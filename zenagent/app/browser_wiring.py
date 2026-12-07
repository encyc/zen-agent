"""Per-runtime built-in browser attachment (keeps Runtime attrs/WMC lean)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from zenagent import settings
from zenagent.browser import (
    BrowserHost,
    find_browser_executable,
    is_playwright_mcp_claimable,
    pick_free_port,
)
from zenagent.mcp.schema import McpServerConfig

if TYPE_CHECKING:
    from zenagent.app.runtime_types import RuntimeLike as Runtime

__all__ = [
    "clear_takeover",
    "close_browser",
    "close_many",
    "get_browser",
    "on_session_switch",
    "prepare_browser_claim",
    "set_browser",
    "set_browser_emitter",
]

_HOSTS: WeakKeyDictionary[Any, BrowserHost] = WeakKeyDictionary()
_EMITTERS: WeakKeyDictionary[Any, Any] = WeakKeyDictionary()
#: Exceeds Playwright MCP's 60s default navigation timeout so slow pages return
#: Playwright's own structured result instead of a premature 30s transport cut.
PLAYWRIGHT_MCP_TIMEOUT_S = 65.0


def _wk_get(store: WeakKeyDictionary[Any, Any], key: Any) -> Any:
    if key is None:
        return None
    try:
        return store.get(key)
    except TypeError:
        return None


def _wk_pop(store: WeakKeyDictionary[Any, Any], key: Any) -> Any:
    if key is None:
        return None
    try:
        return store.pop(key, None)
    except TypeError:
        return None


def _wk_set(store: WeakKeyDictionary[Any, Any], key: Any, value: Any) -> None:
    if key is None:
        return
    try:
        if value is None:
            store.pop(key, None)
        else:
            store[key] = value
    except TypeError:
        pass


def get_browser(runtime: Any) -> BrowserHost | None:
    return _wk_get(_HOSTS, runtime)


def set_browser(runtime: Any, host: BrowserHost | None) -> None:
    _wk_set(_HOSTS, runtime, host)
    if host is not None:
        emitter = _wk_get(_EMITTERS, runtime)
        if emitter is not None:
            host.set_emitter(emitter)


def set_browser_emitter(runtime: Any, emit: Any) -> None:
    _wk_set(_EMITTERS, runtime, emit)
    host = _wk_get(_HOSTS, runtime)
    if host is not None:
        host.set_emitter(emit)


def clear_takeover(runtime: Any) -> None:
    host = get_browser(runtime)
    if host is not None:
        host.set_takeover(False)


async def on_session_switch(runtime: Any) -> None:
    host = get_browser(runtime)
    if host is not None:
        await host.on_session_switch()


async def close_browser(runtime: Any, *, grace_s: float = 0.5) -> None:
    host = _wk_pop(_HOSTS, runtime)
    if host is not None:
        await host.close(grace_s=grace_s)


async def close_many(runtimes: list[Any], *, grace_s: float = 0.5) -> None:
    hosts = [h for rt in runtimes if (h := _wk_pop(_HOSTS, rt)) is not None]
    if hosts:
        await asyncio.gather(
            *(host.close(grace_s=grace_s) for host in hosts),
            return_exceptions=True,
        )


def prepare_browser_claim(
    runtime: Runtime | None,
    configs: dict[str, McpServerConfig],
) -> tuple[dict[str, McpServerConfig], BrowserHost | None]:
    """Claim a default Playwright MCP server when desktop built-in browser is on."""
    if runtime is None:
        return configs, None
    options = getattr(runtime, "_options", None)
    if not getattr(options, "builtin_browser", False):
        return configs, None
    if not bool(settings.get_pref("builtin_browser", True)):
        return configs, None

    target_name: str | None = None
    for name, cfg in configs.items():
        if cfg.transport_kind == "stdio" and is_playwright_mcp_claimable(
            cfg.command, cfg.env
        ):
            target_name = name
            break
    if target_name is None:
        return configs, None

    emitter = _wk_get(_EMITTERS, runtime)
    executable = find_browser_executable()
    if executable is None:
        host = BrowserHost(
            project_root=runtime.root,
            claimed_server=None,
            unavailable_reason="没找到 Chrome",
            emit=emitter,
        )
        return configs, host

    original_cfg = configs[target_name]
    if original_cfg.timeout_s is None:
        original_cfg = replace(original_cfg, timeout_s=PLAYWRIGHT_MCP_TIMEOUT_S)
    port = pick_free_port()
    claimed_cfg = replace(
        original_cfg,
        env={
            **original_cfg.env,
            "PLAYWRIGHT_MCP_CDP_ENDPOINT": f"http://127.0.0.1:{port}",
        },
    )
    updated = {**configs, target_name: claimed_cfg}

    async def _restart_mcp(new_port: int) -> bool:
        manager = getattr(runtime, "mcp", None)
        if manager is None:
            return False
        rotated = replace(
            original_cfg,
            env={
                **original_cfg.env,
                "PLAYWRIGHT_MCP_CDP_ENDPOINT": f"http://127.0.0.1:{new_port}",
            },
        )
        return await manager.restart_server(target_name, rotated)

    async def _fallback_mcp() -> bool:
        manager = getattr(runtime, "mcp", None)
        if manager is None:
            return False
        return await manager.restart_server(target_name, original_cfg)

    host = BrowserHost(
        project_root=runtime.root,
        claimed_server=target_name,
        port=port,
        executable=executable,
        emit=emitter,
        restart_mcp=_restart_mcp,
        fallback_mcp=_fallback_mcp,
    )
    return updated, host
