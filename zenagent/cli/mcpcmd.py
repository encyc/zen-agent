"""``zen mcp``: project-layer trust, project switches, scope, and builtin switches.

A committed ``.zenagent/mcp.json`` spawns commands at launch; the trust list is
what stands between a hostile checkout and the next session start. The builtin
servers are the mirror image: their definition belongs to zen, so the only user
verb is a switch — and that switch is written to settings, never to mcp.json,
because a pin copied into a user file cannot be moved by a zen upgrade.
"""

from __future__ import annotations

import sys
from pathlib import Path


def run_mcp_command(
    action: str | None, name: str | None, extra: str | None = None
) -> int:
    """``zen mcp [list | trust <name> | enable|disable <name> | scope <name> global|project]``."""
    from zenagent.mcp.builtin import BUILTIN_SERVERS, builtin_row, set_builtin_enabled
    from zenagent.mcp.config import (
        load_mcp_layers,
        load_project_disabled,
        move_mcp_server,
        set_project_enabled,
        trust_project_server,
        untrusted_project_servers,
    )

    cwd = Path.cwd()

    if action == "trust":
        if not name:
            print("usage: zen mcp trust <server-name>", file=sys.stderr)
            return 2
        trust_project_server(name, cwd=cwd)
        print(f"trusted project mcp server: {name}")
        return 0

    if action in ("enable", "disable"):
        target = name or ""
        enabled = action == "enable"
        if target in BUILTIN_SERVERS:
            set_builtin_enabled(target, enabled)
            row = builtin_row(target)
            print(
                f"{row['label']} ({row['version']}) "
                f"{'enabled' if enabled else 'disabled'}; takes effect in the next session"
            )
            return 0
        global_map, project_map = load_mcp_layers(cwd=cwd)
        if target in global_map or target in project_map:
            set_project_enabled(target, enabled, cwd=cwd)
            print(
                f"mcp server '{target}' {'enabled' if enabled else 'disabled'} "
                "for this project; takes effect in the next session"
            )
            return 0
        known = sorted(set(global_map) | set(project_map) | set(BUILTIN_SERVERS))
        print(
            f"unknown mcp server: {target or '(none)'} (known: {', '.join(known) or '(none)'})",
            file=sys.stderr,
        )
        return 2

    if action == "scope":
        target = name or ""
        layer = (extra or "").lower()
        if not target or layer not in ("global", "project"):
            print(
                "usage: zen mcp scope <server-name> global|project",
                file=sys.stderr,
            )
            return 2
        try:
            dest = move_mcp_server(target, layer, cwd=cwd)
        except (KeyError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(f"moved mcp server '{target}' to {layer} ({dest})")
        return 0

    if action not in (None, "list"):
        print(
            f"unknown mcp action: {action} (expected: list, trust, enable, disable, scope)",
            file=sys.stderr,
        )
        return 2

    global_map, project_map = load_mcp_layers(cwd=cwd)
    disabled = load_project_disabled(cwd=cwd)
    untrusted_list = untrusted_project_servers(cwd=cwd)
    untrusted = set(untrusted_list)

    if not untrusted_list:
        print("no untrusted project mcp servers")
    for server_name in untrusted_list:
        print(f"untrusted: {server_name}  (trust it: zen mcp trust {server_name})")
    for server_name in sorted(global_map):
        state = "disabled (project)" if server_name in disabled else "enabled"
        print(f"global: {server_name} — {state}")
    for server_name in sorted(project_map):
        if server_name in untrusted:
            state = "untrusted"
        elif server_name in disabled:
            state = "disabled (project)"
        else:
            state = "enabled"
        print(f"project: {server_name} — {state}")
    for server_name in BUILTIN_SERVERS:
        row = builtin_row(server_name)
        state = "enabled" if row["enabled"] else "off"
        verb = "disable" if row["enabled"] else "enable"
        print(
            f"builtin: {row['id']} ({row['label']} {row['version']}) — {state}"
            f"  [zen mcp {verb} {row['id']}]"
        )
    return 0
