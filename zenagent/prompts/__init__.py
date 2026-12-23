"""Prompt subsystem: block files, rendering and composition.

Content lives in Markdown block files (``zenagent/prompts/blocks/``); metadata
lives in :mod:`zenagent.prompts.spec`. ``compose_system`` is the single
assembly contract every frontend will use; for now it covers the base system
blocks, with context/skills/extensions/mode added by the next task.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from zenagent.prompts.registry import read_block
from zenagent.prompts.render import PromptRenderError, render, template_vars
from zenagent.prompts.spec import (
    BLOCKS,
    PROMPT_VERSION,
    SYSTEM_BLOCK_ORDER,
    TOOL_BLOCK_NAMES,
)

__all__ = [
    "BLOCKS",
    "PROMPT_VERSION",
    "TOOL_BLOCK_NAMES",
    "PromptContext",
    "PromptRenderError",
    "RenderedBlock",
    "RenderedPrompt",
    "compact_result",
    "compose_compact",
    "compose_memory_consolidate",
    "compose_skill_hint",
    "compose_system",
    "compose_title",
    "render",
    "template_vars",
    "tool_description",
]


@dataclass(frozen=True)
class RenderedBlock:
    """One block that contributed to a rendered prompt."""

    id: str
    chars: int
    cache_class: str
    version: str
    #: Token estimate for the block (chars stays exact; see limits.py).
    tokens: int = 0


@dataclass(frozen=True)
class RenderedPrompt:
    """The rendered text plus the provenance of every block that built it."""

    text: str
    blocks: tuple[RenderedBlock, ...]
    version: str


@dataclass(frozen=True)
class PromptContext:
    """Everything the prompt needs from the caller.

    Conditions are evaluated here, not in the templates: the caller decides
    which optional parts exist (``include_*``) and supplies pre-formatted data
    (context text, skill entries, extension fragments).
    """

    cwd: Path
    tool_names: Sequence[str]
    mode: str = "ask"
    context_text: str = ""
    skill_entries: str = ""
    ssh_hosts_entries: str = ""
    memory_index: str = ""
    extension_fragments: Sequence[str] = ()
    #: Named extension sections rendered after the anonymous fragments, one
    #: provenance block each — a change to one section leaves every other
    #: block's bytes (and the prompt prefix) untouched.
    extension_sections: Sequence[tuple[str, str]] = ()
    include_context: bool = True
    include_skills: bool = True
    include_memory: bool = True
    include_extensions: bool = True
    include_mode: bool = True
    system_override: str | None = None
    base_prompt_override: str | None = None
    root: Path | None = None
    #: Provider Router on: include the tier-routing guidance block when a
    #: delegation tool (``subagent`` / ``swarm``) is on the roster.
    router_enabled: bool = False


def _block_tokens(text: str) -> int:
    """Estimate one block's token cost (lazy import keeps startup light)."""
    from zenagent.providers.limits import estimate_text_tokens

    return estimate_text_tokens(text)


def _tool_list(tool_names: Sequence[str]) -> str:
    return ", ".join(tool_names) if tool_names else "(none available yet)"


def _render_system(ctx: PromptContext) -> tuple[str, list[RenderedBlock]]:
    parts: list[str] = []
    blocks: list[RenderedBlock] = []
    tool_list = _tool_list(ctx.tool_names)
    for block_id in SYSTEM_BLOCK_ORDER:
        if block_id == "system.tool_policy_todo" and "todo" not in ctx.tool_names:
            continue
        if block_id == "system.subagent_router" and (
            not ctx.router_enabled
            or not any(name in ctx.tool_names for name in ("subagent", "swarm"))
        ):
            continue
        spec = BLOCKS[block_id]
        values: dict[str, str] = {}
        if "cwd" in spec.required_vars:
            values["cwd"] = str(ctx.cwd)
        if "tool_list" in spec.required_vars:
            values["tool_list"] = tool_list
        text = render(read_block(block_id, ctx.root), values)
        parts.append(text)
        blocks.append(
            RenderedBlock(
                id=block_id,
                chars=len(text),
                cache_class=spec.cache_class,
                version=spec.version,
                tokens=_block_tokens(text),
            )
        )
    return "\n".join(parts), blocks


def _block(block_id: str, text: str) -> RenderedBlock:
    spec = BLOCKS[block_id]
    return RenderedBlock(
        id=block_id,
        chars=len(text),
        cache_class=spec.cache_class,
        version=spec.version,
        tokens=_block_tokens(text),
    )


def compose_system(ctx: PromptContext) -> RenderedPrompt:
    """Render the system prompt for ``ctx``.

    Assembly order matches v0.4.1: base system blocks, then the project
    context, skills index, extension fragments and (plan mode only) the plan
    note. Appends keep
    the legacy ``"\\n\\n"`` join exactly — the golden parity tests pin this
    byte for byte.
    """
    blocks: list[RenderedBlock] = []
    if ctx.system_override is not None:
        text = ctx.system_override
        blocks.append(
            RenderedBlock(
                id="override",
                chars=len(text),
                cache_class="stable",
                version=PROMPT_VERSION,
                tokens=_block_tokens(text),
            )
        )
    elif ctx.base_prompt_override is not None:
        text = ctx.base_prompt_override
        blocks.append(
            RenderedBlock(
                id="app_base",
                chars=len(text),
                cache_class="stable",
                version=PROMPT_VERSION,
                tokens=_block_tokens(text),
            )
        )
    else:
        text, system_blocks = _render_system(ctx)
        blocks.extend(system_blocks)
    if ctx.include_context and ctx.context_text.strip():
        part = render(
            read_block("context_files", ctx.root), {"context_text": ctx.context_text}
        )
        text = f"{text.rstrip()}\n\n{part}"
        blocks.append(_block("context_files", part))
    if ctx.include_skills and ctx.skill_entries.strip():
        part = render(read_block("skills", ctx.root), {"entries": ctx.skill_entries})
        text = f"{text}\n\n{part}"
        blocks.append(_block("skills", part))
    if ctx.ssh_hosts_entries.strip():
        part = render(
            read_block("ssh_hosts", ctx.root), {"entries": ctx.ssh_hosts_entries}
        )
        text = f"{text}\n\n{part}"
        blocks.append(_block("ssh_hosts", part))
    if ctx.include_memory and ctx.memory_index.strip():
        part = render(
            read_block("memory_index", ctx.root), {"entries": ctx.memory_index}
        )
        text = f"{text}\n\n{part}"
        blocks.append(_block("memory_index", part))
    if ctx.include_extensions and ctx.extension_fragments:
        part = "\n\n".join(ctx.extension_fragments)
        text = f"{text}\n\n{part}"
        blocks.append(
            RenderedBlock(
                id="extensions",
                chars=len(part),
                cache_class="session",
                version=PROMPT_VERSION,
                tokens=_block_tokens(part),
            )
        )
    if ctx.include_extensions:
        for name, section_text in ctx.extension_sections:
            text = f"{text}\n\n{section_text}"
            blocks.append(
                RenderedBlock(
                    id=f"extension.{name}",
                    chars=len(section_text),
                    cache_class="session",
                    version=PROMPT_VERSION,
                    tokens=_block_tokens(section_text),
                )
            )
    if ctx.include_mode and ctx.mode in ("plan", "auto"):
        block_id = f"{ctx.mode}_mode"
        part = read_block(block_id, ctx.root)
        text = f"{text}\n\n{part}"
        blocks.append(_block(block_id, part))
    return RenderedPrompt(text=text, blocks=tuple(blocks), version=PROMPT_VERSION)


def tool_description(name: str, *, root: Path | None = None, **values: str) -> str:
    """Render one tool's description block (``tool.<name>``).

    Tool modules pass their implementation constants as keyword values, so the
    block holds placeholders and the constants stay the only source of truth.
    """
    return render(read_block(f"tool.{name}", root), values)


def compose_compact(
    transcript: str,
    *,
    previous_summary: str | None = None,
    root: Path | None = None,
) -> tuple[str, str]:
    """Render the compaction request as ``(system, user)``.

    With ``previous_summary``, the user prompt asks the model to merge the
    new transcript into that summary (``compact.update``) instead of
    summarizing from scratch (``compact.summary``) — a re-compaction updates
    the existing summary rather than rebuilding it.
    """
    system = read_block("compact.system", root)
    if previous_summary is not None:
        user = render(
            read_block("compact.update", root),
            {"previous_summary": previous_summary, "transcript": transcript},
        )
    else:
        user = render(read_block("compact.summary", root), {"transcript": transcript})
    return system, user


def compose_title(prompt: str) -> tuple[str, str]:
    """Render the session-title request as ``(system, user)``.

    A second provider call, like compaction: the blocks live next to the other
    prompt prose and ``AutoTitler`` sends them with the session's model.
    """
    return read_block("title.system"), render(
        read_block("title.user"), {"prompt": prompt}
    )


def compact_result(summary: str, *, root: Path | None = None) -> str:
    """Render the user message that replaces the transcript after compaction."""
    return render(read_block("compact.result", root), {"summary": summary})


def compose_memory_consolidate(index: str, transcript: str) -> tuple[str, str]:
    """Render the memory-consolidation request as ``(system, user)``.

    A background call like the title and skill-hint ones: the model reads a
    round's transcript plus the current index and answers with candidate
    entries as JSON. The host validates and applies them; the model never
    touches the store directly.
    """
    return (
        render(read_block("memory.consolidate"), {"index": index}),
        render(read_block("memory.consolidate.user"), {"transcript": transcript}),
    )


def compose_skill_hint(name: str, description: str, max_words: int = 12) -> tuple[str, str]:
    """Render the skill-description compression request as ``(system, user)``.

    The third kind of background call (omp's ``compress-description``): same
    model, same retry-free failure mode. The result is cached per description, so
    this runs once per skill, not once per session.
    """
    return (
        render(read_block("skill.hint.system"), {"max_words": str(max_words)}),
        render(
            read_block("skill.hint.user"),
            {"name": name, "description": description},
        ),
    )
