"""Tests for zenagent.subagent.policy."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from zenagent.agent.protocol import AgentTool
from zenagent.providers.catalog import CompatFlags, Cost, Model
from zenagent.subagent.policy import (
    assemble_child_spec,
    child_allowed,
    child_tool_names,
    wrap_worktree_gate,
)


def _tool(name: str, approval: str = "read") -> AgentTool:
    async def _exec(tool_call_id, args, abort, on_update):  # pragma: no cover
        raise NotImplementedError

    return AgentTool(
        name=name,
        description=name,
        parameters={"type": "object", "properties": {}},
        execute=_exec,
        approval=approval,
    )


def test_subagent_and_subagent_control_denied_to_children_in_all_modes():
    sub = _tool("subagent", approval="read")
    ctrl = _tool("subagent_control", approval="read")
    read = _tool("read_file", approval="read")
    write = _tool("write_file", approval="write")
    mem = _tool("memory_write", approval="write")

    for auto in (False, True):
        assert child_allowed(sub, auto=auto) is False
        assert child_allowed(ctrl, auto=auto) is False
        assert child_allowed(mem, auto=auto) is False
        assert child_allowed(read, auto=auto) is True

    assert child_allowed(write, auto=False) is False
    assert child_allowed(write, auto=True) is True
    names = child_tool_names([sub, ctrl, read, write], auto=True)
    assert names == {"read_file", "write_file"}


async def test_wrap_worktree_gate_blocks_writes_outside_root(tmp_path: Path):
    wt = tmp_path / "wt"
    wt.mkdir()
    outside = tmp_path / "outside.txt"
    called: list[dict] = []

    async def parent_gate(tool_call, args, tool=None):
        called.append(args)

    gate = wrap_worktree_gate(parent_gate, wt)

    @dataclass
    class _Call:
        name: str

    blocked = await gate(_Call(name="write_file"), {"path": str(outside)})
    assert isinstance(blocked, dict)
    assert blocked["block"] is True
    assert not called

    allowed = await gate(_Call(name="write_file"), {"path": "inside.txt"})
    assert allowed is None
    assert len(called) == 1
    assert called[0]["path"] == str((wt / "inside.txt").resolve())


def test_assemble_child_spec_plain(tmp_path: Path):
    model = Model(
        id="mock-model",
        provider="openai",
        api="openai-completions",
        base_url="http://localhost",
        context_window=8192,
        max_tokens=1024,
        reasoning=False,
        cost=Cost(),
        compat=CompatFlags(),
    )
    spec = assemble_child_spec(
        model=model,
        api_key="k",
        thinking="off",
        base_tools=[_tool("read_file"), _tool("subagent"), _tool("write_file", "write")],
        auto=False,
        cwd=tmp_path,
    )
    assert [t.name for t in spec.child_tools] == ["read_file"]
    assert spec.model.id == "mock-model"
    assert "read_file" in spec.system_prompt
