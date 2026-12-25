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


def test_full_mode_restores_mcp_descriptions_and_schemas(monkeypatch) -> None:
    """MCP prose slims by default too; full mode is the documented way back."""
    from zenagent.mcp.client import McpTool
    from zenagent.mcp.manager import McpManager

    schema = {
        "type": "object",
        "properties": {"a": {"type": "string", "description": "第一句。" + "长" * 400}},
    }
    tool = McpTool(
        name="t", description="第一句。" + "长" * 400, input_schema=schema
    )
    manager = McpManager({})

    monkeypatch.setenv("ZENAGENT_TOOL_DOCS", "full")
    full = manager._make_tool("srv", tool)
    assert len(full.description) > 400
    assert full.parameters is schema

    monkeypatch.delenv("ZENAGENT_TOOL_DOCS")
    lean = manager._make_tool("srv", tool)
    assert len(lean.description) <= 160
    assert len(lean.parameters["properties"]["a"]["description"]) <= 160


async def test_refresh_mcp_keeps_the_roster_lean(runtime_factory) -> None:
    """A late-arriving MCP tool goes through recompose, so it is trimmed too."""
    from zenagent.agent.protocol import AgentTool

    class StubMcp:
        def tool_defs(self):
            return [
                AgentTool(
                    name="mcp__echo__echo",
                    description="第一句。" + "长" * 400,
                    parameters={"type": "object", "properties": {}},
                )
            ]

        async def retry_failed(self, *, force: bool = False):
            return []

        async def close(self):
            return None

    runtime = await runtime_factory()
    runtime.mcp = StubMcp()
    await runtime.refresh_mcp()

    arrived = next(t for t in runtime.agent.tools if t.name == "mcp__echo__echo")
    assert len(arrived.description) <= 140


async def test_recompose_preserves_custom_tools_verbatim(runtime_factory) -> None:
    """Caller-provided _custom_tools keep their exact description."""
    from zenagent.agent.protocol import AgentTool

    custom_desc = "Custom contract. " + ("detail " * 40)
    custom = AgentTool(name="custom_echo", description=custom_desc, parameters={})
    runtime = await runtime_factory()
    runtime._custom_tools = [custom]
    runtime._recompose()

    mounted = next(t for t in runtime.agent.tools if t.name == "custom_echo")
    assert mounted.description == custom_desc


#: One operative phrase per builtin tool: the clause that makes the model use
#: it correctly must survive any future tightening of SNIPPETS.
OPERATIVE_PHRASES: dict[str, str] = {
    "read_file": "unlocks edit_file",
    "read_image": "vision",
    "render_chart": "summary",
    "write_file": "read it with read_file first",
    "edit_file": "replace_all",
    "list_dir": "directory level",
    "bash": "never read files through it",
    "ssh_exec": "host id",
    "ssh_transfer": "scp",
    "wait": "wait only when the result",
    "ask": "only when the decision belongs",
    "glob": "glob pattern",
    "grep": "regex",
    "web_search": "titles, URLs",
    "fetch": "HTML stripped",
    "todo": "exact content",
    "subagent": "tier=fast|balanced|strong",
    "subagent_control": "wait only when you need",
    "swarm": "workers",
    "post_message": "@all",
    "read_board": "since/seqs/limit",
    "swarm_wait": "zero token cost",
    "read_skill": "before following it",
    "list_sessions": "all=true",
    "search_sessions": "escalate include",
    "read_session": "thinking is never included",
    "automations": "scheduled tasks",
    "automation_edit": "prompt and schedule",
    "desktop": "action=help",
    "checkpoint": "rewind(report)",
    "rewind": "last checkpoint",
    "github": "op=pr_view",
    "lsp": "action=diagnostics",
    "memory": "action=read",
    "memory_write": "search before adding",
}


def test_every_snippet_keeps_its_operative_phrase() -> None:
    missing = sorted(
        name
        for name, phrase in OPERATIVE_PHRASES.items()
        if phrase.lower() not in SNIPPETS[name].lower()
    )
    assert not missing, missing
    assert set(OPERATIVE_PHRASES) == set(SNIPPETS)
