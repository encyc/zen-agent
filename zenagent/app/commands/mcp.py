"""Shared ``/mcp`` slash command: list layers, toggle project switches, scope, trust, retry."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from zenagent.app.commands.desktop import desktop_mcp_line
from zenagent.app.commands.types import CommandResult
from zenagent.i18n import t
from zenagent.mcp.builtin import BUILTIN_SERVERS, builtin_row, set_builtin_enabled
from zenagent.mcp.config import (
    load_mcp_layers,
    load_project_disabled,
    move_mcp_server,
    set_project_enabled,
    trust_project_server,
    untrusted_project_servers,
)

__all__ = ["run_mcp_command"]


def _project_root(services: Any) -> Path:
    root = getattr(services.runtime, "root", None) or getattr(
        services.runtime, "cwd", None
    )
    return Path(root) if root is not None else Path.cwd()


async def _maybe_refresh(
    services: Any, *, force: bool = False
) -> tuple[bool, str | None]:
    if services.runtime.agent.is_streaming:
        return False, None
    try:
        if force:
            try:
                await services.runtime.refresh_mcp(force=True)
            except TypeError:
                await services.runtime.refresh_mcp()
        else:
            await services.runtime.refresh_mcp()
    except RuntimeError as exc:
        return False, str(exc)
    return True, None


async def _maybe_reconfigure(services: Any) -> tuple[bool, str | None]:
    if services.runtime.agent.is_streaming:
        return False, None
    try:
        reconfigure = getattr(services.runtime, "reconfigure_plugins", None)
        if callable(reconfigure):
            await reconfigure()
        else:
            await services.runtime.refresh_mcp()
    except RuntimeError as exc:
        return False, str(exc)
    return True, None


def _known_configured_names(cwd: Path) -> set[str]:
    global_map, project_map = load_mcp_layers(cwd=cwd)
    return set(global_map) | set(project_map)


def _format_status(services: Any, cwd: Path, *, refreshed: bool) -> str:
    manager = services.runtime.mcp
    streaming = services.runtime.agent.is_streaming
    lines: list[str] = []
    if manager is not None:
        connected = ", ".join(manager.connected_names) or "(none)"
        suffix = (
            " · tools not refreshed while the agent is working"
            if streaming or not refreshed
            else ""
        )
        lines.append(t("cmdmsg.mcp_connected", connected=connected, suffix=suffix))
    else:
        lines.append(t("cmdmsg.no_mcp"))

    builtin_line = desktop_mcp_line(services.runtime)
    if builtin_line is not None:
        lines.append(builtin_line)

    global_map, project_map = load_mcp_layers(cwd=cwd)
    if not global_map and not project_map and builtin_line is None and manager is not None:
        status_fn = getattr(manager, "status", None)
        for st in status_fn() if callable(status_fn) else ():
            for warn in getattr(st, "warnings", ()):
                lines.append(f"  ! {st.name}: {warn}")
        return "\n".join(lines)
    disabled = load_project_disabled(cwd=cwd)
    untrusted = set(untrusted_project_servers(cwd=cwd))

    for name in sorted(global_map):
        state = "disabled (project)" if name in disabled else "enabled"
        lines.append(f"  - {name} [global] — {state}")
    for name in sorted(project_map):
        if name in untrusted:
            state = "untrusted"
        elif name in disabled:
            state = "disabled (project)"
        else:
            state = "enabled"
        lines.append(f"  - {name} [project] — {state}")
    for name in BUILTIN_SERVERS:
        row = builtin_row(name)
        state = "enabled" if row["enabled"] else "off"
        lines.append(f"  - {name} [builtin] — {state}")

    if manager is not None:
        status_fn = getattr(manager, "status", None)
        for st in status_fn() if callable(status_fn) else ():
            for warn in getattr(st, "warnings", ()):
                lines.append(f"  ! {st.name}: {warn}")
    return "\n".join(lines)


async def _handle_toggle(
    services: Any, cwd: Path, name: str, *, enabled: bool
) -> CommandResult:
    verb = "enabled" if enabled else "disabled"
    if name in BUILTIN_SERVERS:
        set_builtin_enabled(name, enabled)
    elif name in _known_configured_names(cwd):
        set_project_enabled(name, enabled, cwd=cwd)
    else:
        known = sorted(_known_configured_names(cwd) | set(BUILTIN_SERVERS))
        known_text = ", ".join(known) or "(none)"
        return CommandResult(
            message=f"Unknown MCP server: {name} (known: {known_text})"
        )

    refreshed, err = await _maybe_reconfigure(services)
    untrusted_note = (
        f" (still untrusted; run `/mcp trust {name}` to connect)"
        if enabled and name in set(untrusted_project_servers(cwd=cwd))
        else ""
    )
    if err is not None:
        return CommandResult(
            message=f"MCP server '{name}' {verb} in config, reload deferred: {err}{untrusted_note}"
        )
    if not refreshed:
        return CommandResult(
            message=f"MCP server '{name}' {verb}; takes effect after the current turn.{untrusted_note}"
        )
    return CommandResult(message=f"MCP server '{name}' {verb}.{untrusted_note}")


async def _handle_scope(
    services: Any, cwd: Path, name: str, target_layer: str
) -> CommandResult:
    if target_layer not in ("global", "project"):
        return CommandResult(
            message="Usage: /mcp scope <name> global|project"
        )
    if name not in _known_configured_names(cwd):
        return CommandResult(message=f"Unknown MCP server: {name}")
    try:
        dest = move_mcp_server(name, target_layer, cwd=cwd)
    except (KeyError, ValueError) as exc:
        return CommandResult(message=str(exc))
    refreshed, err = await _maybe_reconfigure(services)
    if err is not None:
        return CommandResult(
            message=f"Moved '{name}' to {target_layer} ({dest}); reload deferred: {err}"
        )
    if not refreshed:
        return CommandResult(
            message=f"Moved '{name}' to {target_layer} ({dest}); takes effect after the current turn."
        )
    return CommandResult(message=f"Moved '{name}' to {target_layer} ({dest}).")


async def _handle_trust(
    services: Any, cwd: Path, name: str
) -> CommandResult:
    _, project_map = load_mcp_layers(cwd=cwd)
    if name not in project_map:
        return CommandResult(message=f"Unknown project MCP server: {name}")
    trust_project_server(name, cwd=cwd)
    refreshed, err = await _maybe_reconfigure(services)
    if err is not None:
        return CommandResult(
            message=f"Trusted project MCP server '{name}'; reload deferred: {err}"
        )
    if not refreshed:
        return CommandResult(
            message=f"Trusted project MCP server '{name}'; takes effect after the current turn."
        )
    return CommandResult(message=f"Trusted project MCP server '{name}'.")


async def run_mcp_command(services: Any, argument: str) -> CommandResult:
    """Dispatch ``/mcp [add|enable|disable|scope|trust|retry]``."""
    raw = argument.strip()
    lower = raw.lower()
    if lower in ("add", "wizard"):
        return CommandResult(message=t("cmdmsg.mcp_add_hint"), screen="mcp-add")

    cwd = _project_root(services)
    parts = raw.split()
    action = parts[0].lower() if parts else ""

    if action == "enable" and len(parts) == 2:
        return await _handle_toggle(services, cwd, parts[1], enabled=True)
    if action == "disable" and len(parts) == 2:
        return await _handle_toggle(services, cwd, parts[1], enabled=False)
    if action == "scope" and len(parts) == 3:
        return await _handle_scope(services, cwd, parts[1], parts[2].lower())
    if action == "trust" and len(parts) == 2:
        return await _handle_trust(services, cwd, parts[1])
    if action in ("enable", "disable", "scope", "trust"):
        return CommandResult(
            message=(
                "Usage: /mcp [enable <name> | disable <name> | "
                "scope <name> global|project | trust <name> | retry | add]"
            )
        )

    if action in ("retry", "list") or not raw:
        if (
            action != "list"
            and services.runtime.mcp is None
            and not _known_configured_names(cwd)
        ):
            return CommandResult(message=t("cmdmsg.no_mcp"))
        if action == "list":
            return CommandResult(
                message=_format_status(services, cwd, refreshed=True)
            )
        refreshed, err = await _maybe_refresh(services, force=(action == "retry"))
        if err is not None:
            return CommandResult(message=err)
        return CommandResult(
            message=_format_status(services, cwd, refreshed=refreshed)
        )

    return CommandResult(
        message=(
            f"Unknown /mcp subcommand: {parts[0]}. "
            "Try: enable, disable, scope, trust, retry, add"
        )
    )
