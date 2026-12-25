"""Round 2 Wave 2 parity tests: MCP, Usage Ledger, /ssh, and TUI Router."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from zenagent.app.commands.mcp import run_mcp_command


def _make_services(root: Path, *, streaming: bool = False):
    runtime = MagicMock()
    runtime.root = root
    runtime.cwd = root
    runtime.agent.is_streaming = streaming
    runtime.mcp = MagicMock()
    runtime.mcp.connected_names = ["g_srv"]
    runtime.mcp.status.return_value = ()
    runtime.refresh_mcp = AsyncMock(return_value=None)
    services = MagicMock()
    services.runtime = runtime
    return services, runtime


async def test_slash_mcp_lists_layers_and_toggles_project_enabled(
    tmp_path: Path,
) -> None:
    from zenagent.mcp.config import (
        layer_path,
        load_project_disabled,
        untrusted_project_servers,
    )

    proj = tmp_path / "proj"
    proj.mkdir()

    # Global MCP server
    global_cfg = layer_path("global")
    global_cfg.parent.mkdir(parents=True, exist_ok=True)
    global_cfg.write_text(
        json.dumps({"servers": {"g_srv": {"command": ["echo", "g"]}}}),
        encoding="utf-8",
    )

    # Project MCP server (untrusted by default)
    proj_cfg = layer_path("project", cwd=proj)
    proj_cfg.parent.mkdir(parents=True, exist_ok=True)
    proj_cfg.write_text(
        json.dumps({"servers": {"p_srv": {"command": ["echo", "p"]}}}),
        encoding="utf-8",
    )

    services, runtime = _make_services(proj)

    # 1. Bare /mcp lists global, project (untrusted), and builtin rows
    res = await run_mcp_command(services, "")
    assert "g_srv" in res.message
    assert "p_srv" in res.message
    assert "untrusted" in res.message.lower()

    # 2. /mcp disable g_srv writes project disabled set and refreshes MCP
    runtime.refresh_mcp.reset_mock()
    res = await run_mcp_command(services, "disable g_srv")
    assert "disabled" in res.message.lower()
    runtime.refresh_mcp.assert_awaited_once()
    assert "g_srv" in load_project_disabled(cwd=proj)

    # 3. /mcp enable g_srv re-enables it; unknown name returns error without mutating
    runtime.refresh_mcp.reset_mock()
    res = await run_mcp_command(services, "enable g_srv")
    assert "enabled" in res.message.lower()
    assert "g_srv" not in load_project_disabled(cwd=proj)
    runtime.refresh_mcp.assert_awaited_once()

    res_unknown = await run_mcp_command(services, "enable nonexistent")
    assert "unknown" in res_unknown.message.lower()

    # 4. /mcp enable p_srv (untrusted) does NOT add it to trust list
    await run_mcp_command(services, "enable p_srv")
    assert "p_srv" in untrusted_project_servers(cwd=proj)

    # 5. /mcp scope g_srv project moves layer
    runtime.refresh_mcp.reset_mock()
    res_scope = await run_mcp_command(services, "scope g_srv project")
    assert "project" in res_scope.message.lower()
    runtime.refresh_mcp.assert_awaited_once()

    # 6. /mcp trust p_srv trusts it and refreshes MCP
    runtime.refresh_mcp.reset_mock()
    res_trust = await run_mcp_command(services, "trust p_srv")
    assert "trusted" in res_trust.message.lower()
    assert "p_srv" not in untrusted_project_servers(cwd=proj)
    runtime.refresh_mcp.assert_awaited_once()

    # 7. /mcp retry refreshes MCP
    runtime.refresh_mcp.reset_mock()
    res_retry = await run_mcp_command(services, "retry")
    runtime.refresh_mcp.assert_awaited_once()
    assert res_retry.message
