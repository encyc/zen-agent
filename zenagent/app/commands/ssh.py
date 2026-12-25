"""Shared ``/ssh`` slash command: read-only host inspection and connectivity test."""

from __future__ import annotations

from zenagent.app.commands.types import CommandResult
from zenagent.ssh.runner import test_ssh_host
from zenagent.ssh.store import SshHost, get_ssh_host, load_ssh_store

__all__ = ["run_ssh_command"]


def _format_target(host: SshHost) -> str:
    if host.source == "ssh_config" and host.ssh_alias:
        return host.ssh_alias
    user_prefix = f"{host.user}@" if host.user else ""
    target = host.hostname or host.id
    port_suffix = f":{host.port}" if host.port is not None else ""
    return f"{user_prefix}{target}{port_suffix}"


def _list_hosts() -> CommandResult:
    snapshot = load_ssh_store()
    if not snapshot.hosts:
        return CommandResult(
            message="No SSH hosts configured. Add one with `zen ssh add` or in Desktop settings."
        )
    lines = ["SSH hosts:"]
    for host in snapshot.hosts:
        state = "enabled" if host.enabled else "disabled"
        lines.append(
            f"  - {host.id} ({_format_target(host)}) — {state}, {host.permission}"
        )
    return CommandResult(message="\n".join(lines))


def _show_host(alias: str) -> CommandResult:
    host = get_ssh_host(alias)
    if host is None:
        return CommandResult(message=f"Unknown SSH host: {alias}")
    lines = [
        f"SSH host: {host.id}",
        f"  target: {_format_target(host)}",
        f"  enabled: {'yes' if host.enabled else 'no'}",
        f"  permission: {host.permission}",
    ]
    if host.identity_file:
        lines.append(f"  identity_file: {host.identity_file}")
    if host.proxy_jump:
        lines.append(f"  proxy_jump: {host.proxy_jump}")
    if host.default_cwd:
        lines.append(f"  default_cwd: {host.default_cwd}")
    return CommandResult(message="\n".join(lines))


async def run_ssh_command(argument: str) -> CommandResult:
    """Dispatch ``/ssh [list | show <alias> | test <alias>]``."""
    raw = argument.strip()
    if not raw or raw.lower() == "list":
        return _list_hosts()

    parts = raw.split()
    action = parts[0].lower()

    if action == "show" and len(parts) == 2:
        return _show_host(parts[1])

    if action == "test" and len(parts) == 2:
        host = get_ssh_host(parts[1])
        if host is None:
            return CommandResult(message=f"Unknown SSH host: {parts[1]}")
        result = await test_ssh_host(host)
        status = "ok" if result.ok else f"failed ({result.error_kind or 'error'})"
        return CommandResult(
            message=f"SSH test '{host.id}': {status} · {result.latency_ms}ms — {result.message}"
        )

    if action in ("add", "remove", "rm", "enable", "disable", "import"):
        return CommandResult(
            message=(
                f"`/ssh {action}` is not supported in-session. "
                "Use `zen ssh` in your terminal or Desktop settings to manage SSH hosts."
            )
        )

    return CommandResult(message="Usage: /ssh [list | show <alias> | test <alias>]")
