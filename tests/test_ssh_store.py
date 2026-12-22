from __future__ import annotations

import os
import stat

import pytest

from zenagent.ssh.store import (
    SshHost,
    enabled_ssh_hosts,
    get_ssh_host,
    load_ssh_store,
    remove_ssh_host,
    save_ssh_hosts,
    set_ssh_host_enabled,
    ssh_config_store_path,
    upsert_ssh_host,
    validate_ssh_host,
)


def test_roundtrip_and_file_permissions(tmp_path, monkeypatch):
    store_file = tmp_path / "nested" / "ssh.json"
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(store_file))
    host = SshHost(
        id="lingqiai",
        source="ssh_config",
        ssh_alias="lingqiai",
        description="Backend server",
        default_cwd="/srv/app",
        enabled=True,
        permission="ask",
    )
    upsert_ssh_host(host)
    assert stat.S_IMODE(os.stat(store_file.parent).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(store_file).st_mode) == 0o600
    snap = load_ssh_store()
    assert snap.problem is None
    assert len(snap.hosts) == 1
    assert snap.hosts[0].id == "lingqiai"
    assert snap.hosts[0].kind == "ssh"
    assert snap.hosts[0].label == "lingqiai"
    assert [h.id for h in enabled_ssh_hosts()] == ["lingqiai"]
    assert get_ssh_host("lingqiai") == snap.hosts[0]
    assert get_ssh_host("missing") is None


def test_validation_rejects_invalid_id_and_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    with pytest.raises(ValueError):
        upsert_ssh_host(SshHost(id="-bad", source="manual", hostname="1.2.3.4"))
    with pytest.raises(ValueError):
        upsert_ssh_host(SshHost(id="ok", source="manual", hostname="1.2.3.4", connect_timeout_s=1))
    with pytest.raises(ValueError):
        upsert_ssh_host(SshHost(id="nohost", source="manual"))


def test_validation_normalization_and_bounds():
    long_desc = "line1\nline2\r\n" + ("x" * 200)
    normalized = validate_ssh_host(
        SshHost(
            id="prod-1.eu_west",
            label="   ",
            source="manual",
            hostname=" 10.0.0.5 ",
            user=" deploy ",
            port=2222,
            description=long_desc,
            connect_timeout_s=60,
            permission="auto",
            strict_host_key="yes",
        )
    )
    assert normalized.label == "prod-1.eu_west"
    assert normalized.hostname == "10.0.0.5"
    assert normalized.user == "deploy"
    assert "\n" not in normalized.description
    assert "\r" not in normalized.description
    assert len(normalized.description) == 160

    for bad_id in ["", ".dot", "_under", "a" * 65, "has space", "bad\n"]:
        with pytest.raises(ValueError):
            validate_ssh_host(SshHost(id=bad_id, source="manual", hostname="1.2.3.4"))

    with pytest.raises(ValueError):
        validate_ssh_host(SshHost(id="cfg", source="ssh_config", ssh_alias="  "))

    for bad_port in [0, -1, 65536]:
        with pytest.raises(ValueError):
            validate_ssh_host(SshHost(id="p", source="manual", hostname="1.2.3.4", port=bad_port))
    with pytest.raises(TypeError):
        validate_ssh_host(SshHost(id="p", source="manual", hostname="1.2.3.4", port=True))

    for bad_timeout in [2, 61]:
        with pytest.raises(ValueError):
            validate_ssh_host(
                SshHost(id="t", source="manual", hostname="1.2.3.4", connect_timeout_s=bad_timeout)
            )
    with pytest.raises(TypeError):
        validate_ssh_host(
            SshHost(id="t", source="manual", hostname="1.2.3.4", connect_timeout_s=False)
        )


def test_corrupt_json_returns_problem_without_overwriting(tmp_path, monkeypatch):
    store_file = tmp_path / "ssh.json"
    store_file.write_text("{broken json", encoding="utf-8")
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(store_file))
    snap = load_ssh_store()
    assert snap.problem is not None
    assert snap.hosts == ()
    assert enabled_ssh_hosts() == []
    assert store_file.read_text(encoding="utf-8") == "{broken json"

    with pytest.raises(ValueError):
        upsert_ssh_host(SshHost(id="a", source="manual", hostname="1.2.3.4"))
    assert store_file.read_text(encoding="utf-8") == "{broken json"


def test_non_object_or_invalid_entry_returns_problem(tmp_path, monkeypatch):
    store_file = tmp_path / "ssh.json"
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(store_file))

    store_file.write_text("[]", encoding="utf-8")
    snap = load_ssh_store()
    assert snap.problem is not None
    assert snap.hosts == ()

    store_file.write_text('{"version": 1, "hosts": [{"id": "-bad", "source": "manual"}]}', encoding="utf-8")
    snap2 = load_ssh_store()
    assert snap2.problem is not None
    assert snap2.hosts == ()

    store_file.write_text('{"version": 1, "hosts": [123]}', encoding="utf-8")
    snap3 = load_ssh_store()
    assert snap3.problem is not None
    assert snap3.hosts == ()

    store_file.write_text(
        '{"version": 1, "hosts": [{"id": "h1", "source": "manual", "hostname": "1.2.3.4", "port": "22"}]}',
        encoding="utf-8",
    )
    snap4 = load_ssh_store()
    assert snap4.problem is not None
    assert snap4.hosts == ()


def test_toggle_and_remove(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    upsert_ssh_host(SshHost(id="xiguang", source="ssh_config", ssh_alias="xiguang"))
    assert enabled_ssh_hosts() == []
    updated = set_ssh_host_enabled("xiguang", True)
    assert updated.enabled is True
    assert [h.id for h in enabled_ssh_hosts()] == ["xiguang"]
    assert remove_ssh_host("xiguang") is True
    assert remove_ssh_host("xiguang") is False

    with pytest.raises(ValueError):
        set_ssh_host_enabled("missing", True)


def test_upsert_replaces_in_place_and_save_rejects_duplicates(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    h1 = SshHost(id="alpha", source="manual", hostname="10.0.0.1", description="one")
    h2 = SshHost(id="beta", source="manual", hostname="10.0.0.2", description="two")
    upsert_ssh_host(h1)
    upsert_ssh_host(h2)
    upsert_ssh_host(SshHost(id="alpha", source="manual", hostname="10.0.0.1", description="updated"))
    snap = load_ssh_store()
    assert [h.id for h in snap.hosts] == ["alpha", "beta"]
    assert snap.hosts[0].description == "updated"

    with pytest.raises(ValueError):
        save_ssh_hosts([h1, h1])


def test_default_store_path_uses_zenagent_home(tmp_path, monkeypatch):
    monkeypatch.delenv("ZENAGENT_SSH_CONFIG_PATH", raising=False)
    monkeypatch.setattr("zenagent.project.zenagent_home", lambda: tmp_path / ".zenagent")
    assert ssh_config_store_path() == tmp_path / ".zenagent" / "ssh.json"
