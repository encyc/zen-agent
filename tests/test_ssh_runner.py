from __future__ import annotations

import asyncio
import stat

import pytest

from zenagent.ssh.runner import (
    build_scp_argv,
    build_ssh_argv,
    control_socket_path,
    run_ssh_exec,
    run_ssh_transfer,
)
from zenagent.ssh.runner import (
    test_ssh_host as probe_ssh_host,
)
from zenagent.ssh.store import SshHost


def test_control_socket_path_is_short_and_private(monkeypatch, tmp_path):
    long_tmp = tmp_path / ("a" * 80)
    long_tmp.mkdir()
    monkeypatch.setenv("TMPDIR", str(long_tmp))
    host = SshHost(
        id="very-long-server-name-01",
        source="ssh_config",
        ssh_alias="very-long-server-name-01",
    )
    sock = control_socket_path(host)
    if sock is not None:  # POSIX
        assert len(str(sock).encode("utf-8")) < 90
        assert stat.S_IMODE(sock.parent.stat().st_mode) == 0o700


def test_build_ssh_argv_non_interactive_and_quoted_cwd():
    host = SshHost(
        id="lingqiai",
        source="ssh_config",
        ssh_alias="lingqiai",
        default_cwd="/srv/my app's",
    )
    argv = build_ssh_argv(host, "ls -la")
    assert "BatchMode=yes" in argv
    assert "ClearAllForwardings=yes" in argv
    assert "--" in argv
    assert "cd '/srv/my app'\"'\"'s' && ls -la" in argv[-1]


def test_build_scp_argv_prevents_option_injection():
    host = SshHost(id="lingqiai", source="ssh_config", ssh_alias="lingqiai")
    argv = build_scp_argv(
        host,
        direction="upload",
        local_path="-oProxyCommand=evil",
        remote_path="/tmp/out",
        recursive=True,
    )
    assert "-B" in argv
    assert "-r" in argv
    sep_idx = argv.index("--")
    assert argv[sep_idx + 1] == "-oProxyCommand=evil"
    assert argv[sep_idx + 2] == "lingqiai:/tmp/out"


def test_manual_host_uses_port_flag_diff_for_ssh_and_scp():
    host = SshHost(
        id="dev",
        source="manual",
        hostname="10.0.0.5",
        user="alice",
        port=2222,
        proxy_jump="jump",
    )
    ssh_argv = build_ssh_argv(host, "uname", use_control_master=False)
    scp_argv = build_scp_argv(
        host,
        direction="download",
        local_path="./out",
        remote_path="/tmp/in",
        use_control_master=False,
    )
    assert "-p" in ssh_argv
    assert "2222" in ssh_argv
    assert "alice@10.0.0.5" in ssh_argv
    assert "-P" in scp_argv
    assert "2222" in scp_argv
    assert "alice@10.0.0.5:/tmp/in" in scp_argv


@pytest.mark.asyncio
async def test_run_ssh_exec_timeout_and_abort(monkeypatch, tmp_path):
    fake_ssh = tmp_path / "fake_ssh"
    fake_ssh.write_text("#!/bin/sh\nsleep 5\n", encoding="utf-8")
    fake_ssh.chmod(0o755)
    monkeypatch.setattr("zenagent.ssh.runner.ssh_binary", lambda: str(fake_ssh))
    host = SshHost(id="t1", source="ssh_config", ssh_alias="t1")
    res = await run_ssh_exec(host, "sleep 5", timeout_s=1)
    assert res.timed_out is True
    assert res.exit_code != 0

    abort = asyncio.Event()

    async def _trigger():
        await asyncio.sleep(0.1)
        abort.set()

    trigger_task = asyncio.create_task(_trigger())
    res2 = await run_ssh_exec(host, "sleep 5", timeout_s=10, abort=abort)
    await trigger_task
    assert res2.aborted is True


@pytest.mark.asyncio
async def test_run_ssh_exec_truncates_output(monkeypatch, tmp_path):
    fake_ssh = tmp_path / "fake_ssh"
    fake_ssh.write_text(
        "#!/bin/sh\npython3 -c 'print(\"x\" * 500)'\n",
        encoding="utf-8",
    )
    fake_ssh.chmod(0o755)
    monkeypatch.setattr("zenagent.ssh.runner.ssh_binary", lambda: str(fake_ssh))
    host = SshHost(id="t1", source="ssh_config", ssh_alias="t1")
    res = await run_ssh_exec(host, "echo big", max_output_bytes=100)
    assert res.exit_code == 0
    assert res.truncated is True
    assert "truncated" in res.stdout


@pytest.mark.asyncio
async def test_run_ssh_transfer_missing_binary(monkeypatch):
    monkeypatch.setattr("zenagent.ssh.runner.scp_binary", lambda: None)
    host = SshHost(id="t1", source="ssh_config", ssh_alias="t1")
    res = await run_ssh_transfer(
        host, direction="upload", local_path="a", remote_path="/tmp/a"
    )
    assert res.exit_code == 127
    assert "scp" in res.stderr


@pytest.mark.asyncio
async def test_test_ssh_host_classifies_auth_failure(monkeypatch, tmp_path):
    fake_ssh = tmp_path / "fake_ssh"
    fake_ssh.write_text(
        "#!/bin/sh\necho 'Permission denied (publickey).' >&2\nexit 255\n",
        encoding="utf-8",
    )
    fake_ssh.chmod(0o755)
    monkeypatch.setattr("zenagent.ssh.runner.ssh_binary", lambda: str(fake_ssh))
    host = SshHost(id="t1", source="ssh_config", ssh_alias="t1")
    res = await probe_ssh_host(host)
    assert res.ok is False
    assert res.error_kind == "auth_failed"


@pytest.mark.asyncio
async def test_test_ssh_host_ok_and_missing_binary(monkeypatch, tmp_path):
    fake_ssh = tmp_path / "fake_ssh"
    fake_ssh.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_ssh.chmod(0o755)
    monkeypatch.setattr("zenagent.ssh.runner.ssh_binary", lambda: str(fake_ssh))
    host = SshHost(id="t1", source="ssh_config", ssh_alias="t1")
    res = await probe_ssh_host(host)
    assert res.ok is True
    assert res.error_kind is None

    monkeypatch.setattr("zenagent.ssh.runner.ssh_binary", lambda: None)
    res2 = await probe_ssh_host(host)
    assert res2.ok is False
    assert res2.error_kind == "missing_binary"
