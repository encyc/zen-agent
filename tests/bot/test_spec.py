"""Tests for ``zenagent.bot.spec``."""

from __future__ import annotations

import ast
import dataclasses
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from zenagent.app import AgentProfile, RuntimeOptions
from zenagent.bot.spec import (
    BotSpecError,
    BotSpecWatcher,
    build_runtime_config,
    load_bot_spec,
    load_bot_spec_dict,
    load_bot_spec_text,
)


def _sample_spec_dict() -> dict:
    return {
        "apiVersion": "zenbot/v1",
        "kind": "BotSpec",
        "metadata": {
            "id": "support-ops",
            "name": "研发值班助手",
            "tenant_id": "default",
            "project_id": "core-backend",
            "version": "1.2.0",
        },
        "runtime": {
            "model": "anthropic/claude-sonnet-4-5",
            "fallback_models": ["openai/gpt-4.1"],
            "system_prompt": "你是研发值班助手。",
            "coding_scaffolding": False,
            "max_turns": 16,
            "turn_timeout_sec": 180,
        },
        "capabilities": {
            "profile_kind": "bot",
            "read_only": False,
            "tools_allow": ["read_file", "grep", "bash", "delegate_to_bot"],
            "tools_deny": ["bash", "mcp_dangerous_drop"],
            "skills": {"enabled": True, "allow": ["incident-triage", "release-notes"]},
            "mcp": {"enabled": True, "servers": ["prometheus-readonly", "zen.feishu"]},
            "plugins": False,
            "context_files": True,
        },
        "workspace": {
            "mode": "per_project",
            "root": "/workspace/core-backend",
            "sandbox": {"enabled": True, "allow_network": False},
        },
        "channels": [
            {
                "id": "feishu-ops",
                "type": "feishu",
                "transport": "websocket",
                "credentials_ref": "secret://feishu/ops-bot",
                "routing": {
                    "dm_policy": "allowlist",
                    "group_policy": "mention_only",
                    "session_scope": "thread",
                },
            }
        ],
        "interaction": {
            "streaming": {"mode": "card_patch", "throttle_ms": 500, "min_delta_chars": 24},
            "concurrency": {"per_session": "queue", "max_queue_depth": 5},
            "approval": {
                "mode": "ask",
                "timeout_sec": 600,
                "approver_roles": ["admin", "oncall"],
            },
        },
        "triggers": [
            {
                "id": "daily-digest",
                "type": "cron",
                "schedule": "daily 09:30",
                "timezone": "Asia/Shanghai",
                "concurrency": "skip",
                "quiet_hours": "22:00-08:00",
                "prompt": "汇总昨日 P1/P2 告警并生成值班简报。",
                "deliver_to": {"channel_id": "feishu-ops", "target_id": "oc_xxx_oncall_group"},
                "unattended_policy": "read_only",
            }
        ],
        "governance": {
            "acl": {
                "allowed_users": ["u_alice", "u_bob"],
                "allowed_chats": ["oc_xxx_oncall_group"],
            },
            "rate_limit": {"per_user_rpm": 15, "per_chat_rpm": 40},
            "budget": {"max_tokens_per_run": 64000, "max_daily_usd": 20.0},
            "delegation": {"max_hops": 3},
        },
    }


def test_load_full_bot_spec_from_dict_and_json(tmp_path: Path) -> None:
    data = _sample_spec_dict()
    spec = load_bot_spec_dict(data)
    assert spec.metadata.id == "support-ops"
    assert spec.runtime.coding_scaffolding is False
    assert spec.capabilities.tools_deny == ("bash", "mcp_dangerous_drop")
    assert spec.channels[0].credentials_ref == "secret://feishu/ops-bot"
    assert spec.triggers[0].deliver_to is not None
    assert spec.triggers[0].deliver_to.target_id == "oc_xxx_oncall_group"
    assert spec.governance.budget.max_daily_usd == 20.0

    json_file = tmp_path / "support-ops.json"
    json_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    loaded = load_bot_spec(json_file)
    assert loaded == spec


def test_load_yaml_behaviour() -> None:
    yaml_text = """
apiVersion: zenbot/v1
kind: BotSpec
metadata:
  id: yaml-bot
  name: YAML Bot
"""
    if importlib.util.find_spec("yaml") is not None:
        spec = load_bot_spec_text(yaml_text, source="bot.yaml")
        assert spec.metadata.id == "yaml-bot"
    else:
        with pytest.raises(BotSpecError, match="PyYAML"):
            load_bot_spec_text(yaml_text, source="bot.yaml")


@pytest.mark.parametrize(
    ("mutator", "err_match"),
    [
        (lambda d: d.__setitem__("apiVersion", "zenbot/v9"), "apiVersion"),
        (lambda d: d.__setitem__("kind", "Other"), "kind"),
        (lambda d: d["metadata"].__setitem__("id", "bad id!"), "metadata.id"),
        (
            lambda d: d["channels"][0].__setitem__("credentials_ref", "raw-plaintext-secret"),
            "credentials_ref",
        ),
        (lambda d: d["triggers"][0].__setitem__("schedule", ""), "schedule"),
        (lambda d: d["runtime"].__setitem__("max_turns", 0), "max_turns"),
        (lambda d: d["workspace"].__setitem__("mode", "invalid"), "workspace.mode"),
    ],
)
def test_validation_rejects_invalid_specs(mutator, err_match: str) -> None:
    data = _sample_spec_dict()
    mutator(data)
    with pytest.raises(BotSpecError, match=err_match):
        load_bot_spec_dict(data)


async def test_build_runtime_config_mapping_and_tools_deny_hook() -> None:
    spec = load_bot_spec_dict(_sample_spec_dict())
    downstream_calls: list[str] = []

    async def _next_hook(tool_call, args, tool=None):
        downstream_calls.append(getattr(tool_call, "name", str(tool_call)))

    profile, options = build_runtime_config(
        spec,
        session_path="/tmp/sess.jsonl",
        before_tool_call=_next_hook,
    )
    assert isinstance(profile, AgentProfile)
    assert isinstance(options, RuntimeOptions)
    assert options.read_only is False
    assert options.coding_scaffolding is False
    assert options.system_prompt is None
    assert profile.system_prompt_builder is not None
    assert profile.system_prompt_builder(None) == "你是研发值班助手。"
    assert options.session_path == "/tmp/sess.jsonl"
    assert options.mode == "ask"
    assert options.root == "/workspace/core-backend"
    assert options.sandbox_mode is None

    # tools_allow minus tools_deny
    assert profile.tools_allow == ("read_file", "grep", "delegate_to_bot")
    assert profile.skills is True
    assert profile.skill_filter is not None
    assert profile.skill_filter(SimpleNamespace(name="incident-triage")) is True
    assert profile.skill_filter(SimpleNamespace(name="other-skill")) is False
    assert profile.mcp is True
    assert profile.plugins is False
    assert profile.context_files is True
    if any(f.name == "mcp_servers_allow" for f in dataclasses.fields(AgentProfile)):
        assert getattr(profile, "mcp_servers_allow", None) == (
            "prometheus-readonly",
            "zen.feishu",
        )

    # tools_deny hook blocks both static and dynamic MCP/Skill tools
    assert profile.before_tool_call is not None
    blocked_static = await profile.before_tool_call(SimpleNamespace(name="bash"), {"cmd": "ls"})
    assert blocked_static is not None and blocked_static["block"] is True

    blocked_dynamic = await profile.before_tool_call(
        SimpleNamespace(name="mcp_dangerous_drop"), {}
    )
    assert blocked_dynamic is not None and blocked_dynamic["block"] is True

    allowed = await profile.before_tool_call(SimpleNamespace(name="read_file"), {"path": "README"})
    assert allowed is None
    assert downstream_calls == ["read_file"]


def test_spec_module_only_imports_app_facade() -> None:
    spec_path = Path(__file__).resolve().parents[2] / "zenagent" / "bot" / "spec.py"
    tree = ast.parse(spec_path.read_text(encoding="utf-8"))
    app_imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("zenagent.app"):
            app_imports.add(node.module)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("zenagent.app"):
                    app_imports.add(alias.name)
    assert app_imports == {"zenagent.app"}


def test_bot_spec_watcher_detects_add_update_error_and_remove(tmp_path: Path) -> None:
    bot_file = tmp_path / "ops.json"
    data = _sample_spec_dict()
    bot_file.write_text(json.dumps(data), encoding="utf-8")

    watcher = BotSpecWatcher(tmp_path)
    first = watcher.poll()
    assert len(first) == 1
    assert first[0].kind == "added"
    assert first[0].spec is not None and first[0].spec.metadata.id == "support-ops"

    # Unchanged poll returns empty
    assert watcher.poll() == []

    # Invalid update reports error but preserves last valid spec
    bot_file.write_text("{not valid json", encoding="utf-8")
    err_changes = watcher.poll()
    assert len(err_changes) == 1
    assert err_changes[0].kind == "error"
    assert watcher.specs[bot_file].metadata.id == "support-ops"

    # Valid update replaces spec
    data["metadata"]["version"] = "2.0.0"
    bot_file.write_text(json.dumps(data), encoding="utf-8")
    upd = watcher.poll()
    assert len(upd) == 1
    assert upd[0].kind == "updated"
    assert upd[0].spec is not None and upd[0].spec.metadata.version == "2.0.0"

    # Remove file
    bot_file.unlink()
    rem = watcher.poll()
    assert len(rem) == 1
    assert rem[0].kind == "removed"
    assert watcher.specs == {}
