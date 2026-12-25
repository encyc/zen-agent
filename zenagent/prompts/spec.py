"""Block metadata for the prompt subsystem.

Content lives in Markdown files under ``zenagent/prompts/blocks/``; this module
is the typed index: stable ids, versions, cache class, hard character budgets
and the variables each template declares. Adding a block means adding a file
*and* an entry here — deliberate, so the registry can be validated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

__all__ = [
    "BLOCKS",
    "HARNESS_PROMPT_TOKEN_BUDGET",
    "PROMPT_VERSION",
    "SYSTEM_BLOCK_ORDER",
    "TOOL_BLOCK_NAMES",
    "TOOL_BUDGET_CHARS",
    "TOOL_SCHEMA_TOKEN_BUDGET",
    "TOOL_TOTAL_BUDGET_CHARS",
    "TOTAL_BUDGET_CHARS",
    "BlockSpec",
]

#: Bumped whenever block content changes; recorded in eval reports and the
#: prompt CHANGELOG.
PROMPT_VERSION = "2026-12-25.1"

CacheClass = Literal["stable", "session", "volatile"]


@dataclass(frozen=True)
class BlockSpec:
    """One rendered prompt block."""

    id: str
    path: str
    version: str
    cache_class: CacheClass
    budget_chars: int
    required_vars: tuple[str, ...] = ()
    optional: bool = False


BLOCKS: dict[str, BlockSpec] = {
    "system.identity": BlockSpec(
        id="system.identity",
        path="system/identity.md",
        version=PROMPT_VERSION,
        cache_class="stable",
        budget_chars=120,
    ),
    "system.environment": BlockSpec(
        id="system.environment",
        path="system/environment.md",
        version=PROMPT_VERSION,
        cache_class="stable",
        # 244 -> 270: replacing `task` with `subagent, subagent_control` in the
        # rendered tool roster grows the environment block by 22 chars.
        budget_chars=270,
        required_vars=("cwd", "tool_list"),
    ),
    "system.tool_policy": BlockSpec(
        id="system.tool_policy",
        path="system/tool_policy.md",
        version=PROMPT_VERSION,
        cache_class="stable",
        # 1320 -> 190 (2026-12-25.1): the six mandatory process rules
        # (Exploration/Act/Decide/Ask/History/Delegation) left the base prompt;
        # what remains is the two-line tool choice rule, like Pi's rule list.
        # The word ceiling in tests/test_todo.py dropped 320 -> 100 with it.
        budget_chars=190,
        optional=True,
    ),
    "system.tool_policy_parallel": BlockSpec(
        id="system.tool_policy_parallel",
        path="system/tool_policy_parallel.md",
        version=PROMPT_VERSION,
        cache_class="stable",
        budget_chars=120,
        optional=True,
    ),
    "system.closing": BlockSpec(
        id="system.closing",
        path="system/closing.md",
        version=PROMPT_VERSION,
        cache_class="stable",
        # 100 -> 40 (2026-12-25.1): the old closing asked the model to explain
        # what it did when finished, which made every turn end in a report;
        # Pi's rule is one sentence and so is this.
        budget_chars=40,
        optional=True,
    ),
    "system.subagent_router": BlockSpec(
        id="system.subagent_router",
        path="system/subagent_router.md",
        version=PROMPT_VERSION,
        cache_class="session",
        budget_chars=700,
        optional=True,
    ),
    "plan_mode": BlockSpec(
        id="plan_mode",
        path="plan_mode.md",
        version=PROMPT_VERSION,
        cache_class="session",
        budget_chars=700,
        optional=True,
    ),
    "auto_mode": BlockSpec(
        id="auto_mode",
        path="auto_mode.md",
        version=PROMPT_VERSION,
        cache_class="session",
        budget_chars=700,
        optional=True,
    ),
    "context_files": BlockSpec(
        id="context_files",
        path="context_files.md",
        version=PROMPT_VERSION,
        cache_class="volatile",
        budget_chars=160,
        required_vars=("context_text",),
        optional=True,
    ),
    "skills": BlockSpec(
        id="skills",
        path="skills.md",
        version=PROMPT_VERSION,
        cache_class="session",
        budget_chars=120,
        required_vars=("entries",),
        optional=True,
    ),
    "ssh_hosts": BlockSpec(
        id="ssh_hosts",
        path="ssh_hosts.md",
        version=PROMPT_VERSION,
        cache_class="session",
        budget_chars=1500,
        required_vars=("entries",),
        optional=True,
    ),
    "compact.system": BlockSpec(
        id="compact.system",
        path="compact_system.md",
        version=PROMPT_VERSION,
        cache_class="session",
        budget_chars=200,
    ),
    "compact.summary": BlockSpec(
        id="compact.summary",
        path="compact_summary.md",
        version=PROMPT_VERSION,
        cache_class="volatile",
        budget_chars=1600,
        required_vars=("transcript",),
    ),
    "compact.update": BlockSpec(
        id="compact.update",
        path="compact_update.md",
        version=PROMPT_VERSION,
        cache_class="volatile",
        budget_chars=1600,
        required_vars=("previous_summary", "transcript"),
    ),
    "subagent_child_system": BlockSpec(
        id="subagent_child_system",
        path="subagent_child_system.md",
        version=PROMPT_VERSION,
        cache_class="stable",
        budget_chars=1100,
        required_vars=("child_tools",),
    ),
    "swarm_coordinator": BlockSpec(
        id="swarm_coordinator",
        path="swarm_coordinator.md",
        version=PROMPT_VERSION,
        cache_class="session",
        budget_chars=3600,
        required_vars=("title_line", "roster_block", "model_choice_guidance"),
        optional=True,
    ),
    "swarm_worker": BlockSpec(
        id="swarm_worker",
        path="swarm_worker.md",
        version=PROMPT_VERSION,
        cache_class="session",
        budget_chars=1400,
        required_vars=(
            "member_name",
            "owner",
            "depth",
            "workspace_detail",
            "brief",
            "helper_tier_note",
        ),
        optional=True,
    ),
    "compact.result": BlockSpec(
        id="compact.result",
        path="compact_result.md",
        version=PROMPT_VERSION,
        cache_class="volatile",
        budget_chars=40,
        required_vars=("summary",),
    ),
    # Session naming: its own second provider call, never part of the system
    # prompt, so the cache class only records provenance.
    "title.system": BlockSpec(
        id="title.system",
        path="title_system.md",
        version=PROMPT_VERSION,
        cache_class="stable",
        budget_chars=400,
    ),
    "title.user": BlockSpec(
        id="title.user",
        path="title_user.md",
        version=PROMPT_VERSION,
        cache_class="stable",
        budget_chars=200,
        required_vars=("prompt",),
    ),
    "memory_index": BlockSpec(
        id="memory_index",
        path="memory_index.md",
        version=PROMPT_VERSION,
        cache_class="session",
        # The rendered block carries the index body, whose own cap is
        # MAX_INDEX_CHARS (2000) in agent/memory_store.py; the template's
        # prose (heading + read/search hint) adds ~90 chars.
        budget_chars=2200,
        required_vars=("entries",),
        optional=True,
    ),
    "skill.hint.system": BlockSpec(
        id="skill.hint.system",
        path="skills_hint_system.md",
        version=PROMPT_VERSION,
        cache_class="stable",
        budget_chars=700,
        required_vars=("max_words",),
    ),
    # Background memory consolidation: its own provider call, never part of the
    # system prompt (like the title blocks), so cache_class records provenance.
    "memory.consolidate": BlockSpec(
        id="memory.consolidate",
        path="memory_consolidate.md",
        version=PROMPT_VERSION,
        cache_class="stable",
        budget_chars=900,
        required_vars=("index",),
    ),
    "memory.consolidate.user": BlockSpec(
        id="memory.consolidate.user",
        path="memory_consolidate_user.md",
        version=PROMPT_VERSION,
        cache_class="volatile",
        budget_chars=8000,
        required_vars=("transcript",),
    ),
    "skill.hint.user": BlockSpec(
        id="skill.hint.user",
        path="skills_hint_user.md",
        version=PROMPT_VERSION,
        cache_class="volatile",
        budget_chars=4000,
        required_vars=("name", "description"),
    ),
}
#: Assembly order for the base system prompt. Sub-blocks are joined with a
#: single newline (the v0.4.1 text is line-oriented).
SYSTEM_BLOCK_ORDER: tuple[str, ...] = (
    "system.identity",
    "system.environment",
    "system.tool_policy",
    "system.tool_policy_parallel",
    "system.subagent_router",
    "system.closing",
)


#: One description block per tool; :func:`zenagent.prompts.tool_description`
#: renders these. Keep the order in sync with the tool roster tests.
TOOL_BLOCK_NAMES: tuple[str, ...] = (
    "read_file",
    "read_image",
    "render_chart",
    "write_file",
    "edit_file",
    "list_dir",
    "bash",
    "ssh_exec",
    "ssh_transfer",
    "wait",
    "ask",
    "glob",
    "grep",
    "web_search",
    "fetch",
    "todo",
    "subagent",
    "subagent_control",
    "swarm",
    "post_message",
    "read_board",
    "swarm_wait",
    "read_skill",
    "list_sessions",
    "search_sessions",
    "read_session",
    "automations",
    "automation_edit",
    "desktop",
)

#: Variables a tool block declares; the tool module supplies the values so the
#: implementation constants stay the single source of truth.
_TOOL_VARS: dict[str, tuple[str, ...]] = {
    "read_file": ("default_read_limit", "max_read_limit"),
    "read_image": ("max_mb",),
    "glob": ("max_glob_results",),
    "grep": ("max_grep_files_per_page", "max_grep_hits_per_file"),
    "web_search": ("max_results",),
    #: The roster used to be inlined here as ``skill_names``; it duplicated the
    #: index in the skills block (~2 KB at 115 skills) and the count is all this
    #: sentence needs — the names are already in the prompt.
    "read_skill": ("skill_count",),
    #: The builtin Computer Use server pin; the description names the version it
    #: maps to, so a stale mapping is visible in the prompt itself.
    "desktop": ("version",),
}

for _tool_name in TOOL_BLOCK_NAMES:
    BLOCKS[f"tool.{_tool_name}"] = BlockSpec(
        id=f"tool.{_tool_name}",
        path=f"tools/{_tool_name}.md",
        version=PROMPT_VERSION,
        cache_class="stable",
        budget_chars=900,
        required_vars=_TOOL_VARS.get(_tool_name, ()),
    )


#: Hard budgets from the design doc (§6.3); enforced by the budget test.
TOTAL_BUDGET_CHARS = 9000
#: What the harness itself puts in every request — system blocks plus the
#: real default 25-tool roster's descriptions — in estimated tokens. Measured
#: 2026-12-25 after the lean default: 886. Pi's whole bare prompt is 1,465.
#: Ratchet: this number only goes down.
HARNESS_PROMPT_TOKEN_BUDGET = 900
#: The same 25-tool default roster's JSON parameter schemas. Measured
#: 2026-12-25: 2,695 across 25 tools (Pi has 4). The ceiling is the measured
#: value plus ~5.8% headroom; a new tool must fit, or an opt-in tool has to
#: leave the default roster.
TOOL_SCHEMA_TOKEN_BUDGET = 2850
# 4800 -> 5200: the read-before-write gate adds its contract to read_file,
# write_file and edit_file (prompt CHANGELOG 2026-11-07.1); single-tool caps
# are untouched.
# 5200 -> 20000: the ceiling exists to stop description bloat, not to ration
# it. Fourteen tools lived inside 5200 because each was terse; the three
# cross-session tools (2026-11-26) need room to describe escalation levels, and
# the next capability should not have to negotiate for a few hundred chars.
# 20000 leaves the per-tool cap (below) as the constraint that actually shapes
# a description: 17 tools at their 900-char ceiling would total ~15300.
TOOL_TOTAL_BUDGET_CHARS = 20000
TOOL_BUDGET_CHARS = 900
