"""Tests for ``AgentProfile.mcp_servers_allow`` filtering during MCP assembly."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from zenagent.app.runtime import plugin_wiring
from zenagent.app.runtime.agent_profile import AgentProfile
from zenagent.app.runtime.types import RuntimeOptions
from zenagent.mcp.manager import McpManager
from zenagent.mcp.schema import McpServerConfig


def _cfg(name: str) -> McpServerConfig:
    return McpServerConfig(name=name, command=["echo", name])


def _fake_runtime(
    tmp_path: Path,
    *,
    mcp_servers_allow: tuple[str, ...] | None = None,
    mcp: bool = True,
) -> SimpleNamespace:
    started: list[McpManager] = []
    notes: list[str] = []
    runtime = SimpleNamespace(
        root=tmp_path,
        cwd=tmp_path,
        profile=AgentProfile(mcp=mcp, mcp_servers_allow=mcp_servers_allow),
        user_config=SimpleNamespace(policy_mcp_strict=False, extensions=[]),
        mcp=None,
        agent=None,
        _options=RuntimeOptions(),
        plugin_statuses={},
        _plugin_skill_roots=[],
        _plugin_extension_files=[],
        extension_files=[],
        _started_managers=started,
        _notes=notes,
        begin_mcp_start=lambda manager: started.append(manager),
        _note=lambda msg: notes.append(msg),
        rediscover=lambda: None,
    )
    return runtime


def test_agent_profile_mcp_servers_allow_defaults_and_values():
    default = AgentProfile()
    assert default.mcp is True
    assert default.mcp_servers_allow is None

    restricted = AgentProfile(mcp_servers_allow=("prometheus", "zen.feishu"))
    assert restricted.mcp_servers_allow == ("prometheus", "zen.feishu")

    empty = AgentProfile(mcp_servers_allow=())
    assert empty.mcp_servers_allow == ()


@pytest.mark.asyncio
async def test_mcp_manager_allowed_servers_filter():
    configs = {"alpha": _cfg("alpha"), "beta": _cfg("beta"), "gamma": _cfg("gamma")}

    all_mgr = McpManager(configs)
    assert all_mgr.names == ["alpha", "beta", "gamma"]

    filtered_mgr = McpManager(configs, allowed_servers=("alpha", "gamma"))
    assert filtered_mgr.names == ["alpha", "gamma"]

    empty_mgr = McpManager(configs, allowed_servers=())
    assert empty_mgr.names == []
    assert await empty_mgr.start() == []


@pytest.mark.asyncio
async def test_start_mcp_none_allow_keeps_all_servers(tmp_path: Path):
    runtime = _fake_runtime(tmp_path, mcp_servers_allow=None)
    configs = {"alpha": _cfg("alpha"), "beta": _cfg("beta")}

    manager = await plugin_wiring.start_mcp(
        configs, retry_interval_s=30.0, runtime=runtime
    )

    assert manager is not None
    assert manager.names == ["alpha", "beta"]
    assert runtime._started_managers == [manager]


@pytest.mark.asyncio
async def test_start_mcp_allowlist_filters_servers_by_name(tmp_path: Path):
    runtime = _fake_runtime(tmp_path, mcp_servers_allow=("beta",))
    configs = {"alpha": _cfg("alpha"), "beta": _cfg("beta"), "gamma": _cfg("gamma")}

    manager = await plugin_wiring.start_mcp(
        configs, retry_interval_s=30.0, runtime=runtime
    )

    assert manager is not None
    assert manager.names == ["beta"]
    assert runtime._started_managers == [manager]


@pytest.mark.asyncio
async def test_start_mcp_empty_tuple_mounts_no_servers(tmp_path: Path):
    runtime = _fake_runtime(tmp_path, mcp_servers_allow=())
    configs = {"alpha": _cfg("alpha"), "beta": _cfg("beta")}

    manager = await plugin_wiring.start_mcp(
        configs, retry_interval_s=30.0, runtime=runtime
    )

    assert manager is None
    assert runtime._started_managers == []


def test_load_runtime_mcp_applies_profile_allowlist_before_trust_gate(
    tmp_path: Path, monkeypatch
):
    configs = {"allowed_srv": _cfg("allowed_srv"), "blocked_srv": _cfg("blocked_srv")}
    seen_by_trust: list[list[str]] = []

    monkeypatch.setattr(plugin_wiring, "load_mcp_config", lambda *_a, **_kw: dict(configs))

    def fake_withhold(cfgs, *, cwd):
        seen_by_trust.append(sorted(cfgs))
        return cfgs, []

    monkeypatch.setattr(
        plugin_wiring, "withhold_untrusted_project_servers", fake_withhold
    )

    runtime = _fake_runtime(tmp_path, mcp_servers_allow=("allowed_srv",))
    loaded = plugin_wiring._load_runtime_mcp(runtime, RuntimeOptions())

    assert list(loaded) == ["allowed_srv"]
    assert seen_by_trust == [["allowed_srv"]]
    assert runtime._notes == []


def test_load_runtime_mcp_intersects_options_and_profile_allowlist(
    tmp_path: Path, monkeypatch
):
    configs = {"a": _cfg("a"), "b": _cfg("b"), "c": _cfg("c")}
    monkeypatch.setattr(plugin_wiring, "load_mcp_config", lambda *_a, **_kw: dict(configs))
    monkeypatch.setattr(
        plugin_wiring,
        "withhold_untrusted_project_servers",
        lambda cfgs, *, cwd: (cfgs, []),
    )

    runtime = _fake_runtime(tmp_path, mcp_servers_allow=("a", "b"))
    loaded = plugin_wiring._load_runtime_mcp(
        runtime, RuntimeOptions(mcp_servers=["b", "c"])
    )

    assert list(loaded) == ["b"]


@pytest.mark.asyncio
async def test_start_plugins_filters_plugin_and_user_mcp_servers(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(
        plugin_wiring,
        "_load_runtime_mcp",
        lambda _rt, _opt: {"user_srv": _cfg("user_srv")},
    )
    monkeypatch.setattr(
        plugin_wiring,
        "assemble_plugins",
        lambda *, user_configs=None: plugin_wiring.PluginAssembly(
            configs={"plugin_srv": _cfg("plugin_srv"), **(user_configs or {})},
            skill_roots=[],
            extension_files=[],
            statuses={"demo": "ready"},
            warnings=[],
        ),
    )

    runtime = _fake_runtime(tmp_path, mcp_servers_allow=("plugin_srv",))
    await plugin_wiring.start_plugins(runtime, RuntimeOptions())
    assert runtime.mcp is not None
    assert runtime.mcp.names == ["plugin_srv"]

    runtime_none = _fake_runtime(tmp_path, mcp_servers_allow=())
    await plugin_wiring.start_plugins(runtime_none, RuntimeOptions())
    assert runtime_none.mcp is None
