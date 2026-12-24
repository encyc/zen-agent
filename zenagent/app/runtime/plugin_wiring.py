"""Assemble plugin contributions into a Runtime.

``zenagent.plugins`` emits raw dicts and never imports the MCP layer; this
module is the one place that knows both sides. It validates every contributed
server with the same parser ``mcp.json`` uses, merges user servers over plugin
servers, and swaps a live manager when plugins are reconfigured.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from zenagent.app.runtime import browser_wiring
from zenagent.i18n import t
from zenagent.mcp.config import (
    McpServerConfig,
    filter_disabled,
    load_mcp_config,
    parse_server,
    withhold_untrusted_project_servers,
)
from zenagent.mcp.manager import McpManager
from zenagent.plugins import state as plugin_state
from zenagent.plugins.discovery import discover_plugins
from zenagent.plugins.state import credentials_for, is_enabled, resolve

if TYPE_CHECKING:
    from zenagent.app.runtime.types import RuntimeLike as Runtime
    from zenagent.app.runtime.types import RuntimeOptions

__all__ = [
    "PluginAssembly",
    "assemble_plugins",
    "attach_plugins",
    "reconfigure",
    "start_mcp",
    "start_plugins",
]


@dataclass
class PluginAssembly:
    configs: dict[str, McpServerConfig]
    skill_roots: list[Path]
    extension_files: list[str]
    statuses: dict[str, str]
    warnings: list[str]


def extension_drift(path: str | Path, plugin_id: str) -> bool:
    """Whether a plugin's contributed extension no longer matches its install.

    ``False`` when nothing was pinned (pre-pinning installs) or the file is
    gone — discovery reports missing files its own way.
    """
    recorded = plugin_state.extension_hash(plugin_id)
    if recorded is None:
        return False
    try:
        current = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return False
    return current != recorded


def assemble_plugins(
    *, user_configs: dict[str, McpServerConfig] | None = None
) -> PluginAssembly:
    """Merge installed plugins with the user's own MCP servers."""
    manifests, warnings = discover_plugins()
    statuses: dict[str, str] = {}
    servers: dict[str, McpServerConfig] = {}
    skill_roots: list[Path] = []
    extension_files: list[str] = []

    for manifest in manifests:
        if not is_enabled(manifest.id):
            statuses[manifest.id] = "disabled"
            continue
        resolved = resolve(manifest, credentials_for(manifest.id))
        skill_roots.extend(resolved.skill_roots)
        if resolved.extension is not None:
            if extension_drift(resolved.extension, manifest.id):
                warnings.append(
                    f"{manifest.id}: extension changed since install — "
                    "reinstall it if this was not you"
                )
            extension_files.append(str(resolved.extension))
        if resolved.missing:
            statuses[manifest.id] = "needs_credentials"
            warnings.append(
                f"{manifest.id}: missing credentials {', '.join(resolved.missing)}"
            )
            continue
        statuses[manifest.id] = "ready"
        for name, raw in resolved.servers.items():
            try:
                servers[name] = parse_server(name, raw)
            except ValueError as exc:
                warnings.append(f"{name}: {exc}")

    merged = {**servers, **(user_configs or {})}
    return PluginAssembly(merged, skill_roots, extension_files, statuses, warnings)


def _filter_allowed_mcp(
    configs: dict[str, McpServerConfig],
    runtime: Runtime | None,
) -> dict[str, McpServerConfig]:
    """Restrict MCP servers to ``runtime.profile.mcp_servers_allow`` when set.

    ``None`` keeps the full server set; ``()`` mounts no MCP servers.
    """
    if runtime is None:
        return configs
    allow = getattr(getattr(runtime, "profile", None), "mcp_servers_allow", None)
    if allow is None:
        return configs
    allowed = set(allow)
    return {name: cfg for name, cfg in configs.items() if name in allowed}


def _load_runtime_mcp(
    runtime: Runtime, options: RuntimeOptions | None
) -> dict[str, McpServerConfig]:
    """The session's user-layer MCP configs, behind the project trust gate.

    Shared by attach and reconfigure. An explicit ``--mcp-file`` is the
    user's own deliberate choice; the project layer is a committed file
    anyone can have written (audit P1-1), so its stdio servers need a
    per-name trust — on EVERY load: a plugin reload must not silently
    respawn the servers bootstrap withheld.
    """
    mcp_file = getattr(options, "mcp_file", None)
    configs = load_mcp_config(mcp_file, cwd=runtime.root)
    if options is not None and options.mcp_servers:
        configs = {
            name: config
            for name, config in configs.items()
            if name in options.mcp_servers
        }
    configs = _filter_allowed_mcp(configs, runtime)
    if mcp_file is None:
        configs, untrusted = withhold_untrusted_project_servers(
            configs, cwd=runtime.root
        )
        for name in untrusted:
            runtime._note(
                f"mcp: project server '{name}' is not trusted; "
                f"run: zen mcp trust {name}"
            )
        configs = filter_disabled(configs, cwd=runtime.root)
    return configs


async def boot_contributions(
    runtime: Runtime, options: RuntimeOptions
) -> PluginAssembly | None:
    """The bootstrap seam for plugin contributions (audit finding 9).

    Runs unless the caller supplied its own tool list or the profile opts
    out; ``attach_plugins`` (inside ``start_plugins``) applies the project
    trust gate on every load.
    """
    if options.tools is not None or not runtime.profile.plugins:
        return None
    return await start_plugins(runtime, options)


def attach_plugins(runtime: Runtime, options: RuntimeOptions) -> PluginAssembly:
    """Bootstrap step: assemble plugins and hand the result to the runtime."""
    user_configs: dict[str, McpServerConfig] = {}
    if runtime.profile.mcp:
        user_configs = _load_runtime_mcp(runtime, options)
    assembly = assemble_plugins(user_configs=user_configs)
    runtime.plugin_statuses = assembly.statuses
    runtime._plugin_skill_roots = assembly.skill_roots
    runtime._plugin_extension_files = assembly.extension_files
    for warning in assembly.warnings:
        runtime._note(f"plugins {warning}")
    return assembly


def _bind_stdio_cwd(
    configs: dict[str, McpServerConfig],
    runtime: Runtime | None,
) -> dict[str, McpServerConfig]:
    """Give each stdio MCP server this runtime's cwd instead of the rpc host's."""
    if runtime is None:
        return configs
    runtime_cwd = getattr(runtime, "cwd", None)
    if runtime_cwd is None:
        return configs
    cwd_str = str(runtime_cwd)
    return {
        name: (
            replace(cfg, cwd=cwd_str)
            if isinstance(cfg, McpServerConfig)
            and cfg.transport_kind == "stdio"
            and cfg.cwd is None
            else cfg
        )
        for name, cfg in configs.items()
    }


async def start_mcp(
    configs: dict[str, McpServerConfig],
    *,
    retry_interval_s: float,
    runtime: Runtime | None = None,
) -> McpManager | None:
    """Build the MCP manager; with a live runtime, connect it off the boot path.

    A server that spawns a process (``npx``, ``ssh``) or answers over the
    network is routinely seconds away — one ``npx -y`` resolution alone can
    take longer than everything else in the boot put together. Waiting for it
    here used to hold the whole runtime hostage: no ``hello``, no window, and
    every request behind a server that may never answer. The manager is handed
    over immediately and :class:`Runtime` applies the tools the moment they
    land (``Runtime.wait_mcp`` at the next prompt is the bounded backstop).

    A caller without a runtime (tests, a one-shot headless build) still gets
    the connected manager, because it has nowhere else to put the wait.
    """
    configs = _filter_allowed_mcp(configs, runtime)
    if not configs:
        browser_wiring.set_browser(runtime, None)
        return None
    scoped_configs = _bind_stdio_cwd(configs, runtime)
    effective_configs, browser_host = browser_wiring.prepare_browser_claim(
        runtime, scoped_configs
    )
    browser_wiring.set_browser(runtime, browser_host)
    strict = bool(
        getattr(getattr(runtime, "user_config", None), "policy_mcp_strict", False)
    )
    extra_kwargs: dict[str, Any] = {"strict": True} if strict else {}
    if browser_host is not None:
        manager = McpManager(
            effective_configs,
            retry_interval_s=retry_interval_s,
            before_call=browser_host.before_call,
            after_call=browser_host.after_call,
            **extra_kwargs,
        )
    else:
        manager = McpManager(
            effective_configs, retry_interval_s=retry_interval_s, **extra_kwargs
        )
    if runtime is not None:
        runtime.begin_mcp_start(manager)
        return manager
    await manager.start()
    return manager


async def start_plugins(runtime: Runtime, options: RuntimeOptions) -> PluginAssembly:
    """Bootstrap step: assemble plugins and start their MCP manager."""
    assembly = attach_plugins(runtime, options)
    if runtime.profile.mcp:
        runtime.mcp = await start_mcp(
            assembly.configs,
            retry_interval_s=options.mcp_retry_interval_s,
            runtime=runtime,
        )
    return assembly


async def reconfigure(runtime: Runtime) -> list[str]:
    """Re-apply plugin contributions: swap the manager, then rediscover.

    The new manager starts before the old one closes, so tool calls keep
    working across the swap. Streaming is refused up front: tools cannot be
    exchanged under an in-flight request.
    """
    agent = getattr(runtime, "agent", None)
    if agent is not None and agent.is_streaming:
        raise RuntimeError(t("cmdmsg.cannot_reload"))
    options = runtime._options
    user_configs: dict[str, McpServerConfig] = {}
    if runtime.profile.mcp:
        # Same trust gate as bootstrap: a reload must not respawn the
        # untrusted project servers that were withheld at start.
        user_configs = _load_runtime_mcp(runtime, options)
    assembly = assemble_plugins(user_configs=user_configs)
    old, runtime.mcp = runtime.mcp, None
    await browser_wiring.close_browser(runtime)
    runtime.plugin_statuses = assembly.statuses
    runtime._plugin_skill_roots = assembly.skill_roots
    runtime._plugin_extension_files = assembly.extension_files
    runtime.extension_files = [
        *runtime.user_config.extensions,
        *(options.extension_paths if options is not None else []),
        *assembly.extension_files,
    ]
    if runtime.profile.mcp:
        retry = getattr(options, "mcp_retry_interval_s", None) or 30.0
        runtime.mcp = await start_mcp(
            assembly.configs, retry_interval_s=retry, runtime=runtime
        )
    if old is not None:
        await old.close()
    for warning in assembly.warnings:
        runtime._note(f"plugins {warning}")
    runtime.rediscover()
    ready = sum(1 for status in runtime.plugin_statuses.values() if status == "ready")
    return [f"{len(runtime.plugin_statuses)} plugins ({ready} ready)"]
