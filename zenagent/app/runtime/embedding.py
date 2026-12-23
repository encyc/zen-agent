"""Host-facing seams: a host's own prompt and its pinned session file.

Kept out of ``runtime/core.py``: that module is allowlisted at 863 lines and may
only shrink. ``RuntimeOptions`` is the public knob; this is how assembly
honors it.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from zenagent.agent.memory_store import format_memory_index
from zenagent.agent.session import Session
from zenagent.app.runtime.agent_profile import PromptBuildContext
from zenagent.app.sessions import records
from zenagent.context_files import discover_context_files, load_context_files
from zenagent.prompts import PromptContext, RenderedPrompt, compose_system

if TYPE_CHECKING:
    from zenagent.app.runtime.types import RuntimeLike as Runtime


def build_prompt(runtime: Runtime, tools: list) -> RenderedPrompt:
    """The system prompt: the host's own text when given, else the coding one."""
    override = runtime._options.system_prompt if runtime._options is not None else None
    if override is not None:
        return _host_prompt(runtime, override)
    context_text = (
        load_context_files(
            discover_context_files(runtime.cwd),
            max_bytes=runtime.limits.max_context_bytes,
        )
        if runtime.profile.context_files
        else ""
    )
    memory_index = ""
    if runtime.memory_store is not None and runtime.memory_enabled:
        # Usage stats (machine-local, optional) let the index rank a note the
        # model actually opens above one written a minute ago.
        from zenagent.app.sessions.memory_usage import load_usage, memory_usage_path

        memory_index = format_memory_index(
            runtime.memory_store, load_usage(memory_usage_path(runtime.root))
        )
    base_override: str | None = None
    if runtime.profile.system_prompt_builder is not None:
        base_override = runtime.profile.system_prompt_builder(
            PromptBuildContext(
                cwd=runtime.cwd,
                root=runtime.root,
                tool_names=tuple(tool.name for tool in tools),
                mode=runtime.mode,
                profile_id=runtime.profile.id,
                is_subagent=False,
            )
        )
    from zenagent.app.runtime.skills_recompose import ssh_hosts_entries

    return compose_system(
        PromptContext(
            cwd=runtime.cwd,
            tool_names=tuple(tool.name for tool in tools),
            context_text=context_text,
            skill_entries=runtime._skill_entries,
            ssh_hosts_entries=ssh_hosts_entries(runtime),
            memory_index=memory_index,
            extension_fragments=tuple(
                fragment
                for fragment in (runtime._extension_prompt, runtime.profile.extra_prompt)
                if fragment
            ),
            extension_sections=runtime._extension_sections,
            include_context=runtime.profile.context_files,
            include_skills=runtime.profile.skills,
            include_mode=False,
            base_prompt_override=base_override,
            router_enabled=bool(
                getattr(runtime.user_config, "router", None)
                and runtime.user_config.router.enabled
            ),
        )
    )


def attach_session(
    runtime: Runtime, path: Path | str, resume: Path | str | None = None
) -> Session:
    """Bind the host's session file: resume it when it exists, else start there.

    ``resume`` is the CLI's knob; giving both is a caller bug, not a precedence
    puzzle. The host's path is never rewired: a missing file becomes a lazy
    session (nothing is written until the first message), and the path is not
    added to ``Runtime._created_sessions`` — so ``close()`` can never unlink a
    file the platform is already accounting for. The project-scope warning is
    skipped too: it speaks about zen's own sessions directory, not a path the
    host pinned.
    """
    if resume is not None:
        raise ValueError("session_path and resume are mutually exclusive")
    target = Path(path).expanduser()
    if target.is_file():
        session = records.open_session(target, cwd=runtime.root)
    else:
        session = records.open_session(target, lazy=True, cwd=runtime.root)
        with contextlib.suppress(OSError):
            target.parent.mkdir(parents=True, exist_ok=True)
    runtime._touch_project()
    return session


def prompt_with_mode(runtime: Runtime, mode: str, base_prompt: str, base_report: Any) -> str:
    """Return prompt text with mode note (omitted when host/builder owns it)."""
    from zenagent.app.modes import mode_prompt_note
    from zenagent.prompts import RenderedBlock
    from zenagent.providers.limits import estimate_text_tokens

    opts = getattr(runtime, "_options", None)
    if (opts is not None and opts.system_prompt is not None) or (
        runtime.profile.system_prompt_builder is not None
    ):
        return base_prompt
    note = mode_prompt_note(mode)
    if base_report is not None:
        blocks = base_report.blocks
        if note:
            blocks = blocks + (
                RenderedBlock(
                    id="mode_note",
                    chars=len(note),
                    cache_class="session",
                    version=base_report.version,
                    tokens=estimate_text_tokens(note),
                ),
            )
        text = base_report.text if not note else f"{base_report.text}\n\n{note}"
        runtime.prompt_report = RenderedPrompt(
            text=text, blocks=blocks, version=base_report.version
        )
    return base_prompt if not note else f"{base_prompt}\n\n{note}"


def refresh_prompt_on_mode_change(runtime: Runtime) -> None:
    """Rebuild prompt when switching mode under ``system_prompt_builder``."""
    if runtime.profile.system_prompt_builder is not None and hasattr(runtime, "agent"):
        runtime._base_prompt = runtime._build_prompt(runtime._base_tools)
        runtime.agent.system_prompt = runtime._prompt_with_mode()
    elif hasattr(runtime, "agent") and runtime._base_prompt:
        runtime.agent.system_prompt = runtime._prompt_with_mode()
    swarm = getattr(runtime, "swarm", None)
    if swarm is not None and getattr(swarm, "active", False):
        swarm.sync_coordinator_mount()
def _host_prompt(runtime: Runtime, override: str) -> RenderedPrompt:
    """Only the host's text: base blocks, context, skills and memory are off.

    ``extra_prompt`` still appends — it is the one channel whose documented
    meaning is "add after the prompt", and the host may use it on top of its
    own persona. A loaded extension's prompt text has no such contract, so it
    is dropped with one warning instead of silently reshaping the persona.
    """
    if runtime._extension_prompt.strip() or runtime._extension_sections:
        runtime._note(
            "extension prompt text ignored: system_prompt replaces the base prompt"
        )
    return compose_system(
        PromptContext(
            cwd=runtime.cwd,
            tool_names=(),
            system_override=override,
            extension_fragments=(runtime.profile.extra_prompt,)
            if runtime.profile.extra_prompt
            else (),
            include_context=False,
            include_skills=False,
            include_memory=False,
            include_mode=False,
        )
    )
