"""One-line tool descriptions: the default the model sees instead of blocks.

``blocks/tools/*.md`` stay the long form — they carry the full contracts and
are what ``ZENAGENT_TOOL_DOCS=full`` restores. The default prompt is Pi-sized:
one line per tool that keeps the clause making the model use it correctly
(when to reach for it, and the constraint that bites when it is missing).
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import replace

from zenagent.agent.protocol import AgentTool

__all__ = [
    "SNIPPETS",
    "docs_mode",
    "first_sentence",
    "lean_description",
    "lean_tools",
]

#: One line per ``spec.TOOL_BLOCK_NAMES`` entry. The test
#: ``tests/test_prompts_lean.py`` pins the coverage and the 140-char ceiling;
#: the operative clause (read-before-write, tier, help-first) is pinned too.
SNIPPETS: dict[str, str] = {
    "read_file": "Read a UTF-8 text file by line offset; a successful read unlocks edit_file and write_file for that path.",
    "read_image": "View an image file (png/jpeg/gif/webp) with vision; returns the image itself, not text.",
    "render_chart": "Render an inline chart (bar/line/area/pie/scatter) for the desktop UI; send a 1-2 sentence summary too.",
    "write_file": "Write a UTF-8 file (parents created as needed); overwriting requires having read it with read_file first.",
    "edit_file": "Replace an exact string in a file read_file has marked fresh; replace_all swaps every occurrence.",
    "list_dir": "List one directory level, marking directories and file sizes.",
    "bash": "Run a shell command non-interactively (merged output, head+tail cap); never read files through it.",
    "ssh_exec": "Run one non-interactive command on an enabled SSH host (host id + command, default timeout 60s).",
    "ssh_transfer": "Upload or download a file or directory to/from an enabled SSH host with batch-mode scp.",
    "wait": "Wait for a background bash job (bg_N) and return its result; wait only when the result decides the next step.",
    "ask": "Ask the user a structured question, only when the decision belongs to them or their info blocks you.",
    "glob": "Find files by glob pattern under a directory; hidden and git-ignored paths are skipped unless asked.",
    "grep": "Search file contents by regex; ripgrep-backed, grouped by file, paged with skip.",
    "web_search": "Search the web for current APIs, releases or errors; returns titles, URLs and snippets.",
    "fetch": "Fetch a URL and return its readable text (HTML stripped); read a web_search result in full.",
    "todo": "Track a multi-step task as a phased checklist; address tasks by exact content and keep it current.",
    "subagent": "Delegate a self-contained job to a subagent returning one report (tier=fast|balanced|strong, async, worktree, resume).",
    "subagent_control": "Control or collect background subagents: wait, steer, kill or list; wait only when you need the result.",
    "swarm": "Manage the active Coding Swarm: add workers, inspect status, list models, hot-switch, resume or kill.",
    "post_message": "Post a message to the shared Swarm board; mention peers (@name or @all) to wake them.",
    "read_board": "Read messages from the shared Swarm board by since/seqs/limit, or the roster when status=true.",
    "swarm_wait": "Suspend at zero token cost until a matching Swarm board message with seq > since arrives.",
    "read_skill": "Load a skill's instructions by name before following it; the system prompt lists the installed skills.",
    "list_sessions": "List saved sessions (id, title, count, date, project) newest first; this project unless all=true.",
    "search_sessions": "Search saved sessions by regex over conversation, tools or result bodies; escalate include on a miss.",
    "read_session": "Read one saved session paginated by message; include=conversation|tools|all; thinking is never included.",
    "automations": "List this project's scheduled tasks (title, id, schedule, status, cost); action=show adds details.",
    "automation_edit": "Create, change, pause, delete or run-now a scheduled task; create needs prompt and schedule.",
    "desktop": "See and operate desktop apps via the OS accessibility tree; action=help first, then re-snapshot after changes.",
    "checkpoint": "Mark a checkpoint with an investigation goal before a detour; rewind(report) later replaces everything after it.",
    "rewind": "Replace everything after the last checkpoint with a compact report summarizing what you learned.",
    "github": "Read GitHub PRs and CI runs via gh (read-only): op=pr_view|pr_diff|pr_checks|run_logs.",
    "lsp": "Semantic code intelligence via language server (read-only): action=diagnostics|symbols|references|definition|rename.",
    "memory": "Read project durable notes: action=read (id) for full text, action=search (query) for excerpts.",
    "memory_write": "Edit project durable notes: action=add|update|delete; search before adding to avoid duplicates.",
}

#: One sentence ends at the first of these; the first one wins.
_TERMINATORS = ("。", "！", "？", ". ", "; ", "；")


def docs_mode() -> str:
    """``"lean"`` (default) or ``"full"`` (``ZENAGENT_TOOL_DOCS=full``)."""
    raw = os.environ.get("ZENAGENT_TOOL_DOCS", "lean").strip().lower()
    return "full" if raw == "full" else "lean"


def first_sentence(text: str, limit: int = 140) -> str:
    """The first sentence of ``text``, falling back to a hard ``limit`` cap."""
    flat = " ".join(text.split())
    if not flat:
        return flat
    end = -1
    for mark in _TERMINATORS:
        found = flat.find(mark)
        if found != -1 and (end == -1 or found < end):
            end = found + len(mark)
    head = flat if end == -1 else flat[:end].strip()
    return head[:limit].strip()


def lean_description(name: str, description: str) -> str:
    """One line for tool ``name``: its snippet, else its first sentence."""
    known = SNIPPETS.get(name)
    if known is not None:
        return known
    return first_sentence(description, 140)


def lean_tools(tools: Sequence[AgentTool]) -> list[AgentTool]:
    """The same tools with one-line descriptions (identity under ``full``)."""
    if docs_mode() == "full":
        return list(tools)
    return [
        replace(tool, description=lean_description(tool.name, tool.description))
        for tool in tools
    ]
