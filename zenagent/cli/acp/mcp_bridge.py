"""Session-scoped ACP ``mcpServers`` negotiation (stdio + Streamable HTTP).

ACP clients pass ``mcpServers`` in ``session/new`` and ``session/load``. We
support ``stdio`` and Streamable ``http`` (``mcpCapabilities: {"http": true,
"sse": false}``), warn and skip legacy ``sse`` entries, honour ``--no-mcp``,
and keep servers strictly scoped to the current session without writing to
global ``~/.zenagent/mcp.json``.
"""

from __future__ import annotations

import sys

from zenagent.app.runtime.plugin_wiring import start_mcp
from zenagent.mcp.schema import McpServerConfig

__all__ = ["attach_session_mcp", "parse_acp_mcp_servers"]


def _parse_kv(raw: object) -> dict[str, str]:
    if isinstance(raw, dict):
        return {
            str(k): str(v)
            for k, v in raw.items()
            if isinstance(k, str) and isinstance(v, str)
        }
    if isinstance(raw, list):
        out: dict[str, str] = {}
        for item in raw:
            if isinstance(item, dict):
                name = item.get("name")
                value = item.get("value")
                if isinstance(name, str) and isinstance(value, str):
                    out[name] = value
        return out
    return {}


def parse_acp_mcp_servers(raw: object) -> tuple[dict[str, McpServerConfig], list[str]]:
    """Parse ACP ``mcpServers`` list into ``McpServerConfig`` map + warnings."""
    if not isinstance(raw, list) or not raw:
        return {}, []
    configs: dict[str, McpServerConfig] = {}
    warnings: list[str] = []
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            warnings.append(f"mcpServers[{index}]: expected object, skipped")
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            warnings.append(f"mcpServers[{index}]: missing server name, skipped")
            continue
        name = name.strip()
        kind = entry.get("type")
        if kind == "sse":
            warnings.append(
                f"mcp server {name!r}: legacy 'sse' transport is not supported "
                "(use Streamable 'http' or 'stdio'); skipped"
            )
            continue
        if kind == "http" or ("url" in entry and "command" not in entry):
            url = entry.get("url")
            if not isinstance(url, str) or not url.strip():
                warnings.append(f"mcp server {name!r}: missing 'url', skipped")
                continue
            configs[name] = McpServerConfig(
                name=name,
                url=url.strip(),
                headers=_parse_kv(entry.get("headers")),
            )
            continue
        command = entry.get("command")
        if isinstance(command, str) and command.strip():
            raw_args = entry.get("args") or []
            args = [str(a) for a in raw_args] if isinstance(raw_args, list) else []
            configs[name] = McpServerConfig(
                name=name,
                command=[command.strip(), *args],
                env=_parse_kv(entry.get("env")),
            )
            continue
        if isinstance(command, list) and all(isinstance(part, str) for part in command):
            configs[name] = McpServerConfig(
                name=name,
                command=list(command),
                env=_parse_kv(entry.get("env")),
            )
            continue
        warnings.append(f"mcp server {name!r}: unsupported transport spec, skipped")
    return configs, warnings


async def attach_session_mcp(runtime, raw_servers: object) -> list[str]:
    """Merge ACP ``mcpServers`` into ``runtime.mcp`` for this session only."""
    if not getattr(runtime.profile, "mcp", True):
        return []
    session_configs, warnings = parse_acp_mcp_servers(raw_servers)
    for warning in warnings:
        print(f"zenagent acp: {warning}", file=sys.stderr)
    if not session_configs:
        return warnings

    existing: dict[str, McpServerConfig] = {}
    old_manager = getattr(runtime, "mcp", None)
    if old_manager is not None:
        for name, server in getattr(old_manager, "_servers", {}).items():
            existing[name] = server.config
    merged = {**existing, **session_configs}
    retry = getattr(getattr(runtime, "_options", None), "mcp_retry_interval_s", 10.0)
    runtime.mcp = await start_mcp(merged, retry_interval_s=retry, runtime=runtime)
    if old_manager is not None:
        await old_manager.close()
    return warnings
