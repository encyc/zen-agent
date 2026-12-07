"""Host-facing seams: a host's own prompt and its pinned session file.

Kept out of ``runtime.py``: that module is allowlisted at 863 lines and may
only shrink. ``RuntimeOptions`` is the public knob; this is how assembly
honors it.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import TYPE_CHECKING

from zenagent.agent.memory_store import format_memory_index
from zenagent.agent.session import Session
from zenagent.app import records
from zenagent.app.agent_profile import PromptBuildContext
from zenagent.context_files import discover_context_files, load_context_files
from zenagent.prompts import PromptContext, RenderedPrompt, compose_system

if TYPE_CHECKING:
    from zenagent.app.runtime_types import RuntimeLike as Runtime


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
    memory_index = (
        format_memory_index(runtime.memory_store)
        if runtime.memory_store is not None and runtime.memory_enabled
        else ""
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
    return compose_system(
        PromptContext(
            cwd=runtime.cwd,
            tool_names=tuple(tool.name for tool in tools),
            context_text=context_text,
            skill_entries=runtime._skill_entries,
            memory_index=memory_index,
            extension_fragments=tuple(
                fragment
                for fragment in (runtime._extension_prompt, runtime.profile.extra_prompt)
                if fragment
            ),
            extension_sections=runtime._extension_sections,
            include_context=runtime.profile.context_files,
            include_mode=False,
            base_prompt_override=base_override,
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
