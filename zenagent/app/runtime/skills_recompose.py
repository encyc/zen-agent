"""Skill/template/extension discovery and the tool-list rebuild.

The runtime half of reload (audit P1-9, Task 31): every function here takes
the :class:`~zenagent.app.runtime.core.Runtime` as its first argument and mutates
it, so the class keeps its callers' surface (``Runtime._recompose`` etc. are
one-line delegates) while this module owns the rebuild logic. The assembly
itself (bootstrap), plugin refresh and the limits knobs are separate slices.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from zenagent import settings
from zenagent.agent.memory_store import MemoryStore
from zenagent.app.commands.rewind import build_checkpoint_tools
from zenagent.extensions import load_extensions
from zenagent.i18n import t
from zenagent.llm_hints import hint_for
from zenagent.mcp.builtin import BUILTIN_SERVERS
from zenagent.prompts.lean import lean_tools
from zenagent.skills import (
    build_skill_tool,
    default_skill_roots,
    discover_skills,
    format_skill_entries,
)
from zenagent.ssh.store import enabled_ssh_hosts
from zenagent.templates import default_template_roots, discover_templates
from zenagent.tools import base_tools
from zenagent.tools.chart import RENDER_CHART
from zenagent.tools.desktop import build_desktop_tool
from zenagent.tools.github import build_github_tool
from zenagent.tools.lsp import build_lsp_tool
from zenagent.tools.memory import build_memory_tool, build_memory_write_tool
from zenagent.tools.ssh import build_ssh_tools, format_ssh_hosts_entries

if TYPE_CHECKING:
    from zenagent.app.runtime.types import RuntimeLike as Runtime

__all__ = [
    "active_skills",
    "all_session_skills",
    "apply_skill_filter",
    "change_note",
    "desktop_charts_enabled",
    "effective_skill_roots",
    "recompose",
    "reconcile",
    "reconcile_async",
    "rediscover",
    "refresh_skills",
    "refresh_ssh_hosts",
    "signature",
    "ssh_hosts_entries",
]

_ALL_SESSION_SKILLS: WeakKeyDictionary[Any, list[Any]] = WeakKeyDictionary()
_SSH_HOSTS_ENTRIES: WeakKeyDictionary[Any, str] = WeakKeyDictionary()


def ssh_hosts_entries(runtime: Any) -> str:
    """Rendered SSH host prompt lines for ``runtime`` (empty when none enabled)."""
    return _SSH_HOSTS_ENTRIES.get(runtime, "")


def desktop_charts_enabled(runtime: Runtime) -> bool:
    """The ``render_chart`` double gate: desktop entry × user pref, both on.

    The option is the entry-point gate — only ``zen rpc --desktop-charts``
    sets it, so TUI/REPL/headless/ACP are hard-off regardless of what
    ``settings.json`` says. The pref is the user's switch (default on).
    """
    options = getattr(runtime, "_options", None)
    if not bool(getattr(options, "desktop_charts", False)):
        return False
    return bool(settings.get_pref("desktop_charts", True))


def all_session_skills(runtime: Runtime) -> list[Any]:
    """All active skills discovered for ``runtime`` before profile filtering."""
    return list(_ALL_SESSION_SKILLS.get(runtime, getattr(runtime, "skills", ())))


def effective_skill_roots(
    runtime: Runtime,
    *,
    default_roots_fn: Any = None,
) -> list[Path]:
    """Skill discovery roots for ``runtime``, honoring ``ZenAppSpec`` and ``AgentProfile``."""
    options = getattr(runtime, "_options", None)
    app = getattr(options, "app", None)
    include_shared = app.include_shared_agent_skills if app is not None else True
    app_roots = [Path(p) for p in app.skill_roots] if app is not None else []
    profile = getattr(runtime, "profile", None)
    profile_roots = [
        Path(d).expanduser()
        for d in getattr(profile, "skill_dirs", ())
        if d
    ]
    if default_roots_fn is None:
        import sys

        ra = sys.modules.get("zenagent.app.runtime.assembly")
        default_roots_fn = (
            getattr(ra, "default_skill_roots", default_skill_roots)
            if ra is not None
            else default_skill_roots
        )
    base_roots = (
        default_roots_fn(runtime.root)
        if include_shared
        else default_roots_fn(runtime.root, include_shared=False)
    )
    return [
        *base_roots,
        *app_roots,
        *profile_roots,
        *runtime._plugin_skill_roots,
    ]


def apply_skill_filter(runtime: Runtime, skills: list[Any]) -> list[Any]:
    """Store full active skills for subagents and return main-profile visible skills."""
    _ALL_SESSION_SKILLS[runtime] = list(skills)
    predicate = getattr(runtime.profile, "skill_filter", None)
    if predicate is None:
        return list(skills)
    return [skill for skill in skills if predicate(skill)]


def active_skills(skills: list) -> list:
    """Drop skills the user switched off in settings before they reach the agent."""
    disabled = settings.disabled_skills()
    return [skill for skill in skills if skill.name not in disabled]


def signature(items: list) -> list[tuple[str, str, str, str]]:
    """What makes a discovered item "the same item": a body edit counts.

    Shared by skills and templates; mtimes deliberately do not participate,
    so a ``touch`` does not report a change.
    """
    return [
        (item.name, item.description, str(item.path), item.body) for item in items
    ]


def change_note(label: str, before: list, after: list) -> str:
    old = {item.name: item for item in before}
    new = {item.name: item for item in after}
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    edited = sorted(
        name
        for name in set(old) & set(new)
        if signature([old[name]]) != signature([new[name]])
    )
    note = f"{label} {len(before)} -> {len(after)}"
    if added:
        note += f" (+{', '.join(added)})"
    if removed:
        note += f" (-{', '.join(removed)})"
    if edited:
        note += f" (~{', '.join(edited)})"
    return note


def _fold_builtin_servers(runtime: Runtime, mcp_tools: list) -> tuple[list, list[str]]:
    """Fold a builtin server's raw tools behind its proxy tool.

    ``agent-desktop`` alone contributes 75 tools and ~44 KB of schema, and none
    of them declares ``readOnlyHint``. Exposing them directly would cost every
    request a large prompt slice while still needing one approval per click, so
    a connected builtin server with a ``proxy_tool`` gets that one tool instead
    and its raw tools stay out of the desired set -- unless the user asked for
    them this session (``/desktop raw on``), which is the escape hatch for a
    case the proxy's action list does not cover.

    Returns ``(tools to keep, raw tool names withheld)``.
    """
    raw_mode = bool(getattr(runtime, "desktop_raw", False))
    # A stand-in manager in a test may only implement ``tool_defs``; folding is
    # an optimisation, never a reason to fail a rebuild.
    connected = getattr(runtime.mcp, "connected_names", [])
    withheld: list[str] = []
    for name, server in BUILTIN_SERVERS.items():
        if server.proxy_tool is None or name not in connected:
            continue
        # ``tool_name_for`` keeps ``-`` (only [^A-Za-z0-9_-] is replaced).
        prefix = f"mcp__{name}__"
        own = [tool for tool in mcp_tools if tool.name.startswith(prefix)]
        if own and not raw_mode:
            owner = {tool.name for tool in own}
            mcp_tools = [tool for tool in mcp_tools if tool.name not in owner]
            withheld.extend(sorted(owner))
        mcp_tools = [
            *mcp_tools,
            build_desktop_tool(
                lambda: runtime.mcp, server=name, version=server.version
            ),
        ]
    return mcp_tools, withheld


def recompose(runtime: Runtime) -> None:
    """Rebuild the tool list and prompt from the current discovery results.

    Skills, extension tools and MCP tools all contribute to both. The
    desired set goes through :attr:`tool_registry`, which applies
    ``hidden``/``default_inactive`` and any activation override, and reports
    whether the model-visible set changed -- so a reload that finds nothing
    new does not touch the live agent. Rebuilding from scratch (rather than
    patching the previous list) is what keeps ``read_skill``'s roster, the
    prompt's skill index and ``agent.tools`` from drifting apart.
    """
    if runtime._custom_tools is not None:
        tools = [*runtime._custom_tools, *lean_tools(runtime._extension_tools)]
        runtime._skill_entries = ""
        runtime._base_tools = tools
        runtime._base_prompt = runtime._build_prompt(tools)
        if hasattr(runtime, "agent"):
            runtime.agent.tools = list(tools)
            runtime.agent.system_prompt = runtime._prompt_with_mode()
            swarm = getattr(runtime, "swarm", None)
            if swarm is not None and getattr(swarm, "active", False):
                swarm.sync_coordinator_mount()
        return

    gate_inner = getattr(getattr(runtime, "gate", None), "gate", getattr(runtime, "gate", None))
    gate_policy = getattr(gate_inner, "policy", None)
    extra_writable = tuple(getattr(gate_policy, "allow_outside", ()) or ())
    sandbox_mode = getattr(getattr(runtime, "_options", None), "sandbox_mode", None)
    tools = base_tools(
        runtime.ask_tool,
        shell_max_output_bytes=runtime.limits.shell_max_output_bytes,
        cwd=runtime.cwd,
        # The session tools read only this project's transcripts: pin them to
        # the runtime root rather than whatever cwd the process happens to have.
        session_root=runtime.root,
        sandbox_mode=sandbox_mode,
        extra_writable=extra_writable,
    )
    tools.extend(
        build_checkpoint_tools(lambda: getattr(runtime, "agent", None), runtime.rewind)
    )
    github_tool = build_github_tool()
    if github_tool is not None:
        tools.append(github_tool)
    tools.append(build_lsp_tool())
    # Project memory: the store is always built (the panels and ``/memory``
    # read it), but the tools only reach the model when the project — or a
    # flag/pref — switches memory on. Off means the model cannot read, write
    # or even see that the feature exists.
    runtime.memory_store = MemoryStore(runtime.root)
    if runtime.memory_enabled:
        tools.append(build_memory_tool(runtime.memory_store))
        tools.append(
            build_memory_write_tool(
                runtime.memory_store,
                # A lambda, not a captured value: a session switch under a live
                # runtime must journal the session that is writing now.
                session=lambda: (
                    runtime.session.path.stem
                    if getattr(runtime, "session", None) is not None
                    else None
                ),
            )
        )
    if runtime.todo_tool is not None:
        tools.append(runtime.todo_tool)
    if runtime.subagent_tools is not None:
        tools.extend(
            (runtime.subagent_tools.subagent, runtime.subagent_tools.control)
        )
    if runtime.mcp is not None:
        mcp_tools = runtime.mcp.tool_defs()
        mcp_tools, folded = _fold_builtin_servers(runtime, mcp_tools)
        runtime._builtin_hidden_tools = folded
        tools.extend(mcp_tools)
    if runtime.skills:
        tools.append(
            build_skill_tool(
                runtime.skills, max_body_bytes=runtime.limits.max_body_bytes
            )
        )
    ssh_hosts = enabled_ssh_hosts()
    if ssh_hosts:
        tools.extend(
            build_ssh_tools(
                cwd=runtime.cwd,
                max_output_bytes=runtime.limits.shell_max_output_bytes,
            )
        )
        _SSH_HOSTS_ENTRIES[runtime] = format_ssh_hosts_entries(ssh_hosts)
    else:
        _SSH_HOSTS_ENTRIES[runtime] = ""
    tools.extend(runtime._extension_tools)
    # Desktop-only inline charts: the gate decides, the profile allow-list can
    # still veto (appended before the filter, like every other opt-in tool).
    if desktop_charts_enabled(runtime):
        tools.append(RENDER_CHART)
    if runtime.profile.tools_allow is not None:
        tools = [tool for tool in tools if tool.name in runtime.profile.tools_allow]
    tools = [*tools, *runtime.profile.extra_tools]
    hint_chars = runtime.limits.description_chars
    cache = getattr(runtime, "hint_cache", None)
    runtime._skill_entries = format_skill_entries(
        runtime.skills,
        max_bytes=runtime.limits.max_index_bytes,
        hint_chars=hint_chars,
        hint=(lambda skill, limit: hint_for(skill, cache, limit)) if cache else None,
    )
    if cache is not None:
        # Fill the missing hints in the background: this session uses whatever
        # was cached, the next one gets the model's wording. Never awaited.
        cache.schedule(runtime, runtime.skills, hint_chars)
    runtime.tool_registry.reconcile(tools)
    active = lean_tools(list(runtime.tool_registry.active()))
    runtime._base_tools = list(active)
    runtime._base_prompt = runtime._build_prompt(active)
    if hasattr(runtime, "agent"):
        runtime.agent.tools = list(active)
        runtime.agent.system_prompt = runtime._prompt_with_mode()
        swarm = getattr(runtime, "swarm", None)
        if swarm is not None and getattr(swarm, "active", False):
            swarm.sync_coordinator_mount()


def refresh_ssh_hosts(runtime: Runtime) -> bool:
    """Reload enabled SSH hosts and recompose tools/prompt when changed."""
    ssh_hosts = enabled_ssh_hosts()
    new_entries = format_ssh_hosts_entries(ssh_hosts)
    old_entries = _SSH_HOSTS_ENTRIES.get(runtime, "")
    has_ssh_tools = any(
        tool.name in ("ssh_exec", "ssh_transfer")
        for tool in getattr(runtime, "_base_tools", ())
    )
    if new_entries == old_entries and bool(ssh_hosts) == has_ssh_tools:
        return False
    if hasattr(runtime, "agent") and runtime.agent.is_streaming:
        return False
    recompose(runtime)
    return True


def refresh_skills(runtime: Runtime) -> list[str]:
    """Rescan the skill roots and adopt the result when it changed.

    Cheap and side-effect free -- a directory listing plus the ``SKILL.md``
    reads, well under a millisecond for a normal library -- so a display
    command may call it on every invocation. Unlike :func:`rediscover` it
    never runs extension code.

    Returns change notes (empty when nothing changed). While a run is
    streaming the agent is left untouched: the model has already been told
    which skills exist, and swapping the tool under it would make
    ``read_skill`` disagree with the prompt.
    """
    if not runtime.skills_enabled:
        return []
    skills, warnings = discover_skills(effective_skill_roots(runtime))
    skills = apply_skill_filter(runtime, active_skills(skills))
    for warning in warnings:
        runtime._note(f"skills {warning}")
    if signature(skills) == signature(runtime.skills):
        return []
    note = change_note("skills", runtime.skills, skills)
    if hasattr(runtime, "agent") and runtime.agent.is_streaming:
        return [f"{note}; applies after this run"]
    runtime.skills = skills
    if hasattr(runtime, "agent"):
        recompose(runtime)
    return [note]


def rediscover(runtime: Runtime) -> list[str]:
    """Re-run every discovery step and swap the result into the live agent.

    Skills and templates are file reads, but extensions are *executed*
    again (``importlib`` + ``register(api)``), which is why this belongs on
    an explicit ``/reload`` and never inside a display command.

    Refuses while a run is streaming: tools cannot be swapped under an
    in-flight request. Raises ``RuntimeError``; callers check
    ``agent.is_streaming`` first to render a nicer message.
    """
    if hasattr(runtime, "agent") and runtime.agent.is_streaming:
        raise RuntimeError(t("cmdmsg.cannot_reload"))
    notes: list[str] = []

    if runtime.profile.skills:
        skills, warnings = discover_skills(effective_skill_roots(runtime))
        skills = apply_skill_filter(runtime, active_skills(skills))
        for warning in warnings:
            runtime._note(f"skills {warning}")
        if signature(skills) != signature(runtime.skills):
            notes.append(change_note("skills", runtime.skills, skills))
        runtime.skills = skills

    if runtime.profile.templates:
        templates, warnings = discover_templates(default_template_roots(runtime.root))
        for warning in warnings:
            runtime._note(f"templates {warning}")
        if signature(templates) != signature(runtime.templates):
            notes.append(change_note("templates", runtime.templates, templates))
        runtime.templates = templates

    loaded = load_extensions(runtime.extension_files)
    for warning in loaded.warnings:
        runtime._note(f"extension {warning}")
    runtime._extension_tools = list(loaded.tools)
    runtime.extension_commands = dict(loaded.commands)
    runtime._extension_prompt = loaded.prompt_text
    # sections render through their own provenance channel; they must
    # never be joined into _extension_prompt as well
    runtime._extension_sections = tuple(loaded.sections.items())
    runtime.hooks = loaded.hooks
    if loaded.paths or runtime.extension_files:
        notes.append(
            f"{len(runtime._extension_tools)} extension tools "
            f"from {len(loaded.paths) or len(runtime.extension_files)} files"
        )

    recompose(runtime)
    if hasattr(runtime, "agent"):
        runtime._subscribe_hooks()
    return notes or ["nothing changed"]


def reconcile(runtime: Runtime) -> list[str]:
    """Single entry point for every tool-set change, synchronously.

    MCP refresh is the one async half (see :func:`reconcile_async`); this
    covers skills, extensions and templates, and is what ``/reload`` and
    the discovery tests call. Kept as a thin alias so callers express intent
    ("reconcile the tool set") rather than mechanism ("rediscover").
    """
    return rediscover(runtime)


async def reconcile_async(runtime: Runtime) -> list[str]:
    """The full reload path: reconnect MCP servers, then rediscover files."""
    await runtime.refresh_mcp()
    return rediscover(runtime)
