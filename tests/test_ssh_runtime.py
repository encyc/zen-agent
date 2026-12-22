from __future__ import annotations

import pytest

from zenagent.app.runtime.core import Runtime, RuntimeOptions
from zenagent.app.runtime.skills_recompose import refresh_ssh_hosts
from zenagent.ssh.store import SshHost, set_ssh_host_enabled, upsert_ssh_host
from zenagent.subagent.policy import assemble_child_spec
from zenagent.tools.ssh import build_ssh_tools


@pytest.mark.asyncio
async def test_runtime_mounts_ssh_tools_only_when_hosts_enabled(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    rt = await Runtime.bootstrap(RuntimeOptions(root=tmp_path), allow_missing_key=True)
    try:
        names = {t.name for t in rt.agent.tools}
        assert "ssh_exec" not in names
        assert "## SSH Hosts" not in rt.agent.system_prompt

        upsert_ssh_host(
            SshHost(
                id="lingqiai",
                source="ssh_config",
                ssh_alias="lingqiai",
                description="App host",
                enabled=True,
            )
        )
        assert refresh_ssh_hosts(rt) is True
        names2 = {t.name for t in rt.agent.tools}
        assert {"ssh_exec", "ssh_transfer"} <= names2
        assert "lingqiai" in rt.agent.system_prompt
        # Idempotent refresh returns False
        assert refresh_ssh_hosts(rt) is False

        set_ssh_host_enabled("lingqiai", False)
        assert refresh_ssh_hosts(rt) is True
        names3 = {t.name for t in rt.agent.tools}
        assert "ssh_exec" not in names3
    finally:
        await rt.close()


def test_subagent_receives_ssh_hosts_block_when_tools_present(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    upsert_ssh_host(
        SshHost(
            id="xiguang",
            source="ssh_config",
            ssh_alias="xiguang",
            description="Worker",
            enabled=True,
        )
    )
    from zenagent.providers.catalog import load_catalog

    model = next(iter(load_catalog().values())).models[0]
    spec = assemble_child_spec(
        model=model, base_tools=build_ssh_tools(), auto=True, cwd=tmp_path
    )
    assert any(t.name == "ssh_exec" for t in spec.child_tools)
    assert "xiguang" in spec.system_prompt
