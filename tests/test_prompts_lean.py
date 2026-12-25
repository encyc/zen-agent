"""The default prompt shows one line per tool (``prompts/lean.py``).

Pi parity, not a size contest: every builtin tool keeps the clause that makes
the model use it correctly, and nothing else. ``ZENAGENT_TOOL_DOCS=full``
restores the full blocks (``blocks/tools/*.md``) for anyone who needs them.
"""

from __future__ import annotations

from prompt_fixtures import golden_tools

from zenagent.agent.protocol import AgentTool
from zenagent.prompts.lean import (
    SNIPPETS,
    first_sentence,
    lean_description,
    lean_tools,
)
from zenagent.prompts.spec import TOOL_BLOCK_NAMES


def test_every_builtin_tool_has_a_snippet() -> None:
    assert set(TOOL_BLOCK_NAMES) <= set(SNIPPETS)


def test_snippets_are_one_terse_line() -> None:
    for name, text in SNIPPETS.items():
        assert "\n" not in text, name
        assert 10 <= len(text) <= 140, (name, len(text))


def test_snippets_keep_the_operative_clause() -> None:
    assert "read" in SNIPPETS["read_file"].lower()
    assert "read" in SNIPPETS["write_file"].lower()  # read-before-write gate
    assert "tier" in SNIPPETS["subagent"].lower()


def test_first_sentence_handles_chinese_and_caps() -> None:
    assert first_sentence("第一句。第二句。", limit=140) == "第一句。"
    assert len(first_sentence("x" * 400, limit=140)) == 140
    assert first_sentence("短", limit=140) == "短"


def test_lean_tools_only_changes_description() -> None:
    tools = golden_tools()
    slim = lean_tools(tools)
    assert [t.name for t in slim] == [t.name for t in tools]
    for before, after in zip(tools, slim):
        assert after.parameters is before.parameters
        assert after.execute is before.execute
        assert len(after.description) <= 140
        if before.name in SNIPPETS:
            assert after.description == SNIPPETS[before.name]


def test_unknown_tool_falls_back_to_first_sentence() -> None:
    tool = AgentTool(
        name="mcp__x__y", description="第一句。" + "长" * 400, parameters={}
    )
    assert lean_tools([tool])[0].description == first_sentence(tool.description, 140)
    assert lean_description("mcp__x__y", tool.description) == first_sentence(
        tool.description, 140
    )


def test_full_mode_is_verbatim(monkeypatch) -> None:
    monkeypatch.setenv("ZENAGENT_TOOL_DOCS", "full")
    tools = golden_tools()
    assert [t.description for t in lean_tools(tools)] == [
        t.description for t in tools
    ]


async def test_recompose_applies_lean_descriptions(runtime_factory) -> None:
    """The trim rides on recompose, so every path that rebuilds tools gets it."""
    runtime = await runtime_factory()
    names = {tool.name for tool in runtime.agent.tools}
    assert "read_file" in names
    for tool in runtime.agent.tools:
        assert len(tool.description) <= 140, tool.name
