from __future__ import annotations

import json

from zenagent.cli.main import main as cli_main
from zenagent.ssh.runner import SshTestResult


def test_cli_ssh_import_list_enable_edit_remove(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    cfg = tmp_path / "config"
    cfg.write_text("Host lingqiai\n  HostName 1.2.3.4\n  User root\n", encoding="utf-8")

    assert cli_main(["ssh", "import", "--config", str(cfg)]) == 0
    assert cli_main(["ssh", "enable", "lingqiai"]) == 0
    assert (
        cli_main(
            [
                "ssh",
                "edit",
                "lingqiai",
                "--desc",
                "Prod API",
                "--cwd",
                "/srv/api",
                "--permission",
                "auto",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert cli_main(["ssh", "list", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data["hosts"]) == 1
    assert data["hosts"][0]["enabled"] is True
    assert data["hosts"][0]["description"] == "Prod API"
    assert data["hosts"][0]["permission"] == "auto"

    assert cli_main(["ssh", "disable", "lingqiai"]) == 0
    assert cli_main(["ssh", "remove", "lingqiai"]) == 0


def test_cli_ssh_add_and_test(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    assert (
        cli_main(
            ["ssh", "add", "devbox", "--host", "10.0.0.5", "--user", "dev", "--enable"]
        )
        == 0
    )

    async def fake_test(host):
        return SshTestResult(ok=True, latency_ms=42, message="ok")

    monkeypatch.setattr("zenagent.cli.sshcmd.test_ssh_host", fake_test)
    assert cli_main(["ssh", "test", "devbox"]) == 0
    assert "42" in capsys.readouterr().out
