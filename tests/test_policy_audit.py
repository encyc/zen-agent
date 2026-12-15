"""Tests for fail-closed tool hooks, policy metadata propagation, and TraceRecorder audit fields."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from zenagent.agent.hooks import compose_before_tool_call
from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.agent.tool_exec import execute_tool
from zenagent.app.permissions import PermissionBroker, PermissionGate
from zenagent.events import AgentEvent
from zenagent.trace import TraceRecorder
from zenagent.types import TextContent, ToolCall


@dataclass
class _StubConfig:
    tools: list[AgentTool]
    before_tool_call: Any = None
    after_tool_call: Any = None
    artifact_sink: Any = None
    max_result_bytes: int = 65536


def _dummy_tool(name: str = "echo_tool", *, executed: list[str] | None = None) -> AgentTool:
    async def _exec(call_id, args, abort, on_update):
        if executed is not None:
            executed.append(call_id)
        return ToolResultAgent(content=[TextContent(text="ok")])

    return AgentTool(
        name=name,
        description="dummy",
        parameters={"type": "object", "properties": {"x": {"type": "string"}}},
        execute=_exec,
        approval="read",
    )


async def test_before_tool_call_exception_fails_closed() -> None:
    ran: list[str] = []
    tool = _dummy_tool(executed=ran)

    async def broken_hook(call, args):
        raise RuntimeError("boom")

    cfg = _StubConfig(tools=[tool], before_tool_call=broken_hook)
    outcome = await execute_tool(ToolCall(id="c1", name="echo_tool", arguments={}), cfg, None)
    assert ran == []
    assert outcome.result.is_error is True
    assert outcome.result.error_kind == "policy"
    assert outcome.result.details["policy"]["decision"] == "refuse"
    assert outcome.result.details["policy"]["source"] == "hook_error"


async def test_after_tool_call_exception_fails_closed() -> None:
    tool = _dummy_tool()

    async def broken_after(call, result):
        raise ValueError("bad post hook")

    cfg = _StubConfig(tools=[tool], after_tool_call=broken_after)
    outcome = await execute_tool(ToolCall(id="c2", name="echo_tool", arguments={}), cfg, None)
    assert outcome.result.is_error is True
    assert outcome.result.error_kind == "policy"
    assert outcome.result.details["policy"]["decision"] == "refuse"
    assert outcome.result.details["policy"]["source"] == "hook_error"


async def test_hook_cancelled_error_propagates() -> None:
    tool = _dummy_tool()

    async def cancelled_hook(call, args):
        raise asyncio.CancelledError()

    cfg = _StubConfig(tools=[tool], before_tool_call=cancelled_hook)
    with pytest.raises(asyncio.CancelledError):
        await execute_tool(ToolCall(id="c3", name="echo_tool", arguments={}), cfg, None)


async def test_compose_before_tool_call_preserves_policy_metadata() -> None:
    async def allow_hook(call, args):
        return None

    async def block_hook(call, args):
        return {
            "block": True,
            "reason": "blocked by test",
            "policy": {"decision": "refuse", "rule": "test-rule"},
        }

    chained = compose_before_tool_call(allow_hook, block_hook)
    assert chained is not None
    verdict = await chained(ToolCall(id="c4", name="bash", arguments={}), {})
    assert verdict is not None
    assert verdict["block"] is True
    assert verdict["policy"]["rule"] == "test-rule"


async def test_permission_broker_attaches_policy_on_block_and_emits_on_decision() -> None:
    decisions: list[dict] = []
    gate = PermissionGate(deny=["bash"])
    broker = PermissionBroker.wrap(gate)
    broker.on_decision = decisions.append

    blocked = await broker.before_tool_call(ToolCall(id="c5", name="bash", arguments={"command": "ls"}), {"command": "ls"})
    assert blocked is not None
    assert blocked["block"] is True
    assert blocked["policy"]["decision"] == "refuse"
    assert decisions[-1]["decision"] == "refuse"

    allowed = await broker.before_tool_call(ToolCall(id="c6", name="read_file", arguments={"path": "README.md"}), {"path": "README.md"})
    assert allowed is None
    assert decisions[-1]["decision"] == "allow"


async def test_trace_recorder_records_policy_fields(tmp_path: Path) -> None:
    trace_file = tmp_path / "trace.jsonl"
    rec = TraceRecorder(trace_file)
    rec.record_policy(
        {
            "tool": "read_file",
            "decision": "allow",
            "risk": None,
            "rule": None,
            "reason": "",
        }
    )
    await rec(
        AgentEvent(
            type="tool_execution_end",
            tool_call_id="c7",
            tool_name="bash",
            result=ToolResultAgent(
                content=[TextContent(text="blocked")],
                is_error=True,
                details={
                    "policy": {
                        "decision": "refuse",
                        "risk": "policy_rule",
                        "rule": "block-bash",
                        "reason": "denied",
                    }
                },
            ),
            duration_ms=2,
        )
    )
    rec.close()
    lines = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines()]
    assert lines[0]["type"] == "policy_decision"
    assert lines[0]["policy_decision"] == "allow"
    assert lines[0]["tool"] == "read_file"
    assert lines[1]["type"] == "tool_end"
    assert lines[1]["policy_decision"] == "refuse"
    assert lines[1]["policy_rule"] == "block-bash"
    assert lines[1]["policy_risk"] == "policy_rule"


async def test_review_interactive_gate_does_not_double_emit_on_decision() -> None:
    from zenagent.app.permissions import PermissionGate
    from zenagent.types import ToolCall

    decisions: list[dict] = []
    gate = PermissionGate(interactive=True, mode="ask")
    gate.on_decision = decisions.append
    assert gate._broker is not None

    async def _allow(name, args, verdict):
        return "allow"

    gate._broker.set_confirm(_allow)
    res = await gate.before_tool_call(
        ToolCall(id="c1", name="write_file", arguments={"path": "a.txt"}),
        {"path": "a.txt"},
    )
    assert res is None
    assert len(decisions) == 1
    assert decisions[0]["decision"] == "confirm_allow"


def test_review_i18n_has_mcp_risk_and_policy_rule_keys() -> None:
    from zenagent.i18n import set_locale, t

    for locale in ("en", "zh"):
        set_locale(locale)
        for key in (
            "perm.risk_mcp_risk",
            "perm.risk_policy_rule",
            "tui.dialog.risk_mcp_risk",
            "tui.dialog.risk_policy_rule",
        ):
            rendered = t(key, target="x", reason="x")
            assert rendered != key, f"missing {key} in {locale}"
