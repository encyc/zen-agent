from __future__ import annotations

import json

import pytest

from zenagent.cli.rpc.ops_ssh import dispatch_ssh_op
from zenagent.cli.rpc.server import RpcServer
from zenagent.ssh.runner import SshTestResult


class _FakeAgent:
    def subscribe(self, fn) -> None:
        pass


class _FakeRuntime:
    def __init__(self) -> None:
        self.agent = _FakeAgent()
        self.ssh_refresh_calls = 0

    def refresh_ssh_hosts(self) -> bool:
        self.ssh_refresh_calls += 1
        return True


def _make_server(rt: _FakeRuntime) -> tuple[RpcServer, list[dict]]:
    sent: list[dict] = []
    server = RpcServer(
        runtime=rt,
        write_line=lambda line: sent.append(json.loads(line)),
    )
    return server, sent


@pytest.mark.asyncio
async def test_rpc_ssh_ops_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    cfg = tmp_path / "config"
    cfg.write_text("Host lingqiai\n  HostName 1.2.3.4\n  User root\n", encoding="utf-8")
    monkeypatch.setattr("zenagent.cli.rpc.ops_ssh.default_ssh_config_path", lambda: cfg)
    monkeypatch.setattr(
        "zenagent.ssh.config_parser.default_ssh_config_path", lambda: cfg
    )

    rt = _FakeRuntime()
    srv, sent = _make_server(rt)

    await dispatch_ssh_op(srv, {"op": "list"}, 1)
    assert sent[-1]["ok"] is True
    assert sent[-1]["hosts"] == []

    await dispatch_ssh_op(srv, {"op": "scan"}, 2)
    assert sent[-1]["ok"] is True
    assert [c["alias"] for c in sent[-1]["candidates"]] == ["lingqiai"]

    await dispatch_ssh_op(srv, {"op": "import", "aliases": ["lingqiai"]}, 3)
    assert sent[-1]["added"] == ["lingqiai"]
    assert rt.ssh_refresh_calls == 1

    await dispatch_ssh_op(srv, {"op": "toggle", "host_id": "lingqiai", "enabled": True}, 4)
    assert sent[-1]["hosts"][0]["enabled"] is True
    assert sent[-1]["hosts"][0]["resolved_hostname"] == "1.2.3.4"
    assert sent[-1]["hosts"][0]["resolved_user"] == "root"
    assert rt.ssh_refresh_calls == 2

    await dispatch_ssh_op(
        srv,
        {
            "op": "save",
            "host": {
                "id": "xiguang",
                "source": "manual",
                "hostname": "10.0.0.9",
                "user": "ubuntu",
                "description": "Worker",
                "permission": "auto",
                "enabled": True,
            },
        },
        5,
    )
    assert {h["id"] for h in sent[-1]["hosts"]} == {"lingqiai", "xiguang"}
    assert rt.ssh_refresh_calls == 3

    async def fake_test(host):
        return SshTestResult(ok=True, latency_ms=17, message="ok")

    monkeypatch.setattr("zenagent.cli.rpc.ops_ssh.test_ssh_host", fake_test)
    await dispatch_ssh_op(srv, {"op": "test", "host_id": "xiguang"}, 6)
    assert sent[-1]["ok"] is True
    assert sent[-1]["connected"] is True
    assert sent[-1]["latency_ms"] == 17

    await dispatch_ssh_op(srv, {"op": "remove", "host_id": "xiguang"}, 7)
    assert [h["id"] for h in sent[-1]["hosts"]] == ["lingqiai"]
    assert rt.ssh_refresh_calls == 4
