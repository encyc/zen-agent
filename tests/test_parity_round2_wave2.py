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
    runtime.reconfigure_plugins = AsyncMock(return_value=None)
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

    # 2. /mcp disable g_srv writes project disabled set and reconfigures plugins
    runtime.refresh_mcp.reset_mock()
    runtime.reconfigure_plugins.reset_mock()
    res = await run_mcp_command(services, "disable g_srv")
    assert "disabled" in res.message.lower()
    runtime.reconfigure_plugins.assert_awaited_once()
    assert "g_srv" in load_project_disabled(cwd=proj)

    # 3. /mcp enable g_srv re-enables it; unknown name returns error without mutating
    runtime.reconfigure_plugins.reset_mock()
    res = await run_mcp_command(services, "enable g_srv")
    assert "enabled" in res.message.lower()
    assert "g_srv" not in load_project_disabled(cwd=proj)
    runtime.reconfigure_plugins.assert_awaited_once()

    res_unknown = await run_mcp_command(services, "enable nonexistent")
    assert "unknown" in res_unknown.message.lower()

    # 4. /mcp enable p_srv (untrusted) does NOT add it to trust list and warns user
    res_untrusted = await run_mcp_command(services, "enable p_srv")
    assert "p_srv" in untrusted_project_servers(cwd=proj)
    assert "untrusted" in res_untrusted.message.lower()

    # 5. /mcp scope g_srv project moves layer
    runtime.reconfigure_plugins.reset_mock()
    res_scope = await run_mcp_command(services, "scope g_srv project")
    assert "project" in res_scope.message.lower()
    runtime.reconfigure_plugins.assert_awaited_once()

    # 6. /mcp trust p_srv trusts it and reconfigures plugins
    runtime.reconfigure_plugins.reset_mock()
    res_trust = await run_mcp_command(services, "trust p_srv")
    assert "trusted" in res_trust.message.lower()
    assert "p_srv" not in untrusted_project_servers(cwd=proj)
    runtime.reconfigure_plugins.assert_awaited_once()

    # 7. /mcp retry refreshes MCP with force=True
    runtime.refresh_mcp.reset_mock()
    res_retry = await run_mcp_command(services, "retry")
    runtime.refresh_mcp.assert_awaited_once_with(force=True)
    assert res_retry.message


def test_cli_zen_mcp_project_enable_disable_and_scope(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from zenagent.cli.main import main as cli_main
    from zenagent.mcp.config import (
        layer_path,
        load_project_disabled,
        untrusted_project_servers,
    )

    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.chdir(proj)

    global_cfg = layer_path("global")
    global_cfg.parent.mkdir(parents=True, exist_ok=True)
    global_cfg.write_text(
        json.dumps({"servers": {"g_cli": {"command": ["echo", "g"]}}}),
        encoding="utf-8",
    )
    proj_cfg = layer_path("project", cwd=proj)
    proj_cfg.parent.mkdir(parents=True, exist_ok=True)
    proj_cfg.write_text(
        json.dumps({"servers": {"p_cli": {"command": ["echo", "p"]}}}),
        encoding="utf-8",
    )

    # 1. zen mcp list
    assert cli_main(["mcp", "list"]) == 0
    out = capsys.readouterr().out
    assert "g_cli" in out
    assert "p_cli" in out

    # 2. zen mcp disable g_cli / enable g_cli
    assert cli_main(["mcp", "disable", "g_cli"]) == 0
    assert "g_cli" in load_project_disabled(cwd=proj)
    assert cli_main(["mcp", "enable", "g_cli"]) == 0
    assert "g_cli" not in load_project_disabled(cwd=proj)

    # 3. unknown server exits 2
    assert cli_main(["mcp", "enable", "nonexistent_srv"]) == 2

    # 4. zen mcp scope g_cli project / invalid layer exits 2
    assert cli_main(["mcp", "scope", "g_cli", "project"]) == 0
    assert cli_main(["mcp", "scope", "g_cli", "bogus"]) == 2

    # 5. enable untrusted p_cli does not auto-trust and warns; trust nonexistent exits 2
    assert cli_main(["mcp", "enable", "p_cli"]) == 0
    enable_out = capsys.readouterr().out
    assert "untrusted" in enable_out.lower()
    assert "p_cli" in untrusted_project_servers(cwd=proj)
    assert cli_main(["mcp", "trust", "nonexistent_proj_srv"]) == 2


def _rec(
    *,
    timestamp_ms: int,
    provider: str,
    model: str,
    input: int,
    output: int,
    cost_total: float,
):
    from zenagent.usage_hook import UsageRecord

    return UsageRecord(
        timestamp_ms=timestamp_ms,
        provider=provider,
        model=model,
        input=input,
        output=output,
        cache_read=0,
        cache_write=0,
        reasoning=0,
        cost_input=0.0,
        cost_output=0.0,
        cost_cache_read=0.0,
        cost_cache_write=0.0,
        cost_total=cost_total,
        stop_reason="stop",
        session_id=None,
        source="live",
    )


def test_ledger_summarize_window_filters_by_days_and_keeps_cost(tmp_path: Path) -> None:
    import time

    from zenagent.usage_ledger import JsonlUsageLedger

    ledger = JsonlUsageLedger(tmp_path / "usage")
    now_ms = int(time.time() * 1000)
    recent_ms = now_ms - 2 * 86400 * 1000
    old_ms = now_ms - 45 * 86400 * 1000

    ledger.record(
        _rec(
            timestamp_ms=recent_ms,
            provider="p1",
            model="m_recent",
            input=100,
            output=50,
            cost_total=0.12,
        )
    )
    ledger.record(
        _rec(
            timestamp_ms=old_ms,
            provider="p2",
            model="m_old",
            input=900,
            output=100,
            cost_total=9.99,
        )
    )

    win = ledger.summarize_window(days=7)
    assert win["calls"] == 1
    assert win["total_tokens"] == 150
    assert win["total_cost"] == 0.12
    assert "m_recent" in win["models"]
    assert "m_old" not in win["models"]

    # Desktop summarize() contract remains full-history
    legacy = ledger.summarize(days=7)
    assert legacy["overview"]["total_tokens"] == 1150


def test_cli_usage_days_flag_and_backward_compat_json(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    import time

    from zenagent.cli.main import main as cli_main
    from zenagent.usage_ledger import JsonlUsageLedger

    usage_dir = tmp_path / "usage_cli"
    monkeypatch.setenv("ZENAGENT_USAGE_DIR", str(usage_dir))
    ledger = JsonlUsageLedger(usage_dir)
    now_ms = int(time.time() * 1000)
    ledger.record(
        _rec(
            timestamp_ms=now_ms - 86400 * 1000,
            provider="p",
            model="m_day",
            input=20,
            output=10,
            cost_total=0.05,
        )
    )
    ledger.record(
        _rec(
            timestamp_ms=now_ms - 40 * 86400 * 1000,
            provider="p",
            model="m_stale",
            input=500,
            output=500,
            cost_total=5.0,
        )
    )

    assert cli_main(["usage", "--days", "7", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "sessions" in payload
    assert payload["total_tokens"] == 30
    assert "m_day" in payload["models"]
    assert "m_stale" not in payload["models"]


async def test_slash_usage_includes_ledger_summary(
    tmp_path: Path, monkeypatch
) -> None:
    import time

    from zenagent.app.commands.registry import build_default_commands
    from zenagent.usage_ledger import JsonlUsageLedger

    usage_dir = tmp_path / "usage_slash"
    monkeypatch.setenv("ZENAGENT_USAGE_DIR", str(usage_dir))
    ledger = JsonlUsageLedger(usage_dir)
    ledger.record(
        _rec(
            timestamp_ms=int(time.time() * 1000) - 3600 * 1000,
            provider="p",
            model="m_slash",
            input=40,
            output=10,
            cost_total=0.02,
        )
    )

    services, _ = _make_services(tmp_path)
    services.chat.status.input_tokens = 10
    services.chat.status.output_tokens = 5
    services.chat.status.cache_read = 0
    services.chat.status.cost = 0.001

    reg = build_default_commands(services)
    res = await reg.dispatch("usage", "7")
    assert res.screen == "usage-dashboard"
    assert "m_slash" in res.message or "50" in res.message


async def test_slash_ssh_list_show_test_and_write_guidance(
    tmp_path: Path, monkeypatch
) -> None:
    from zenagent.app.commands.registry import build_default_commands
    from zenagent.app.commands.ssh import run_ssh_command
    from zenagent.ssh.runner import SshTestResult
    from zenagent.ssh.store import SshHost, upsert_ssh_host

    key_file = tmp_path / "id_ed25519"
    key_file.write_text("SECRET-PRIVATE-KEY-CONTENT", encoding="utf-8")
    upsert_ssh_host(
        SshHost(
            id="prod",
            label="prod",
            hostname="10.0.0.10",
            user="deploy",
            port=2222,
            identity_file=str(key_file),
            enabled=True,
        )
    )

    # 1. /ssh and /ssh list show "prod" and never leak key file contents
    res = await run_ssh_command("")
    assert "prod" in res.message
    assert "SECRET-PRIVATE-KEY-CONTENT" not in res.message

    # 2. /ssh show prod displays host/port/user/identity_file path/enabled
    res_show = await run_ssh_command("show prod")
    assert "10.0.0.10" in res_show.message
    assert "2222" in res_show.message
    assert "deploy" in res_show.message
    assert str(key_file) in res_show.message
    assert "SECRET-PRIVATE-KEY-CONTENT" not in res_show.message

    # 3. /ssh test prod calls test_ssh_host and prints status + latency
    async def fake_test(host):
        return SshTestResult(ok=True, latency_ms=42, message="connected", error_kind=None)

    monkeypatch.setattr("zenagent.app.commands.ssh.test_ssh_host", fake_test)
    res_test = await run_ssh_command("test prod")
    assert "ok" in res_test.message.lower() or "connected" in res_test.message.lower()
    assert "42" in res_test.message

    # 4. /ssh add foo returns guidance pointing to `zen ssh` or Desktop
    res_add = await run_ssh_command("add foo")
    assert "zen ssh" in res_add.message.lower()

    # 5. /ssh show missing returns unknown host message
    res_missing = await run_ssh_command("show missing")
    assert "unknown" in res_missing.message.lower()

    # 6. Registered in default CommandRegistry
    services, _ = _make_services(tmp_path)
    reg = build_default_commands(services)
    assert reg.get("ssh") is not None

    # 7. ssh_config alias host & port=None never print ':None'
    upsert_ssh_host(
        SshHost(
            id="cfg-alias",
            label="cfg-alias",
            source="ssh_config",
            ssh_alias="bastion",
            hostname="bastion.internal",
            port=None,
            enabled=True,
        )
    )
    upsert_ssh_host(
        SshHost(
            id="no-port",
            label="no-port",
            hostname="10.0.0.20",
            user="ubuntu",
            port=None,
            enabled=True,
        )
    )
    res_alias = await run_ssh_command("show cfg-alias")
    assert "bastion" in res_alias.message
    assert ":None" not in res_alias.message
    res_noport = await run_ssh_command("show no-port")
    assert "ubuntu@10.0.0.20" in res_noport.message
    assert ":None" not in res_noport.message


def test_tui_open_usage_dashboard_uses_ledger(tmp_path: Path, monkeypatch) -> None:
    import time

    from zenagent.cli.tui.screens.pickers import open_usage_dashboard
    from zenagent.usage_ledger import JsonlUsageLedger

    usage_dir = tmp_path / "tui_usage"
    monkeypatch.setenv("ZENAGENT_USAGE_DIR", str(usage_dir))
    ledger = JsonlUsageLedger(usage_dir)
    ledger.record(
        _rec(
            timestamp_ms=int(time.time() * 1000) - 3600 * 1000,
            provider="p",
            model="m_tui_ledger",
            input=80,
            output=20,
            cost_total=0.04,
        )
    )

    app = MagicMock()
    app.chat.status.input_tokens = 1
    app.chat.status.output_tokens = 1
    app.chat.status.cache_read = 0
    app.chat.status.cost = 0.0
    app.chat.status.context_used = 10
    app.chat.status.context_window = 100
    app.chat.status.subagent_cost = 0.0
    app.chat.status.subagent_tokens = 0
    opened = []
    app.open_menu.side_effect = lambda kind, factory, cb: opened.append(factory())

    open_usage_dashboard(app)
    assert len(opened) == 1
    text = "\n".join(opened[0].lines)
    assert "m_tui_ledger" in text


async def test_slash_mcp_lists_builtin_when_mcp_none_and_no_servers(tmp_path: Path) -> None:
    services, runtime = _make_services(tmp_path)
    runtime.mcp = None
    res_bare = await run_mcp_command(services, "")
    assert "no MCP servers configured" in res_bare.message
    res_list = await run_mcp_command(services, "list")
    assert "compute-use" in res_list.message


def test_usage_since_nd_and_invalid_days(tmp_path: Path, monkeypatch, capsys) -> None:
    import time

    import pytest

    from zenagent.cli.main import main as cli_main
    from zenagent.usage_ledger import JsonlUsageLedger

    usage_dir = tmp_path / "usage_nd"
    monkeypatch.setenv("ZENAGENT_USAGE_DIR", str(usage_dir))
    ledger = JsonlUsageLedger(usage_dir)
    ledger.record(
        _rec(
            timestamp_ms=int(time.time() * 1000) - 2 * 86400 * 1000,
            provider="p",
            model="m_7d",
            input=10,
            output=5,
            cost_total=0.01,
        )
    )
    assert cli_main(["usage", "--since", "7d", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "m_7d" in payload["models"]

    with pytest.raises(ValueError):
        ledger.summarize_window(days=0)
