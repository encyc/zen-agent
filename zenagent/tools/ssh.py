"""Managed SSH tools: ``ssh_exec`` and ``ssh_transfer``."""

from __future__ import annotations

import posixpath
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal

from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.prompts import tool_description
from zenagent.ssh.runner import run_ssh_exec, run_ssh_transfer
from zenagent.ssh.store import SshHost, enabled_ssh_hosts
from zenagent.tools._result import text_result

__all__ = ["build_ssh_tools", "format_ssh_hosts_entries"]

_DEFAULT_EXEC_TIMEOUT_S = 60
_DEFAULT_TRANSFER_TIMEOUT_S = 120
_DEFAULT_MAX_OUTPUT_BYTES = 32_768
_MAX_TIMEOUT_S = 600


def format_ssh_hosts_entries(hosts: Sequence[SshHost], *, max_chars: int = 1200) -> str:
    """Format enabled SSH hosts into compact prompt lines within ``max_chars``."""
    if not hosts or max_chars <= 0:
        return ""
    lines: list[str] = []
    used = 0
    for idx, host in enumerate(hosts):
        label = host.label or host.id
        desc = host.description.strip()
        meta_parts: list[str] = []
        if host.default_cwd:
            meta_parts.append(f"default_cwd: {host.default_cwd}")
        meta_parts.append(f"permission: {host.permission}")
        meta = f" [{', '.join(meta_parts)}]"
        body = f": {desc}" if desc else ""
        line = f"- {host.id} ({label}){body}{meta}"
        added = len(line) + (1 if lines else 0)
        remaining = len(hosts) - idx
        suffix = f"\n- ... ({remaining} more hosts)"
        if used + added > max_chars:
            if not lines:
                return line[:max_chars]
            if used + len(suffix) <= max_chars:
                lines.append(suffix.lstrip("\n"))
            break
        lines.append(line)
        used += added
    return "\n".join(lines)


def _resolve_enabled_host(
    host_id: str, loader: Callable[[], Sequence[SshHost]]
) -> tuple[SshHost | None, str]:
    hosts = [h for h in loader() if h.enabled]
    for host in hosts:
        if host.id == host_id:
            return host, ""
    available = ", ".join(h.id for h in hosts) if hosts else "(none)"
    return (
        None,
        f"SSH host {host_id!r} is not enabled or does not exist. Enabled hosts: {available}",
    )


def _resolve_local_path(raw: str, cwd: Path | None) -> str:
    candidate = Path(raw).expanduser()
    if candidate.is_absolute() or cwd is None:
        return str(candidate)
    return str(cwd / candidate)


def _resolve_remote_path(raw: str, default_cwd: str | None) -> str:
    if raw.startswith(("/", "~")) or not default_cwd:
        return raw
    return posixpath.join(default_cwd, raw)


def _int_timeout(raw: Any, default: int) -> int:
    if raw is None or isinstance(raw, bool):
        return default
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return default
    if val <= 0:
        return default
    return min(val, _MAX_TIMEOUT_S)


def build_ssh_tools(
    *,
    cwd: Path | None = None,
    max_output_bytes: int | None = None,
    host_loader: Callable[[], Sequence[SshHost]] | None = None,
) -> list[AgentTool]:
    """Build ``ssh_exec`` and ``ssh_transfer`` bound to ``host_loader``."""
    loader = host_loader if host_loader is not None else enabled_ssh_hosts
    output_cap = (
        max_output_bytes
        if max_output_bytes is not None and max_output_bytes > 0
        else _DEFAULT_MAX_OUTPUT_BYTES
    )

    async def execute_exec(
        tool_call_id: str, args: dict[str, Any], abort: Any, on_update: Any = None
    ) -> ToolResultAgent:
        del tool_call_id, on_update
        host_id = str(args.get("host") or "").strip()
        command = str(args.get("command") or "")
        if not host_id or not command.strip():
            return text_result("Both 'host' and 'command' are required.", is_error=True)
        host, err = _resolve_enabled_host(host_id, loader)
        if host is None:
            return text_result(err, is_error=True, host=host_id)
        raw_cwd = args.get("cwd")
        remote_cwd = (
            str(raw_cwd)
            if isinstance(raw_cwd, str) and raw_cwd.strip()
            else host.default_cwd
        )
        timeout_s = _int_timeout(args.get("timeout"), _DEFAULT_EXEC_TIMEOUT_S)
        res = await run_ssh_exec(
            host,
            command,
            cwd=remote_cwd,
            timeout_s=timeout_s,
            max_output_bytes=output_cap,
            abort=abort,
        )
        parts: list[str] = []
        if res.stdout:
            parts.append(res.stdout.rstrip("\n"))
        if res.stderr:
            err_text = res.stderr.rstrip("\n")
            parts.append(f"[stderr]\n{err_text}")
        if not parts:
            parts.append(f"(no output, exit code {res.exit_code})")
        text = "\n".join(parts)
        is_error = res.exit_code != 0 or res.timed_out or res.aborted
        return text_result(
            text,
            is_error=is_error,
            host=res.host_id,
            exit_code=res.exit_code,
            duration_ms=res.duration_ms,
            truncated=res.truncated,
            timed_out=res.timed_out,
            aborted=res.aborted,
        )

    async def execute_transfer(
        tool_call_id: str, args: dict[str, Any], abort: Any, on_update: Any = None
    ) -> ToolResultAgent:
        del tool_call_id, on_update
        host_id = str(args.get("host") or "").strip()
        direction_raw = str(args.get("direction") or "").strip()
        local_raw = str(args.get("local_path") or "").strip()
        remote_raw = str(args.get("remote_path") or "").strip()
        if direction_raw not in ("upload", "download"):
            return text_result(
                "'direction' must be 'upload' or 'download'.", is_error=True
            )
        direction: Literal["upload", "download"] = (
            "upload" if direction_raw == "upload" else "download"
        )
        if not host_id or not local_raw or not remote_raw:
            return text_result(
                "'host', 'local_path', and 'remote_path' are required.", is_error=True
            )
        host, err = _resolve_enabled_host(host_id, loader)
        if host is None:
            return text_result(err, is_error=True, host=host_id)
        local_path = _resolve_local_path(local_raw, cwd)
        remote_path = _resolve_remote_path(remote_raw, host.default_cwd)
        recursive = bool(args.get("recursive", False))
        timeout_s = _int_timeout(args.get("timeout"), _DEFAULT_TRANSFER_TIMEOUT_S)
        res = await run_ssh_transfer(
            host,
            direction=direction,
            local_path=local_path,
            remote_path=remote_path,
            recursive=recursive,
            timeout_s=timeout_s,
            abort=abort,
        )
        is_error = res.exit_code != 0
        summary = (
            f"{direction} {local_path} {'->' if direction == 'upload' else '<-'} "
            f"{host.id}:{remote_path} (exit {res.exit_code}, {res.duration_ms}ms)"
        )
        if res.stderr:
            summary = f"{summary}\n{res.stderr.rstrip()}"
        elif res.stdout:
            summary = f"{summary}\n{res.stdout.rstrip()}"
        return text_result(
            summary,
            is_error=is_error,
            host=res.host_id,
            direction=res.direction,
            local_path=res.local_path,
            remote_path=res.remote_path,
            exit_code=res.exit_code,
            duration_ms=res.duration_ms,
        )

    exec_tool = AgentTool(
        name="ssh_exec",
        description=tool_description("ssh_exec"),
        parameters={
            "type": "object",
            "properties": {
                "host": {
                    "type": "string",
                    "description": "Enabled SSH host id.",
                },
                "command": {
                    "type": "string",
                    "description": "Shell command to run on the remote host.",
                },
                "cwd": {
                    "type": "string",
                    "description": "Optional remote working directory (defaults to host default_cwd).",
                },
                "timeout": {
                    "type": "integer",
                    "description": "Timeout in seconds (default 60, max 600).",
                    "minimum": 1,
                    "maximum": _MAX_TIMEOUT_S,
                },
            },
            "required": ["host", "command"],
            "additionalProperties": False,
        },
        execute=execute_exec,
        approval="write",
    )

    transfer_tool = AgentTool(
        name="ssh_transfer",
        description=tool_description("ssh_transfer"),
        parameters={
            "type": "object",
            "properties": {
                "host": {
                    "type": "string",
                    "description": "Enabled SSH host id.",
                },
                "direction": {
                    "type": "string",
                    "enum": ["upload", "download"],
                    "description": "Transfer direction.",
                },
                "local_path": {
                    "type": "string",
                    "description": "Local file or directory path.",
                },
                "remote_path": {
                    "type": "string",
                    "description": "Remote file or directory path.",
                },
                "recursive": {
                    "type": "boolean",
                    "description": "Transfer directories recursively (scp -r).",
                },
                "timeout": {
                    "type": "integer",
                    "description": "Timeout in seconds (default 120, max 600).",
                    "minimum": 1,
                    "maximum": _MAX_TIMEOUT_S,
                },
            },
            "required": ["host", "direction", "local_path", "remote_path"],
            "additionalProperties": False,
        },
        execute=execute_transfer,
        approval="write",
    )

    return [exec_tool, transfer_tool]
