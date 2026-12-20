from pathlib import Path

from zenagent.app import AgentProfile
from zenagent.bot.spec import (
    bot_spec_to_dict,
    build_runtime_config,
    delete_bot_spec,
    load_bot_spec,
    load_bot_spec_dict,
    resolve_default_bots_dir,
    save_bot_spec,
)


def test_spec_defaults_and_extra_dirs_map_to_agent_profile(tmp_path: Path):
    skill_dir = tmp_path / "skill"
    (skill_dir / "demo-skill").mkdir(parents=True)
    (skill_dir / "demo-skill" / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: demo\n---\nbody\n"
    )
    spec = load_bot_spec_dict(
        {
            "apiVersion": "zenbot/v1",
            "kind": "BotSpec",
            "metadata": {
                "id": "ops",
                "name": "Ops",
                "enabled": False,
                "description": "Monitors metrics",
            },
            "capabilities": {
                "skills": {
                    "enabled": True,
                    "allow": ["demo-skill"],
                    "extra_dirs": [str(skill_dir)],
                }
            },
        }
    )
    assert spec.metadata.enabled is False
    assert spec.metadata.description == "Monitors metrics"
    assert spec.capabilities.skills.extra_dirs == (str(skill_dir),)
    profile, _ = build_runtime_config(spec)
    assert isinstance(profile, AgentProfile)
    assert profile.skill_dirs == (str(skill_dir),)


def test_save_bot_spec_falls_back_to_json_without_pyyaml(tmp_path: Path, monkeypatch):
    spec = load_bot_spec_dict(
        {
            "apiVersion": "zenbot/v1",
            "kind": "BotSpec",
            "metadata": {"id": "json-bot", "name": "JSON Bot"},
        }
    )
    monkeypatch.setattr("zenagent.bot.spec._import_yaml", lambda: None)
    saved = save_bot_spec(spec, tmp_path)
    assert saved.suffix == ".json"
    assert load_bot_spec(saved).metadata.id == "json-bot"
    assert delete_bot_spec("json-bot", tmp_path) is True
    assert not saved.exists()


def test_resolve_default_bots_dir_prefers_local_then_user_home(tmp_path: Path, monkeypatch):
    home_bots = tmp_path / "home_bots"
    monkeypatch.setattr("zenagent.bot.spec.DEFAULT_USER_BOTS_DIR", home_bots)
    cwd = tmp_path / "proj"
    cwd.mkdir()
    assert resolve_default_bots_dir(cwd) == home_bots
    local_bots = cwd / ".zenagent" / "bots"
    local_bots.mkdir(parents=True)
    (local_bots / "a.json").write_text("{}")
    assert resolve_default_bots_dir(cwd) == local_bots


def test_bot_spec_round_trip_and_stale_extension_cleanup(tmp_path: Path, monkeypatch):
    spec = load_bot_spec_dict(
        {
            "apiVersion": "zenbot/v1",
            "kind": "BotSpec",
            "metadata": {
                "id": "roundtrip-bot",
                "name": "Roundtrip Bot",
                "enabled": True,
                "description": "Tests round trip",
            },
            "capabilities": {
                "skills": {
                    "enabled": True,
                    "allow": ["a", "b"],
                    "extra_dirs": ["/tmp/skills"],
                }
            },
            "triggers": [
                {
                    "id": "daily",
                    "type": "cron",
                    "schedule": "0 9 * * *",
                    "deliver_to": {"channel_id": "feishu-main", "target_id": "oc_1"},
                }
            ],
        }
    )
    assert load_bot_spec_dict(bot_spec_to_dict(spec)) == spec

    stale_yaml = tmp_path / "roundtrip-bot.yaml"
    stale_yml = tmp_path / "roundtrip-bot.yml"
    stale_yaml.write_text("stale")
    stale_yml.write_text("stale")

    monkeypatch.setattr("zenagent.bot.spec._import_yaml", lambda: None)
    saved = save_bot_spec(spec, tmp_path, prefer_yaml=True)
    assert saved == tmp_path / "roundtrip-bot.json"
    assert not stale_yaml.exists()
    assert not stale_yml.exists()
    assert delete_bot_spec("roundtrip-bot", tmp_path) is True
    assert delete_bot_spec("roundtrip-bot", tmp_path) is False


def test_effective_skill_roots_appends_profile_skill_dirs(tmp_path: Path):
    from types import SimpleNamespace

    from zenagent.app.runtime.skills_recompose import effective_skill_roots

    extra_dir = tmp_path / "extra-skills"
    profile = AgentProfile(id="bot1", skill_dirs=(str(extra_dir),))
    runtime = SimpleNamespace(
        root=tmp_path,
        profile=profile,
        _options=None,
        _plugin_skill_roots=(),
    )
    base_root = tmp_path / "base-skills"
    roots = effective_skill_roots(runtime, default_roots_fn=lambda _root: [base_root])
    assert roots == [base_root, extra_dir]


def test_cli_up_skips_disabled_bots(tmp_path: Path, capsys, monkeypatch):
    from zenagent.cli import bot_cmd

    disabled = load_bot_spec_dict(
        {
            "apiVersion": "zenbot/v1",
            "kind": "BotSpec",
            "metadata": {"id": "off-bot", "name": "Off", "enabled": False},
        }
    )
    save_bot_spec(disabled, tmp_path, prefer_yaml=False)

    monkeypatch.chdir(tmp_path)
    rc = bot_cmd.main(["up", "--config", str(tmp_path)])
    captured = capsys.readouterr()
    assert rc == 0
    assert "off-bot" in captured.out or "off-bot" in captured.err
