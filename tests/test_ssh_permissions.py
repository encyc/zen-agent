from __future__ import annotations

from pathlib import Path

import pytest

from zenagent.app.permissions import PermissionGate, tool_target
from zenagent.app.safety import GuardPolicy
from zenagent.ssh.store import SshHost, upsert_ssh_host


def test_ssh_tool_targets_exact_command_and_direction():
    assert (
        tool_target("ssh_exec", {"host": "lingqiai", "command": "docker ps"})
        == "ssh_exec:lingqiai:docker ps"
    )
    assert (
        tool_target("ssh_transfer", {"host": "lingqiai", "direction": "upload"})
        == "ssh_transfer:lingqiai:upload"
    )


def test_ssh_exec_catastrophic_always_refused_even_on_auto_host(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    upsert_ssh_host(
        SshHost(
            id="lingqiai",
            source="ssh_config",
            ssh_alias="lingqiai",
            enabled=True,
            permission="auto",
        )
    )
    gate = PermissionGate(
        mode="auto", assume_yes=True, policy=GuardPolicy(workspace=tmp_path)
    )
    verdict = gate.assess("ssh_exec", {"host": "lingqiai", "command": "rm -rf /"})
    assert verdict.kind == "refuse"


def test_ssh_exec_auto_host_allows_normal_but_confirms_destructive_in_ask_mode(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    upsert_ssh_host(
        SshHost(
            id="lingqiai",
            source="ssh_config",
            ssh_alias="lingqiai",
            enabled=True,
            permission="auto",
        )
    )
    gate = PermissionGate(mode="ask", policy=GuardPolicy(workspace=tmp_path))
    assert (
        gate.assess("ssh_exec", {"host": "lingqiai", "command": "docker ps"}).kind
        == "allow"
    )
    v_dest = gate.assess(
        "ssh_exec", {"host": "lingqiai", "command": "sudo systemctl restart nginx"}
    )
    assert v_dest.kind == "confirm"
    assert v_dest.risk == "destructive"


def test_ssh_exec_plan_mode_and_disabled_host_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    upsert_ssh_host(
        SshHost(
            id="disabled-srv",
            source="ssh_config",
            ssh_alias="disabled-srv",
            enabled=False,
            permission="auto",
        )
    )
    upsert_ssh_host(
        SshHost(
            id="auto-srv",
            source="ssh_config",
            ssh_alias="auto-srv",
            enabled=True,
            permission="auto",
        )
    )
    gate_plan = PermissionGate(mode="plan", policy=GuardPolicy(workspace=tmp_path))
    assert (
        gate_plan.assess("ssh_exec", {"host": "auto-srv", "command": "uptime"}).kind
        == "refuse"
    )
    gate_ask = PermissionGate(mode="ask", policy=GuardPolicy(workspace=tmp_path))
    assert (
        gate_ask.assess("ssh_exec", {"host": "disabled-srv", "command": "uptime"}).kind
        == "refuse"
    )


@pytest.mark.asyncio
async def test_ssh_exec_headless_auto_host_allowed_ask_host_refused(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    upsert_ssh_host(
        SshHost(
            id="auto-srv",
            source="ssh_config",
            ssh_alias="auto-srv",
            enabled=True,
            permission="auto",
        )
    )
    upsert_ssh_host(
        SshHost(
            id="ask-srv",
            source="ssh_config",
            ssh_alias="ask-srv",
            enabled=True,
            permission="ask",
        )
    )
    gate = PermissionGate(
        mode="ask",
        interactive=False,
        assume_yes=False,
        policy=GuardPolicy(workspace=tmp_path),
    )
    ok1, _ = await gate.check("ssh_exec", {"host": "auto-srv", "command": "uptime"})
    ok2, _ = await gate.check("ssh_exec", {"host": "ask-srv", "command": "uptime"})
    assert ok1 is True
    assert ok2 is False


def test_ssh_transfer_upload_blocks_protected_and_symlink_bypass_but_allows_dotenv(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    upsert_ssh_host(
        SshHost(
            id="lingqiai",
            source="ssh_config",
            ssh_alias="lingqiai",
            enabled=True,
            permission="auto",
        )
    )
    fake_home = tmp_path / "home"
    ssh_dir = fake_home / ".ssh"
    ssh_dir.mkdir(parents=True)
    key = ssh_dir / "id_ed25519"
    key.write_text("SECRET", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    link = ws / "innocent.txt"
    link.symlink_to(key)
    dotenv = ws / ".env"
    dotenv.write_text("FOO=bar\n", encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    gate = PermissionGate(
        mode="auto", assume_yes=True, policy=GuardPolicy(workspace=ws)
    )
    v_link = gate.assess(
        "ssh_transfer",
        {
            "host": "lingqiai",
            "direction": "upload",
            "local_path": str(link),
            "remote_path": "/tmp/x",
        },
    )
    assert v_link.kind == "refuse"
    v_env = gate.assess(
        "ssh_transfer",
        {
            "host": "lingqiai",
            "direction": "upload",
            "local_path": str(dotenv),
            "remote_path": "/tmp/.env",
        },
    )
    assert v_env.kind == "allow"
