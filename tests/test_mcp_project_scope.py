"""Per-project MCP enable/disable state and moving a definition between layers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from zenagent.mcp.schema import McpServerConfig


@pytest.fixture()
def layers(tmp_path, monkeypatch):
    """Global layer, project layer and machine-local project state in tmp_path."""
    home = tmp_path / "home"
    root = tmp_path / "proj"
    state = tmp_path / "state"
    (root / ".git").mkdir(parents=True)
    global_path = home / "mcp.json"
    project_path = root / ".zenagent" / "mcp.json"
    monkeypatch.setattr("zenagent.mcp.config.config_path", lambda: global_path)
    monkeypatch.setattr(
        "zenagent.mcp.config.project_dir", lambda cwd=None, root=None: state
    )
    monkeypatch.setattr(
        "zenagent.project.project_mcp_path", lambda cwd=None: project_path
    )
    return {"root": root, "state": state, "global": global_path, "project": project_path}


def _write(path: Path, servers: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"servers": servers}), encoding="utf-8")


def test_missing_state_file_means_nothing_disabled(layers):
    from zenagent.mcp.config import load_project_disabled

    assert load_project_disabled(layers["root"]) == set()


@pytest.mark.parametrize(
    "payload",
    ["not json at all", "[]", '{"disabled": "alpha"}', '{"disabled": [1, 2]}', "{}"],
)
def test_corrupt_state_file_reads_as_empty(layers, payload):
    from zenagent.mcp.config import load_project_disabled, project_state_path

    path = project_state_path(layers["root"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(payload, encoding="utf-8")
    assert load_project_disabled(layers["root"]) == set()


def test_set_project_enabled_round_trip_and_permissions(layers):
    from zenagent.mcp.config import (
        load_project_disabled,
        project_state_path,
        set_project_enabled,
    )

    set_project_enabled("alpha", False, layers["root"])
    path = project_state_path(layers["root"])
    assert json.loads(path.read_text()) == {"disabled": ["alpha"]}
    assert path.stat().st_mode & 0o777 == 0o600
    assert load_project_disabled(layers["root"]) == {"alpha"}

    set_project_enabled("alpha", True, layers["root"])
    assert load_project_disabled(layers["root"]) == set()


def test_filter_disabled_drops_only_disabled_and_does_not_mutate_input(layers):
    from zenagent.mcp.config import filter_disabled, set_project_enabled

    cfgs = {"alpha": McpServerConfig(name="alpha", command=["a"]), "beta": McpServerConfig(name="beta", command=["b"])}
    set_project_enabled("alpha", False, layers["root"])
    kept = filter_disabled(cfgs, layers["root"])
    assert set(kept) == {"beta"}
    assert set(cfgs) == {"alpha", "beta"}


def test_move_from_global_to_project_writes_definition_and_trust(layers):
    from zenagent.mcp.config import load_trusted, move_mcp_server

    _write(layers["global"], {"remote": {"url": "https://example.test/mcp", "headers": {"X": "1"}}})
    move_mcp_server("remote", "project", layers["root"])
    assert json.loads(layers["project"].read_text())["servers"]["remote"] == {
        "url": "https://example.test/mcp",
        "headers": {"X": "1"},
    }
    assert "remote" not in json.loads(layers["global"].read_text())["servers"]
    assert "remote" in load_trusted(cwd=layers["root"])


def test_move_from_project_to_global_removes_project_entry(layers):
    from zenagent.mcp.config import move_mcp_server

    _write(layers["project"], {"local": {"command": ["local-server"]}})
    _write(layers["global"], {"other": {"command": ["other"]}})
    move_mcp_server("local", "global", layers["root"])
    assert json.loads(layers["global"].read_text())["servers"]["local"] == {
        "command": ["local-server"]
    }
    assert "local" not in json.loads(layers["project"].read_text())["servers"]
    assert "other" in json.loads(layers["global"].read_text())["servers"]


def test_move_of_a_project_override_replaces_the_global_definition(layers):
    from zenagent.mcp.config import move_mcp_server

    _write(layers["global"], {"shared": {"command": ["global-shared"]}})
    _write(layers["project"], {"shared": {"command": ["project-shared"]}})
    move_mcp_server("shared", "global", layers["root"])
    assert json.loads(layers["global"].read_text())["servers"]["shared"] == {
        "command": ["project-shared"]
    }
    assert "shared" not in json.loads(layers["project"].read_text())["servers"]


def test_move_unknown_server_raises(layers):
    from zenagent.mcp.config import move_mcp_server

    with pytest.raises(ValueError, match="nope"):
        move_mcp_server("nope", "project", layers["root"])


def _runtime(layers):
    from types import SimpleNamespace

    from zenagent.app.runtime.agent_profile import AgentProfile

    return SimpleNamespace(root=layers["root"], profile=AgentProfile(mcp=True))


def test_runtime_mcp_drops_disabled_servers(layers, monkeypatch):
    from zenagent.app.runtime import plugin_wiring
    from zenagent.app.runtime.types import RuntimeOptions
    from zenagent.mcp.config import set_project_enabled

    monkeypatch.setattr(
        plugin_wiring,
        "load_mcp_config",
        lambda path=None, *, cwd=None: {
            "alpha": McpServerConfig(name="alpha", command=["a"]),
            "beta": McpServerConfig(name="beta", command=["b"]),
        },
    )
    monkeypatch.setattr(
        plugin_wiring,
        "withhold_untrusted_project_servers",
        lambda cfgs, cwd=None: (cfgs, []),
    )
    set_project_enabled("alpha", False, layers["root"])
    got = plugin_wiring._load_runtime_mcp(_runtime(layers), RuntimeOptions())
    assert set(got) == {"beta"}


def test_explicit_mcp_file_ignores_project_disabled(layers, monkeypatch):
    from zenagent.app.runtime import plugin_wiring
    from zenagent.app.runtime.types import RuntimeOptions
    from zenagent.mcp.config import set_project_enabled

    monkeypatch.setattr(
        plugin_wiring,
        "load_mcp_config",
        lambda path=None, *, cwd=None: {
            "alpha": McpServerConfig(name="alpha", command=["a"]),
            "beta": McpServerConfig(name="beta", command=["b"]),
        },
    )
    set_project_enabled("alpha", False, layers["root"])
    got = plugin_wiring._load_runtime_mcp(
        _runtime(layers), RuntimeOptions(mcp_file=layers["root"] / "explicit.json")
    )
    assert set(got) == {"alpha", "beta"}
