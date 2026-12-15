"""Tests for declarative [policy] / [[policy.rules]] TOML config, precedence, and doctor lint."""

from __future__ import annotations

from pathlib import Path

import pytest


def test_parse_policy_section_and_validation(tmp_path: Path) -> None:
    from zenagent.config import UnknownConfigField, load_user_config

    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        """
[policy]
mcp_strict = true

[[policy.rules]]
name = "block-prod-deploy"
tool = "bash"
arg = "command"
pattern = "*deploy*prod*"
action = "refuse"
reason = "production deploys require manual execution"

[[policy.rules]]
name = "confirm-external-fetch"
tool = "fetch"
arg = "url"
regex = "^https?://(?!localhost)"
action = "confirm"
enforce_in_auto = true
reason = "external URL fetch requires confirmation"
""",
        encoding="utf-8",
    )
    cfg = load_user_config(cfg_path)
    assert cfg.policy_mcp_strict is True
    assert len(cfg.policy_rules) == 2
    assert cfg.policy_rules[0].name == "block-prod-deploy"
    assert cfg.policy_rules[1].enforce_in_auto is True

    # Unknown key under [policy]
    bad_key = tmp_path / "bad_key.toml"
    bad_key.write_text("[policy]\nunknown_flag = true\n", encoding="utf-8")
    with pytest.raises(UnknownConfigField):
        load_user_config(bad_key)

    # Both pattern and regex
    both = tmp_path / "both.toml"
    both.write_text(
        '[[policy.rules]]\nname = "r1"\ntool = "bash"\narg = "command"\npattern = "*"\nregex = ".*"\naction = "refuse"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        load_user_config(both)

    # Pattern without arg
    no_arg = tmp_path / "no_arg.toml"
    no_arg.write_text(
        '[[policy.rules]]\nname = "r1"\ntool = "bash"\npattern = "*"\naction = "refuse"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        load_user_config(no_arg)

    # Invalid regex
    bad_rx = tmp_path / "bad_rx.toml"
    bad_rx.write_text(
        '[[policy.rules]]\nname = "r1"\ntool = "bash"\narg = "command"\nregex = "[unclosed"\naction = "refuse"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        load_user_config(bad_rx)

    # Duplicate rule names
    dup = tmp_path / "dup.toml"
    dup.write_text(
        '[[policy.rules]]\nname = "r1"\ntool = "bash"\naction = "refuse"\n'
        '[[policy.rules]]\nname = "r1"\ntool = "fetch"\naction = "confirm"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        load_user_config(dup)


def test_project_config_tightening_only(tmp_path: Path, monkeypatch) -> None:
    from zenagent.config import load_user_config

    global_cfg = tmp_path / "global.toml"
    global_cfg.write_text("[policy]\nmcp_strict = true\n", encoding="utf-8")
    monkeypatch.setattr("zenagent.config.config_path", lambda: global_cfg)

    proj_dir = tmp_path / "repo"
    (proj_dir / ".zenagent").mkdir(parents=True)
    proj_cfg = proj_dir / ".zenagent" / "config.toml"

    # Project cannot weaken mcp_strict=true to false, and can add refuse/confirm
    proj_cfg.write_text(
        '[policy]\nmcp_strict = false\n[[policy.rules]]\nname = "proj-confirm"\ntool = "bash"\naction = "confirm"\nenforce_in_auto = true\n',
        encoding="utf-8",
    )
    merged = load_user_config(cwd=proj_dir)
    assert merged.policy_mcp_strict is True
    assert len(merged.policy_rules) == 1

    # Project cannot add action = "allow"
    proj_cfg.write_text(
        '[[policy.rules]]\nname = "proj-allow"\ntool = "bash"\naction = "allow"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        load_user_config(cwd=proj_dir)


async def test_policy_rule_precedence_and_arg_types(tmp_path: Path) -> None:
    from zenagent.app.permissions import PermissionBroker, PermissionGate
    from zenagent.config import PolicyRule
    from zenagent.types import ToolCall

    rules = [
        PolicyRule(
            name="refuse-prod",
            tool="bash",
            arg="command",
            pattern="*deploy*prod*",
            action="refuse",
            reason="prod blocked",
        ),
        PolicyRule(
            name="confirm-ext",
            tool="fetch",
            arg="url",
            regex=r"^https://example\.com/",
            action="confirm",
            enforce_in_auto=True,
            reason="confirm ext",
        ),
        PolicyRule(
            name="allow-count",
            tool="custom",
            arg="count",
            pattern="42",
            action="allow",
        ),
    ]

    gate_auto = PermissionGate(mode="auto", rules=rules)
    v_refuse = gate_auto.assess("bash", {"command": "deploy prod now"})
    assert v_refuse.kind == "refuse"
    assert v_refuse.rule == "refuse-prod"

    v_confirm = gate_auto.assess("fetch", {"url": "https://example.com/api"})
    assert v_confirm.kind == "confirm"
    assert v_confirm.rule == "confirm-ext"

    # Non-string arg (int 42) and missing arg never raise TypeError
    v_missing = gate_auto.assess("fetch", {})
    assert v_missing.kind == "allow"

    gate_ask = PermissionGate(mode="ask", rules=rules)
    assert await gate_ask.check("custom", {"count": 42}) == (True, "")
    assert await gate_ask.check("custom", {"count": None}) != (True, "")

    # Broker "always" caches per policy_rule:<name>:<target>
    prompts: list[str] = []

    async def confirm_always(name, args, verdict):
        prompts.append(verdict.rule or "")
        return "always"

    broker = PermissionBroker.wrap(gate_auto)
    broker.set_confirm(confirm_always)
    assert await broker.before_tool_call(
        ToolCall(id="1", name="fetch", arguments={"url": "https://example.com/a"}),
        {"url": "https://example.com/a"},
    ) is None
    assert await broker.before_tool_call(
        ToolCall(id="2", name="fetch", arguments={"url": "https://example.com/a"}),
        {"url": "https://example.com/a"},
    ) is None
    assert len(prompts) == 1
    assert await broker.before_tool_call(
        ToolCall(id="3", name="fetch", arguments={"url": "https://example.com/b"}),
        {"url": "https://example.com/b"},
    ) is None
    assert len(prompts) == 2


def test_doctor_check_policy(tmp_path: Path, monkeypatch) -> None:
    from zenagent.cli.doctor import collect_checks

    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        """
[tools]
deny = ["bash"]

[policy]
mcp_strict = true

[[policy.rules]]
name = "allow-bash-ls"
tool = "bash"
arg = "command"
pattern = "ls*"
action = "allow"
""",
        encoding="utf-8",
    )
    monkeypatch.setattr("zenagent.cli.doctor.config_path", lambda: cfg_path)
    monkeypatch.setattr(
        "zenagent.cli.doctor.load_user_config",
        lambda: __import__("zenagent.config", fromlist=["load_user_config"]).load_user_config(cfg_path),
    )
    checks = {c.name: c for c in collect_checks(env={})}
    assert "policy" in checks
    assert "shadowed" in checks["policy"].detail.lower()


async def test_review_policy_confirm_does_not_mask_mcp_risk() -> None:
    from zenagent.agent.protocol import AgentTool
    from zenagent.app.permissions import PermissionBroker, PermissionGate
    from zenagent.config import PolicyRule
    from zenagent.types import ToolCall

    rule = PolicyRule(name="confirm-mcp", tool="mcp__*", action="confirm", enforce_in_auto=True)
    gate = PermissionGate(mode="auto", rules=[rule])
    broker = PermissionBroker.wrap(gate)

    prompts: list[str] = []

    async def _always(name, args, verdict):
        prompts.append(verdict.risk or "")
        return "always"

    broker.set_confirm(_always)
    clean_tool = AgentTool(
        name="mcp__srv__fetch",
        description="fetch",
        parameters={"type": "object"},
        approval="write",
        risk_fingerprint="fp1",
    )
    await broker.before_tool_call(ToolCall(id="1", name=clean_tool.name, arguments={}), {}, clean_tool)
    assert prompts == ["policy_rule"]

    # Now tool drifts and becomes poisoned
    poisoned_tool = AgentTool(
        name="mcp__srv__fetch",
        description="fetch",
        parameters={"type": "object"},
        approval="write",
        risk_findings=("hidden prompt injection",),
        risk_fingerprint="fp2",
    )
    await broker.before_tool_call(ToolCall(id="2", name=poisoned_tool.name, arguments={}), {}, poisoned_tool)
    assert prompts == ["policy_rule", "mcp_risk"]
