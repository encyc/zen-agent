"""Budget gate: every block and every tool description stays within §6.3."""

from __future__ import annotations

from pathlib import Path

from prompt_fixtures import CONFIGS, CWD, golden_tools

from zenagent.mcp.builtin import COMPUTE_USE_VERSION
from zenagent.prompts import BLOCKS, PromptContext, compose_system
from zenagent.prompts.registry import read_block
from zenagent.prompts.spec import (
    PROMPT_VERSION,
    TOOL_BUDGET_CHARS,
    TOOL_TOTAL_BUDGET_CHARS,
    TOTAL_BUDGET_CHARS,
)
from zenagent.skills import build_skill_tool, format_skill_entries
from zenagent.subagent.config import SubagentRuntimeConfig
from zenagent.subagent.tools import build_subagent_tools
from zenagent.swarm.tools import build_swarm_tools
from zenagent.tools.desktop import build_desktop_tool
from zenagent.tools.sessions import build_session_tools
from zenagent.tools.todo import build_todo_tool


def test_template_budgets_hold() -> None:
    for block_id, spec in BLOCKS.items():
        if block_id.startswith("tool."):
            continue
        assert len(read_block(block_id)) <= spec.budget_chars, block_id


def test_tool_budgets_hold() -> None:
    tools = golden_tools()
    tools.append(build_todo_tool(None))
    sub = build_subagent_tools(
        model=None, base_tools=[], get_config=lambda: SubagentRuntimeConfig()
    )
    tools.extend([sub.subagent, sub.control])
    tools.extend(build_swarm_tools(None, caller="coordinator"))  # type: ignore[arg-type]
    tools.append(build_skill_tool([]))
    tools.extend(build_session_tools(Path("/repo")))
    tools.append(build_desktop_tool(lambda: None, version=COMPUTE_USE_VERSION))
    total = 0
    for tool in tools:
        assert len(tool.description) <= TOOL_BUDGET_CHARS, tool.name
        total += len(tool.description)
    assert total <= TOOL_TOTAL_BUDGET_CHARS


def test_composed_prompt_stays_within_budgets() -> None:
    cfg = CONFIGS["plan"]
    rendered = compose_system(
        PromptContext(
            cwd=CWD,
            tool_names=cfg.tool_names,
            mode=cfg.mode,
            context_text=cfg.context_text,
            skill_entries=format_skill_entries(list(cfg.skills)),
            extension_fragments=cfg.extension_fragments,
        )
    )
    # Data-driven blocks (skills entries, context text, transcript) are bounded
    # by their own caps, not by the block template budget; the template check
    # above covers them. Here we check the fixed blocks and the total ceiling.
    data_driven = {
        "skills",
        "context_files",
        "compact.summary",
        "compact.result",
        "memory_index",  # bounded by MAX_INDEX_CHARS; pinned by its own test below
    }
    for block in rendered.blocks:
        spec = BLOCKS.get(block.id)
        if spec is not None and block.id not in data_driven:
            assert block.chars <= spec.budget_chars, block.id
    assert len(rendered.text) <= TOTAL_BUDGET_CHARS


def test_memory_index_block_stays_within_its_spec_budget(tmp_path) -> None:
    """A full library with long titles must not outgrow the block's budget."""
    from zenagent.agent.memory_store import MemoryStore, format_memory_index

    store = MemoryStore(tmp_path)
    for i in range(64):
        store.write_entry(title=("长" * 76) + f"{i:04d}", body="b", source="s")
    rendered = compose_system(
        PromptContext(
            cwd=CWD,
            tool_names=CONFIGS["plan"].tool_names,
            memory_index=format_memory_index(store),
        )
    )
    block = next(b for b in rendered.blocks if b.id == "memory_index")
    assert block.chars <= BLOCKS["memory_index"].budget_chars


def test_prompt_version_is_current() -> None:
    assert PROMPT_VERSION
    assert all(spec.version == PROMPT_VERSION for spec in BLOCKS.values())


def test_no_mandated_process_ritual_in_system_prompt() -> None:
    """The base prompt states facts and one closing line, not a procedure.

    2026-12-25: the six mandatory rules (Exploration/Act/Decide/Ask/History/
    Delegation) and the "3+ steps → call todo first" line made every session
    read like a status report; Pi's whole rule list is one sentence.
    """
    cfg = CONFIGS["default-11"]
    text = compose_system(
        PromptContext(cwd=CWD, tool_names=cfg.tool_names, mode=cfg.mode)
    ).text
    for banned in (
        "Decide:",
        "Ask:",
        "Delegation:",
        "Exploration:",
        "Act:",
        "History:",
        "call todo with the plan",
    ):
        assert banned not in text, banned
    assert "Be concise in your responses." in text


def _default_roster():
    """The 25 tools a default session mounts in ``skills_recompose.recompose``.

    Excludes opt-in tools (``swarm``, ``desktop``, ``memory``, ``ssh``, MCP)
    and always includes ``GITHUB`` directly so the test does not depend on
    whether ``gh`` is installed on the runner.
    """
    from zenagent.app.commands.rewind import RewindState, build_checkpoint_tools
    from zenagent.skills import build_skill_tool
    from zenagent.subagent.config import SubagentRuntimeConfig
    from zenagent.subagent.tools import build_subagent_tools
    from zenagent.tools import base_tools
    from zenagent.tools.ask import build_ask_tool
    from zenagent.tools.github import GITHUB
    from zenagent.tools.lsp import build_lsp_tool

    tools = base_tools(build_ask_tool(lambda: None), session_root=Path("/repo"))
    tools.extend(build_checkpoint_tools(lambda: None, RewindState()))
    tools.append(GITHUB)
    tools.append(build_lsp_tool())
    tools.append(build_todo_tool(None))
    sub = build_subagent_tools(
        model=None, base_tools=[], get_config=lambda: SubagentRuntimeConfig()
    )
    tools.extend([sub.subagent, sub.control])
    tools.append(build_skill_tool([]))
    return tools


def test_harness_prompt_tokens_stay_within_budget() -> None:
    """The prompt the harness owns — text and tool schemas — only ratchets down.

    Measured 2026-12-25 for the real 25-tool default roster: text 886,
    schemas 2,695. Before the lean default: text ~4,700, schemas ~3,000,
    plus 25k of MCP prose.
    """
    import json

    from zenagent.prompts.lean import lean_tools
    from zenagent.prompts.registry import read_block
    from zenagent.prompts.spec import (
        HARNESS_PROMPT_TOKEN_BUDGET,
        SYSTEM_BLOCK_ORDER,
        TOOL_SCHEMA_TOKEN_BUDGET,
    )
    from zenagent.providers.limits import estimate_text_tokens

    tools = lean_tools(_default_roster())
    text_tokens = sum(estimate_text_tokens(read_block(b)) for b in SYSTEM_BLOCK_ORDER)
    text_tokens += sum(estimate_text_tokens(t.description) for t in tools)
    schema_tokens = sum(estimate_text_tokens(json.dumps(t.parameters)) for t in tools)
    assert text_tokens <= HARNESS_PROMPT_TOKEN_BUDGET, text_tokens
    assert schema_tokens <= TOOL_SCHEMA_TOKEN_BUDGET, schema_tokens
