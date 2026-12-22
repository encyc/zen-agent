from __future__ import annotations

import pytest

from zenagent.prompts import PromptContext, compose_system
from zenagent.ssh.runner import SshExecResult, SshTransferResult
from zenagent.ssh.store import SshHost
from zenagent.tools.ssh import build_ssh_tools, format_ssh_hosts_entries


@pytest.mark.asyncio
async def test_ssh_exec_rejects_unknown_or_disabled_host():
    hosts = [
        SshHost(id="lingqiai", source="ssh_config", ssh_alias="lingqiai", enabled=True),
        SshHost(id="hidden", source="ssh_config", ssh_alias="hidden", enabled=False),
    ]
    tools = {t.name: t for t in build_ssh_tools(host_loader=lambda: hosts)}
    res = await tools["ssh_exec"].execute(
        "c1", {"host": "xiguang", "command": "uptime"}, None
    )
    assert res.is_error is True
    assert "lingqiai" in res.content[0].text

    res2 = await tools["ssh_exec"].execute(
        "c2", {"host": "hidden", "command": "uptime"}, None
    )
    assert res2.is_error is True


@pytest.mark.asyncio
async def test_ssh_exec_calls_runner_with_default_cwd(monkeypatch):
    captured: dict = {}

    async def fake_exec(
        host, command, *, cwd=None, timeout_s=60, max_output_bytes=32768, abort=None
    ):
        captured.update(host=host.id, command=command, cwd=cwd, timeout_s=timeout_s)
        return SshExecResult(
            host_id=host.id, exit_code=0, stdout="ok\n", stderr="", duration_ms=12
        )

    monkeypatch.setattr("zenagent.tools.ssh.run_ssh_exec", fake_exec)
    hosts = [
        SshHost(
            id="lingqiai",
            source="ssh_config",
            ssh_alias="lingqiai",
            default_cwd="/srv/app",
            enabled=True,
        )
    ]
    tools = {t.name: t for t in build_ssh_tools(host_loader=lambda: hosts)}
    res = await tools["ssh_exec"].execute(
        "c2", {"host": "lingqiai", "command": "pwd"}, None
    )
    assert res.is_error is False
    assert captured["host"] == "lingqiai"
    assert captured["cwd"] == "/srv/app"
    assert res.details["exit_code"] == 0


@pytest.mark.asyncio
async def test_ssh_transfer_resolves_relative_paths(monkeypatch, tmp_path):
    captured: dict = {}

    async def fake_transfer(
        host,
        *,
        direction,
        local_path,
        remote_path,
        recursive=False,
        timeout_s=120,
        abort=None,
    ):
        captured.update(
            host=host.id,
            direction=direction,
            local_path=local_path,
            remote_path=remote_path,
            recursive=recursive,
        )
        return SshTransferResult(
            host_id=host.id,
            direction=direction,
            local_path=local_path,
            remote_path=remote_path,
            exit_code=0,
            stdout="",
            stderr="",
            duration_ms=25,
        )

    monkeypatch.setattr("zenagent.tools.ssh.run_ssh_transfer", fake_transfer)
    hosts = [
        SshHost(
            id="lingqiai",
            source="ssh_config",
            ssh_alias="lingqiai",
            default_cwd="/srv/app",
            enabled=True,
        )
    ]
    tools = {t.name: t for t in build_ssh_tools(cwd=tmp_path, host_loader=lambda: hosts)}
    res = await tools["ssh_transfer"].execute(
        "c3",
        {
            "host": "lingqiai",
            "direction": "upload",
            "local_path": "dist/app.tar.gz",
            "remote_path": "releases/app.tar.gz",
            "recursive": True,
        },
        None,
    )
    assert res.is_error is False
    assert captured["local_path"] == str(tmp_path / "dist/app.tar.gz")
    assert captured["remote_path"] == "/srv/app/releases/app.tar.gz"
    assert captured["recursive"] is True


def test_format_ssh_hosts_entries_compact_and_truncates():
    hosts = [
        SshHost(
            id=f"srv-{i}",
            label=f"Server {i}",
            source="manual",
            hostname="1.2.3.4",
            description="x" * 100,
            enabled=True,
        )
        for i in range(20)
    ]
    text = format_ssh_hosts_entries(hosts, max_chars=400)
    assert len(text) <= 400
    assert "srv-0" in text


def test_compose_system_omits_ssh_block_when_empty(tmp_path):
    empty = compose_system(PromptContext(cwd=tmp_path, tool_names=["bash"]))
    assert "## SSH Hosts" not in empty.text
    with_hosts = compose_system(
        PromptContext(
            cwd=tmp_path,
            tool_names=["bash", "ssh_exec", "ssh_transfer"],
            ssh_hosts_entries="- lingqiai (Lingqi AI): App server [permission: ask]",
        )
    )
    assert "## SSH Hosts" in with_hosts.text
    assert "lingqiai" in with_hosts.text
