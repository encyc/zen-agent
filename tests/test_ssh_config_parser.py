from __future__ import annotations

from zenagent.ssh import (
    ImportResult,
    ParsedSshConfigHost,
    default_ssh_config_path,
    import_ssh_config_hosts,
    missing_ssh_config_aliases,
    scan_ssh_config,
)
from zenagent.ssh.store import SshHost, load_ssh_store, upsert_ssh_host


def test_parse_named_hosts_wildcards_equals_and_cyclic_include(tmp_path):
    conf_d = tmp_path / "conf.d"
    conf_d.mkdir()
    main_cfg = tmp_path / "config"
    sub_cfg = conf_d / "extra.conf"
    # Cyclic include back to main_cfg must not loop infinitely
    sub_cfg.write_text(
        f"Include {main_cfg}\n"
        "host xiguang\n"
        "  HostName=10.0.0.2\n"
        "  User ubuntu\n"
        "  Port 2222\n",
        encoding="utf-8",
    )
    main_cfg.write_text(
        f"Include {conf_d}/*.conf\n"
        "Host *\n"
        "  ServerAliveInterval 60\n"
        "Host lingqiai *.prod !bad\n"
        "  HostName 1.2.3.4\n"
        "  User root\n"
        "  IdentityFile ~/.ssh/id_ed25519\n"
        "  ProxyJump jumpserver\n",
        encoding="utf-8",
    )
    entries = scan_ssh_config(main_cfg)
    by_alias = {e.alias: e for e in entries}
    assert set(by_alias) == {"lingqiai", "xiguang"}
    assert by_alias["lingqiai"].hostname == "1.2.3.4"
    assert by_alias["lingqiai"].proxy_jump == "jumpserver"
    assert by_alias["lingqiai"].identity_file == "~/.ssh/id_ed25519"
    assert by_alias["xiguang"].port == 2222


def test_idempotent_import_preserves_existing_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    cfg = tmp_path / "config"
    cfg.write_text(
        "Host lingqiai\n  HostName 1.2.3.4\nHost xiguang\n  HostName 5.6.7.8\n",
        encoding="utf-8",
    )
    upsert_ssh_host(
        SshHost(
            id="lingqiai",
            source="ssh_config",
            ssh_alias="lingqiai",
            description="keep me",
            enabled=True,
            permission="auto",
        )
    )
    res = import_ssh_config_hosts(cfg)
    assert isinstance(res, ImportResult)
    assert res.added == ("xiguang",)
    assert res.skipped == ("lingqiai",)
    snap = load_ssh_store()
    by_id = {h.id: h for h in snap.hosts}
    assert by_id["lingqiai"].description == "keep me"
    assert by_id["lingqiai"].enabled is True
    assert by_id["lingqiai"].permission == "auto"
    assert by_id["xiguang"].enabled is False
    assert by_id["xiguang"].permission == "ask"
    assert by_id["xiguang"].source == "ssh_config"
    assert by_id["xiguang"].ssh_alias == "xiguang"
    assert by_id["xiguang"].hostname is None


def test_missing_aliases_detected(tmp_path):
    cfg = tmp_path / "config"
    cfg.write_text("Host lingqiai\n  HostName 1.2.3.4\n", encoding="utf-8")
    hosts = [
        SshHost(id="lingqiai", source="ssh_config", ssh_alias="lingqiai"),
        SshHost(id="gone", source="ssh_config", ssh_alias="gone"),
        SshHost(id="manual1", source="manual", hostname="9.9.9.9"),
    ]
    assert missing_ssh_config_aliases(hosts, cfg) == {"gone"}


def test_comments_quotes_multi_alias_match_and_first_value_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    cfg = tmp_path / "config"
    cfg.write_text(
        "# top comment\n"
        "Host web1 web2 # multiple named hosts\n"
        "  HostName = 10.1.2.3 # inline comment\n"
        '  IdentityFile "~/.ssh/my # key"\n'
        "  Port notanumber\n"
        "Match host web1 exec \"true\"\n"
        "  User match_only_user\n"
        "Host web1\n"
        "  HostName 9.9.9.9\n"
        "  User deploy\n"
        "Host ?single *all !neg -leadingdash\n"
        "  HostName ignored.example\n",
        encoding="utf-8",
    )
    entries = scan_ssh_config(cfg)
    assert [e.alias for e in entries] == ["web1", "web2"]
    web1, web2 = entries
    assert isinstance(web1, ParsedSshConfigHost)
    assert web1.hostname == "10.1.2.3"
    assert web1.identity_file == "~/.ssh/my # key"
    assert web1.port is None
    # Match block did not leak match_only_user; second Host web1 supplied User deploy
    # without overriding first HostName 10.1.2.3.
    assert web1.user == "deploy"
    assert web2.hostname == "10.1.2.3"
    assert web2.user is None


def test_include_depth_limit_relative_path_and_missing_file(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    assert scan_ssh_config(tmp_path / "does_not_exist") == []

    (tmp_path / "d1").mkdir()
    (tmp_path / "d1" / "d2").mkdir()
    (tmp_path / "d1" / "d2" / "d3").mkdir()

    (tmp_path / "d1" / "d2" / "d3" / "too_deep.conf").write_text(
        "Host depth3\n  HostName 3.3.3.3\n", encoding="utf-8"
    )
    (tmp_path / "d1" / "d2" / "level2.conf").write_text(
        "Include d3/too_deep.conf\nHost depth2\n  HostName 2.2.2.2\n", encoding="utf-8"
    )
    (tmp_path / "d1" / "level1.conf").write_text(
        "Include d2/level2.conf\nHost depth1\n  HostName 1.1.1.1\n", encoding="utf-8"
    )
    main_cfg = tmp_path / "config"
    main_cfg.write_text(
        "Include nonexistent/*.conf\n"
        "Include d1/level1.conf\n"
        "Host root\n  HostName 0.0.0.0\n",
        encoding="utf-8",
    )

    aliases = [e.alias for e in scan_ssh_config(main_cfg)]
    assert set(aliases) == {"depth2", "depth1", "root"}
    assert "depth3" not in aliases


def test_import_filtering_enable_alias_dedup_and_already_imported(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(tmp_path / "ssh.json"))
    cfg = tmp_path / "config"
    cfg.write_text(
        "Host alpha\n  HostName 10.0.0.1\n"
        "Host beta\n  HostName 10.0.0.2\n"
        "Host gamma\n  HostName 10.0.0.3\n",
        encoding="utf-8",
    )
    # Existing entry with custom id but matching ssh_alias="alpha"
    upsert_ssh_host(
        SshHost(
            id="custom-alpha",
            source="ssh_config",
            ssh_alias="alpha",
            enabled=True,
        )
    )

    scanned = {e.alias: e for e in scan_ssh_config(cfg)}
    assert scanned["alpha"].already_imported is True
    assert scanned["beta"].already_imported is False

    res = import_ssh_config_hosts(cfg, aliases=["alpha", "beta"], enable=True)
    assert res.added == ("beta",)
    assert res.skipped == ("alpha",)
    assert [h.id for h in res.hosts] == ["custom-alpha", "beta"]
    by_id = {h.id: h for h in res.hosts}
    assert by_id["beta"].enabled is True
    assert by_id["custom-alpha"].ssh_alias == "alpha"

    # Empty explicit selection imports nothing
    res_empty = import_ssh_config_hosts(cfg, aliases=[])
    assert res_empty.added == ()
    assert res_empty.skipped == ()


def test_default_ssh_config_path_uses_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert default_ssh_config_path() == tmp_path / ".ssh" / "config"


def test_import_rejects_corrupt_store_and_skips_invalid_ids(tmp_path, monkeypatch):
    import pytest

    store_file = tmp_path / "ssh.json"
    monkeypatch.setenv("ZENAGENT_SSH_CONFIG_PATH", str(store_file))
    cfg = tmp_path / "config"
    cfg.write_text("Host _invalid_leading_underscore\n  HostName 1.2.3.4\nHost valid1\n  HostName 1.2.3.5\n", encoding="utf-8")

    # Corrupt store raises ValueError and does not overwrite
    store_file.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ValueError, match="Cannot import"):
        import_ssh_config_hosts(cfg)
    assert store_file.read_text(encoding="utf-8") == "{corrupt"

    # Valid empty store skips invalid id without crashing and imports valid1
    store_file.unlink()
    res = import_ssh_config_hosts(cfg)
    assert res.added == ("valid1",)
    assert res.skipped == ("_invalid_leading_underscore",)
