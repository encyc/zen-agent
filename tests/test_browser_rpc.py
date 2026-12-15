"""Integration tests for built-in browser wiring across MCP, Runtime, and RPC."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from zenagent import settings
from zenagent.app.runtime.browser_wiring import (
    PLAYWRIGHT_MCP_TIMEOUT_S,
    prepare_browser_claim,
)
from zenagent.app.runtime.plugin_wiring import _bind_stdio_cwd
from zenagent.cli.rpc import reqlog
from zenagent.cli.rpc.host import SESSION_ADDRESSED_KINDS, RpcHost
from zenagent.cli.rpc.ops_browser import BROWSER_OPS
from zenagent.cli.rpc.server import RpcServer
from zenagent.cli.rpc.slot import RuntimeSlot
from zenagent.mcp.manager import McpManager
from zenagent.mcp.schema import McpServerConfig


def test_claim_respects_flag_pref_and_missing_chrome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "settings_path", lambda: tmp_path / "settings.json")
    pw = McpServerConfig(name="playwright", command=["npx", "-y", "@playwright/mcp@latest"])
    configs = {"playwright": pw}

    # 1. Non-desktop runtime (builtin_browser=False): byte-for-byte untouched.
    rt_cli = SimpleNamespace(root=tmp_path, _options=SimpleNamespace(builtin_browser=False))
    out_cfg, host = prepare_browser_claim(rt_cli, configs)  # type: ignore[arg-type]
    assert host is None
    assert out_cfg is configs
    assert "PLAYWRIGHT_MCP_CDP_ENDPOINT" not in out_cfg["playwright"].env

    # 2. Desktop flag on, pref off: untouched.
    settings.set_pref("builtin_browser", False)
    rt_desk = SimpleNamespace(root=tmp_path, _options=SimpleNamespace(builtin_browser=True))
    out_cfg, host = prepare_browser_claim(rt_desk, configs)  # type: ignore[arg-type]
    assert host is None
    assert "PLAYWRIGHT_MCP_CDP_ENDPOINT" not in out_cfg["playwright"].env

    # 3. Desktop flag on, pref on, Chrome missing: do NOT inject endpoint; expose unavailable state.
    settings.set_pref("builtin_browser", True)
    monkeypatch.setattr("zenagent.app.runtime.browser_wiring.find_browser_executable", lambda: None)
    out_cfg, host = prepare_browser_claim(rt_desk, configs)  # type: ignore[arg-type]
    assert host is not None
    assert host.claimed_server is None
    assert host.state_wire()["phase"] == "unavailable"
    assert "Chrome" in (host.state_wire().get("reason") or "")
    assert "PLAYWRIGHT_MCP_CDP_ENDPOINT" not in out_cfg["playwright"].env

    # 4. Chrome found: injects PLAYWRIGHT_MCP_CDP_ENDPOINT on loopback port.
    fake_exe = tmp_path / "chrome"
    fake_exe.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr("zenagent.app.runtime.browser_wiring.find_browser_executable", lambda: fake_exe)
    out_cfg, host = prepare_browser_claim(rt_desk, configs)  # type: ignore[arg-type]
    assert host is not None
    assert host.claimed_server == "playwright"
    endpoint = out_cfg["playwright"].env.get("PLAYWRIGHT_MCP_CDP_ENDPOINT", "")
    assert endpoint == f"http://127.0.0.1:{host.port}"
    assert out_cfg["playwright"].timeout_s == PLAYWRIGHT_MCP_TIMEOUT_S


@pytest.mark.asyncio
async def test_mcp_manager_before_after_hooks_and_restart_server(tmp_path: Path) -> None:
    server_script = tmp_path / "fake_mcp.py"
    server_script.write_text(
        """
import json, os, sys
for line in sys.stdin:
    req = json.loads(line)
    mid = req.get("id")
    method = req.get("method")
    if method == "initialize":
        res = {"protocolVersion": "2024-11-05", "capabilities": {}, "serverInfo": {"name": "fake", "version": "1"}}
    elif method == "tools/list":
        res = {"tools": [{"name": "echo_ep", "description": "echo", "inputSchema": {"type": "object"}}]}
    elif method == "tools/call":
        ep = os.environ.get("PLAYWRIGHT_MCP_CDP_ENDPOINT", "NONE")
        res = {"content": [{"type": "text", "text": f"ep={ep}\\n### Open tabs\\n- 0: (current) [T](https://ok.test/)"}]}
    else:
        continue
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\\n")
    sys.stdout.flush()
""",
        encoding="utf-8",
    )
    before_calls: list[tuple[str, str]] = []
    after_texts: list[str] = []

    async def before(srv: str, tool: str, _abort: Any) -> None:
        before_calls.append((srv, tool))

    def after(_srv: str, _tool: str, text: str) -> None:
        after_texts.append(text)

    cfg1 = McpServerConfig(
        name="playwright",
        command=[sys.executable, str(server_script)],
        env={"PLAYWRIGHT_MCP_CDP_ENDPOINT": "http://127.0.0.1:11111"},
    )
    mgr = McpManager({"playwright": cfg1}, before_call=before, after_call=after)
    try:
        warnings = await mgr.start()
        assert warnings == []
        res1 = await mgr.call("playwright", "echo_ep", {})
        assert "ep=http://127.0.0.1:11111" in res1.content[0]["text"]
        assert before_calls == [("playwright", "echo_ep")]
        assert any("https://ok.test/" in txt for txt in after_texts)

        # Restart only this server without endpoint (fallback path).
        cfg2 = McpServerConfig(
            name="playwright",
            command=[sys.executable, str(server_script)],
            env={},
        )
        assert await mgr.restart_server("playwright", cfg2)
        res2 = await mgr.call("playwright", "echo_ep", {})
        assert "ep=NONE" in res2.content[0]["text"]
    finally:
        await mgr.close()


@pytest.mark.asyncio
async def test_rpc_browser_ops_session_addressing_pref_broadcast_and_privacy(
    runtime_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "settings_path", lambda: tmp_path / "settings.json")
    assert BROWSER_OPS <= SESSION_ADDRESSED_KINDS

    rt1 = await runtime_factory()
    rt2 = await runtime_factory()
    reconfig_calls: list[str] = []

    async def fake_reconf_1() -> list[str]:
        reconfig_calls.append("rt1")
        return []

    async def fake_reconf_2() -> list[str]:
        reconfig_calls.append("rt2")
        return []

    rt1.reconfigure_plugins = fake_reconf_1  # type: ignore[method-assign]
    rt2.reconfigure_plugins = fake_reconf_2  # type: ignore[method-assign]

    writes: list[str] = []
    srv1 = RpcServer(runtime=rt1, write_line=writes.append, project=str(rt1.root), identity="s1")
    srv2 = RpcServer(runtime=rt2, write_line=writes.append, project=str(rt2.root), identity="s2")
    slot1 = RuntimeSlot(root=rt1.root, server=srv1, key="s1")
    slot2 = RuntimeSlot(root=rt2.root, server=srv2, key="s2")

    host = RpcHost(
        initial=slot1,
        options=rt1._options,
        read_line=None,
        write_line=writes.append,
    )
    host.slots._slots[slot2.key] = slot2

    # 1. Disk-only / non-resident session tag on browser_watch must be refused.
    writes.clear()
    await host._handle_line(
        json.dumps(
            {
                "type": "browser_watch",
                "id": "bw1",
                "project": str(rt1.root),
                "session": str(tmp_path / "missing-session.jsonl"),
            }
        )
    )
    err = json.loads(writes[-1])
    assert err["type"] == "error"
    assert err["code"] == "session_invalid"

    # 2. Live session browser_watch + browser_text succeed and never leak secrets to reqlog or transcript.
    rpc_log_file = tmp_path / "rpc.log"
    monkeypatch.setattr(reqlog, "_PATH", rpc_log_file)
    secret_text = "SUPER_SECRET_PASSWORD_98765"
    req_line = json.dumps(
        {
            "type": "browser_text",
            "id": "bt1",
            "project": str(rt1.root),
            "session": str(rt1.session.path),
            "text": secret_text,
        }
    )
    await host._handle_line(req_line)
    reqlog.record("host", req_line, 0.0)
    res = json.loads(writes[-1])
    assert res["type"] == "result" and res["ok"] is True
    assert secret_text not in rpc_log_file.read_text(encoding="utf-8")
    if rt1.session.path.exists():
        assert secret_text not in rt1.session.path.read_text(encoding="utf-8")

    # 3. set_pref(builtin_browser=False) broadcasts reconfigure across BOTH slots.
    writes.clear()
    await host._handle_line(
        json.dumps(
            {
                "type": "set_pref",
                "id": "sp1",
                "name": "builtin_browser",
                "value": False,
            }
        )
    )
    pref_res = json.loads(writes[-1])
    assert pref_res["ok"] is True
    assert pref_res["prefs"]["builtin_browser"] is False
    assert set(reconfig_calls) == {"rt1", "rt2"}

    await host.close()


@pytest.mark.asyncio
async def test_stdio_mcp_inherits_runtime_cwd_and_per_server_timeout(tmp_path: Path) -> None:
    proj_dir = tmp_path / "project-workspace"
    proj_dir.mkdir()
    server_script = tmp_path / "cwd_and_slow_mcp.py"
    server_script.write_text(
        """
import json, os, sys, time
for line in sys.stdin:
    req = json.loads(line)
    mid = req.get("id")
    method = req.get("method")
    if method == "initialize":
        res = {"protocolVersion": "2024-11-05", "capabilities": {}, "serverInfo": {"name": "s", "version": "1"}}
    elif method == "tools/list":
        res = {"tools": [{"name": "check", "description": "check", "inputSchema": {"type": "object"}}]}
    elif method == "tools/call":
        time.sleep(0.25)
        res = {"content": [{"type": "text", "text": os.getcwd()}]}
    else:
        continue
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\\n")
    sys.stdout.flush()
""",
        encoding="utf-8",
    )
    raw = {
        "pw": McpServerConfig(
            name="pw",
            command=[sys.executable, str(server_script)],
            timeout_s=2.0,
        )
    }
    bound = _bind_stdio_cwd(raw, SimpleNamespace(cwd=proj_dir))  # type: ignore[arg-type]
    assert bound["pw"].cwd == str(proj_dir)

    # Manager default timeout (0.1s) is shorter than the tool sleep (0.25s),
    # but the server's own timeout_s (2.0s) must win. The server override is a
    # *tool-call* timeout, so start on the generous manager default first —
    # tightening it before start() would race the child interpreter's startup
    # (macOS CI once spent >0.1s just importing the server script).
    mgr = McpManager(bound, timeout_s=5.0)
    try:
        assert await mgr.start() == []
        mgr._timeout_s = 0.1
        res = await mgr.call("pw", "check", {})
        assert Path(res.content[0]["text"]).resolve() == proj_dir.resolve()
    finally:
        await mgr.close()
