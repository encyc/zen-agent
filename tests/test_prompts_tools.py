"""Tool description blocks: coverage, no orphans, and golden parity.

The descriptions are the largest fixed prompt surface; moving them into blocks
must not change a single character the model sees.
"""

from __future__ import annotations

import json
from pathlib import Path

from prompt_fixtures import SKILLS, TOOL_GOLDEN_NAMES, golden_tools

from zenagent.mcp.builtin import COMPUTE_USE_VERSION
from zenagent.prompts import BLOCKS, TOOL_BLOCK_NAMES, tool_description
from zenagent.skills import build_skill_tool
from zenagent.subagent.config import SubagentRuntimeConfig
from zenagent.subagent.tools import build_subagent_tools
from zenagent.swarm.tools import build_swarm_tools
from zenagent.tools.desktop import build_desktop_tool
from zenagent.tools.sessions import build_session_tools
from zenagent.tools.ssh import build_ssh_tools
from zenagent.tools.todo import build_todo_tool

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "golden" / "prompts"
TOOLS_DIR = ROOT / "zenagent" / "prompts" / "blocks" / "tools"


def _golden() -> dict:
    return json.loads((GOLDEN / "tools.json").read_text(encoding="utf-8"))


def test_tool_blocks_cover_every_tool() -> None:
    assert set(TOOL_BLOCK_NAMES) == set(TOOL_GOLDEN_NAMES)
    for name in TOOL_BLOCK_NAMES:
        assert (TOOLS_DIR / f"{name}.md").is_file(), name


def test_no_orphan_tool_blocks() -> None:
    on_disk = {path.stem for path in TOOLS_DIR.glob("*.md")}
    registered = {
        block_id.removeprefix("tool.")
        for block_id in BLOCKS
        if block_id.startswith("tool.")
    }
    assert on_disk == registered


def test_tool_descriptions_match_golden() -> None:
    golden = _golden()
    tools = golden_tools()
    tools.append(build_todo_tool(None))
    sub = build_subagent_tools(
        model=None, base_tools=[], get_config=lambda: SubagentRuntimeConfig()
    )
    tools.extend([sub.subagent, sub.control])
    tools.extend(build_swarm_tools(None, caller="coordinator"))  # type: ignore[arg-type]
    tools.append(build_skill_tool(list(SKILLS)))
    tools.extend(build_session_tools(Path("/repo")))
    tools.append(build_desktop_tool(lambda: None, version=COMPUTE_USE_VERSION))
    tools.extend(build_ssh_tools())
    for tool in tools:
        assert tool.description == golden[tool.name]["text"], tool.name


def test_read_file_constants_flow_into_block() -> None:
    from zenagent.tools.fs import DEFAULT_READ_LIMIT, MAX_READ_LIMIT

    rendered = tool_description(
        "read_file",
        default_read_limit=str(DEFAULT_READ_LIMIT),
        max_read_limit=str(MAX_READ_LIMIT),
    )
    assert rendered == _golden()["read_file"]["text"]


def test_read_skill_count_flows_into_block() -> None:
    """The roster is not duplicated into the tool description any more."""
    assert tool_description("read_skill", skill_count="2") == _golden()["read_skill"][
        "text"
    ]
    assert "alpha" not in tool_description("read_skill", skill_count="2")


def test_subagent_child_system_prompt_comes_from_block() -> None:
    from zenagent.prompts import render
    from zenagent.prompts.registry import read_block

    rendered = render(
        read_block("subagent_child_system"),
        {"child_tools": "read_file, grep"},
    )

    assert rendered.startswith("You are a delegated subagent inside a coding agent")
    assert "Your tools: read_file, grep." in rendered
    assert "file scope" in rendered  # parallel siblings share the tree
    assert "list the files you created or changed" in rendered
    assert "checkpoint" in rendered  # budget-cut runs must still return output
    assert "nothing here bounds how many turns you may take" in rendered
    assert "{{child_tools}}" not in rendered
