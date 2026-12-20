"""Project directory skill scanner and lightweight LLM-assisted bot team importer.

Scans a local directory for ``SKILL.md`` manifests across supported skill roots,
optionally groups them into a collaborative team of ``BotDraft`` entries with a
single non-tool LLM completion call, and falls back deterministically to a 1:1
skill-to-bot mapping whenever no provider credentials are configured or the LLM
call fails, times out, or returns malformed JSON.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from zenagent.bot.delegation import DELEGATE_TOOL_NAME
from zenagent.bot.spec import (
    BotCapabilitiesSpec,
    BotMetadata,
    BotRuntimeSpec,
    BotSpec,
    SkillsCapabilitySpec,
    WorkspaceSpec,
    save_bot_spec,
)
from zenagent.clock import now_ms
from zenagent.frontmatter import parse_frontmatter
from zenagent.providers.registry import safe_stream, stream_fn_for
from zenagent.providers.stream_options import StreamOptions
from zenagent.types import Message, SystemMessage, TextContent, UserMessage

SKILL_GLOBS: tuple[str, ...] = (
    "skill/*/SKILL.md",
    "skills/*/SKILL.md",
    ".agents/skills/*/SKILL.md",
    ".zenagent/skills/*/SKILL.md",
)

_READ_ONLY_TOOLS: tuple[str, ...] = (
    "read_file",
    "read_image",
    "grep",
    "glob",
    "list_dir",
    "read_skill",
    DELEGATE_TOOL_NAME,
)
_WRITE_TOOLS: tuple[str, ...] = (
    "read_file",
    "read_image",
    "grep",
    "glob",
    "list_dir",
    "edit_file",
    "write_file",
    "bash",
    "read_skill",
    DELEGATE_TOOL_NAME,
)

_LLM_MAX_TOKENS = 2048
_SYSTEM_PROMPT = (
    "You organize local SKILL.md files into a small, practical team of collaborating AI bots. "
    "Respond ONLY with a single JSON object (no prose) matching:\n"
    "{\n"
    '  "shared_skills": ["<skill-name>", ...],\n'
    '  "bots": [\n'
    "    {\n"
    '      "id": "lowercase-slug",\n'
    '      "name": "Display Name",\n'
    '      "description": "One-sentence role summary",\n'
    '      "system_prompt": "Concise system prompt for this bot",\n'
    '      "skills": ["<skill-name>", ...],\n'
    '      "read_only": true\n'
    "    }\n"
    "  ]\n"
    "}\n"
    "Rules:\n"
    "- Use ONLY skill names from the provided list.\n"
    "- Put reference/dictionary/schema/shared-guide skills in shared_skills so every bot can access them.\n"
    "- Group closely related workflow skills into cohesive role-based bots.\n"
    "- Keep read_only=true unless a bot clearly needs write/edit/bash tools.\n"
)

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9._-]+")
_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n(.*?)\n\s*```\s*$", re.DOTALL | re.IGNORECASE)
_MAX_ID_LEN = 64


class _NoCredentialsError(RuntimeError):
    """Raised when no default model or API key is configured for grouping."""


@dataclass(frozen=True)
class DiscoveredSkill:
    """A ``SKILL.md`` manifest discovered under a project directory."""

    name: str
    description: str
    skill_dir: str
    file_path: str


@dataclass(frozen=True)
class BotDraft:
    """Editable draft produced by scanning a directory before saving a ``BotSpec``."""

    id: str
    name: str
    description: str
    system_prompt: str
    skills_allow: tuple[str, ...]
    extra_skill_dirs: tuple[str, ...]
    workspace_root: str
    read_only: bool


@dataclass
class ImportScanResult:
    """Result of scanning a directory for importable skills and bot drafts."""

    directory: str
    mode: Literal["llm", "fallback"]
    skills: list[DiscoveredSkill]
    shared_skills: list[str]
    drafts: list[BotDraft]
    warning: str | None = None


def _sanitize_bot_id(raw: str, used: set[str] | None = None) -> str:
    """Normalize ``raw`` into a valid ``BotSpec`` id matching ``spec._ID_RE``."""
    lowered = raw.strip().lower()
    slug = _SLUG_CLEAN_RE.sub("-", lowered).strip("-._")
    if not slug:
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
        slug = f"bot-{digest}"
    base = slug[:_MAX_ID_LEN].rstrip("-._") or f"bot-{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:8]}"
    if used is None:
        return base
    candidate = base
    suffix = 2
    while candidate in used:
        tag = f"-{suffix}"
        candidate = f"{base[: _MAX_ID_LEN - len(tag)].rstrip('-._')}{tag}"
        suffix += 1
    used.add(candidate)
    return candidate


def _fallback_description(body: str) -> str:
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        return stripped[:240]
    return ""


def _skill_container_dir(skill: DiscoveredSkill) -> str:
    """Return the parent skill root directory expected by ``AgentProfile.skill_dirs``."""
    return str(Path(skill.file_path).parent.parent.resolve())


def _extra_dirs_for(skills: Sequence[DiscoveredSkill]) -> tuple[str, ...]:
    return tuple(sorted({_skill_container_dir(s) for s in skills}))


def discover_directory_skills(directory: Path) -> list[DiscoveredSkill]:
    """Scan ``directory`` for ``SKILL.md`` files across supported skill roots."""
    base = Path(directory).expanduser()
    if not base.is_dir():
        return []

    seen_paths: set[str] = set()
    discovered: list[DiscoveredSkill] = []
    for pattern in SKILL_GLOBS:
        for candidate in sorted(base.glob(pattern)):
            if not candidate.is_file():
                continue
            resolved = str(candidate.resolve())
            if resolved in seen_paths:
                continue
            seen_paths.add(resolved)
            try:
                text = candidate.read_text(encoding="utf-8")
            except OSError:
                continue
            meta, body, _problem = parse_frontmatter(text)
            name = (meta.get("name") or candidate.parent.name).strip()
            if not name:
                name = candidate.parent.name
            description = (meta.get("description") or "").strip() or _fallback_description(body)
            discovered.append(
                DiscoveredSkill(
                    name=name,
                    description=description,
                    skill_dir=str(candidate.parent.resolve()),
                    file_path=resolved,
                )
            )
    return discovered


def build_fallback_drafts(
    directory: Path,
    skills: Sequence[DiscoveredSkill],
) -> list[BotDraft]:
    """Build deterministic 1:1 ``BotDraft`` entries from discovered skills."""
    workspace_root = str(Path(directory).expanduser().resolve())
    used_ids: set[str] = set()
    drafts: list[BotDraft] = []
    for skill in skills:
        bot_id = _sanitize_bot_id(skill.name, used_ids)
        desc = skill.description or f"Assistant powered by the {skill.name} skill."
        prompt = (
            f"You are the {skill.name} assistant. "
            f"Use the `{skill.name}` skill to handle requests accurately.\n"
            f"Role summary: {desc}"
        )
        drafts.append(
            BotDraft(
                id=bot_id,
                name=skill.name,
                description=desc,
                system_prompt=prompt,
                skills_allow=(skill.name,),
                extra_skill_dirs=(_skill_container_dir(skill),),
                workspace_root=workspace_root,
                read_only=True,
            )
        )
    return drafts


def _build_grouping_prompt(directory: Path, skills: Sequence[DiscoveredSkill]) -> str:
    items = [
        {"name": s.name, "description": s.description}
        for s in skills
    ]
    return (
        f"Project directory: {Path(directory).expanduser().resolve()}\n"
        f"Discovered skills ({len(items)}):\n"
        f"{json.dumps(items, ensure_ascii=False, indent=2)}\n\n"
        "Group these skills into a clean bot team JSON object."
    )


def _strip_json_fences(raw: str) -> str:
    text = raw.strip()
    match = _FENCE_RE.match(text)
    if match is not None:
        return match.group(1).strip()
    if text.startswith("```"):
        text = text[3:]
        if "\n" in text:
            text = text.split("\n", 1)[1]
        text = text.rstrip().removesuffix("```").strip()
    return text


def _parse_grouping_response(
    raw: str,
    skills: Sequence[DiscoveredSkill],
    directory: Path,
) -> tuple[list[str], list[BotDraft]]:
    cleaned = _strip_json_fences(raw)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON from LLM grouping: {exc}") from exc
    if not isinstance(data, dict):
        raise TypeError("LLM grouping response must be a JSON object")

    by_name = {s.name: s for s in skills}
    raw_shared = data.get("shared_skills") or []
    if not isinstance(raw_shared, list):
        raise TypeError("LLM grouping field 'shared_skills' must be a list")

    shared_skills: list[str] = []
    seen_shared: set[str] = set()
    for item in raw_shared:
        if isinstance(item, str) and item in by_name and item not in seen_shared:
            shared_skills.append(item)
            seen_shared.add(item)

    raw_bots = data.get("bots")
    if not isinstance(raw_bots, list) or not raw_bots:
        raise ValueError("LLM grouping response must contain a non-empty 'bots' list")

    workspace_root = str(Path(directory).expanduser().resolve())
    used_ids: set[str] = set()
    drafts: list[BotDraft] = []
    for entry in raw_bots:
        if not isinstance(entry, dict):
            continue
        raw_name = str(entry.get("name") or entry.get("id") or "").strip()
        raw_id = str(entry.get("id") or raw_name).strip()
        if not raw_id:
            continue
        bot_id = _sanitize_bot_id(raw_id, used_ids)
        display_name = raw_name or bot_id
        raw_skills = entry.get("skills") or []
        if not isinstance(raw_skills, list):
            raw_skills = []

        merged_names: list[str] = []
        seen_names: set[str] = set()
        for candidate in [*raw_skills, *shared_skills]:
            if isinstance(candidate, str) and candidate in by_name and candidate not in seen_names:
                merged_names.append(candidate)
                seen_names.add(candidate)

        matched_skills = [by_name[n] for n in merged_names]
        description = str(entry.get("description") or "").strip()
        if not description:
            description = f"Assistant handling {', '.join(merged_names) or display_name}."
        system_prompt = str(entry.get("system_prompt") or "").strip()
        if not system_prompt:
            system_prompt = f"You are {display_name}. {description}"
        read_only = bool(entry.get("read_only", True))

        drafts.append(
            BotDraft(
                id=bot_id,
                name=display_name,
                description=description,
                system_prompt=system_prompt,
                skills_allow=tuple(merged_names),
                extra_skill_dirs=_extra_dirs_for(matched_skills),
                workspace_root=workspace_root,
                read_only=read_only,
            )
        )

    if not drafts:
        raise ValueError("LLM grouping response produced no valid bot drafts")
    return shared_skills, drafts


def _resolve_default_model_and_key() -> tuple[Any, str] | None:
    """Resolve the currently configured default model and API key, if available."""
    try:
        from zenagent.app.support import (
            api_key_for,
            resolve_configured_model,
            resolve_model,
        )
        from zenagent.config import apply_user_config, load_user_config
        from zenagent.providers.catalog import load_catalog

        warnings: list[str] = []
        user_config = load_user_config()
        catalog = apply_user_config(load_catalog(), user_config, warnings)
        if user_config.default_model:
            model = resolve_configured_model(catalog, user_config.default_model, warnings)
        else:
            model = resolve_model(catalog, None)
        api_key = api_key_for(catalog, model)
        if api_key is None:
            return None
        return model, api_key
    except Exception:  # noqa: BLE001 - missing config/model falls back cleanly
        return None


async def _default_llm_completer(
    prompt: str,
    *,
    resolved: tuple[Any, str] | None = None,
) -> str:
    target = resolved if resolved is not None else _resolve_default_model_and_key()
    if target is None:
        raise _NoCredentialsError("no default LLM provider/model credentials configured")
    model, api_key = target
    now = now_ms()
    request: list[Message] = [
        SystemMessage(content=_SYSTEM_PROMPT, timestamp=now),
        UserMessage(content=prompt, timestamp=now),
    ]
    options = StreamOptions(
        api_key=api_key,
        thinking=None,
        max_tokens=_LLM_MAX_TOKENS,
        temperature=0.0,
    )
    stream = stream_fn_for(model)
    async for event in safe_stream(stream, model, request, [], options):
        if event.type == "done":
            return "".join(
                block.text
                for block in event.partial.content
                if isinstance(block, TextContent)
            )
        if event.type == "error":
            raise RuntimeError(event.partial.error_message or "LLM stream error")
    return ""


async def scan_directory_for_bots(
    directory: Path,
    *,
    use_llm: bool = True,
    llm_completer: Callable[[str], Awaitable[str]] | None = None,
    timeout_sec: float = 15.0,
) -> ImportScanResult:
    """Scan ``directory`` for skills and group them into ``BotDraft`` proposals."""
    base = Path(directory).expanduser()
    resolved_dir = str(base.resolve()) if base.exists() else str(base)
    skills = discover_directory_skills(base)
    if not skills:
        return ImportScanResult(
            directory=resolved_dir,
            mode="fallback",
            skills=[],
            shared_skills=[],
            drafts=[],
            warning="No SKILL.md files found in supported skill directories.",
        )

    fallback_drafts = build_fallback_drafts(base, skills)
    if not use_llm:
        return ImportScanResult(
            directory=resolved_dir,
            mode="fallback",
            skills=skills,
            shared_skills=[],
            drafts=fallback_drafts,
            warning=None,
        )

    if llm_completer is None:
        resolved = _resolve_default_model_and_key()
        if resolved is None:
            return ImportScanResult(
                directory=resolved_dir,
                mode="fallback",
                skills=skills,
                shared_skills=[],
                drafts=fallback_drafts,
                warning="No configured LLM credentials available; fell back to 1:1 skill mapping.",
            )

        async def _completer(prompt_text: str) -> str:
            return await _default_llm_completer(prompt_text, resolved=resolved)

        completer: Callable[[str], Awaitable[str]] = _completer
    else:
        completer = llm_completer

    prompt = _build_grouping_prompt(base, skills)
    try:
        raw_response = await asyncio.wait_for(completer(prompt), timeout=timeout_sec)
        shared_skills, drafts = _parse_grouping_response(raw_response, skills, base)
        return ImportScanResult(
            directory=resolved_dir,
            mode="llm",
            skills=skills,
            shared_skills=shared_skills,
            drafts=drafts,
            warning=None,
        )
    except TimeoutError:
        return ImportScanResult(
            directory=resolved_dir,
            mode="fallback",
            skills=skills,
            shared_skills=[],
            drafts=fallback_drafts,
            warning=f"LLM grouping timed out after {timeout_sec:.1f}s; fell back to 1:1 skill mapping.",
        )
    except Exception as exc:  # noqa: BLE001 - importer must never fail the modal
        return ImportScanResult(
            directory=resolved_dir,
            mode="fallback",
            skills=skills,
            shared_skills=[],
            drafts=fallback_drafts,
            warning=f"LLM grouping failed ({exc}); fell back to 1:1 skill mapping.",
        )


def apply_bot_drafts(
    drafts: Sequence[BotDraft],
    target_dir: Path,
    *,
    model: str = "",
) -> list[Path]:
    """Persist ``drafts`` as validated ``BotSpec`` files under ``target_dir``."""
    out_dir = Path(target_dir).expanduser()
    used_ids: set[str] = set()
    written: list[Path] = []
    model_value = model.strip() or None

    for draft in drafts:
        bot_id = _sanitize_bot_id(draft.id or draft.name, used_ids)
        display_name = draft.name.strip() or bot_id
        skills_allow = tuple(s.strip() for s in draft.skills_allow if s.strip())
        extra_dirs = tuple(d.strip() for d in draft.extra_skill_dirs if d.strip())
        tools_allow = _READ_ONLY_TOOLS if draft.read_only else _WRITE_TOOLS
        workspace_root = draft.workspace_root.strip() or None

        spec = BotSpec(
            metadata=BotMetadata(
                id=bot_id,
                name=display_name,
                enabled=True,
                description=draft.description,
            ),
            runtime=BotRuntimeSpec(
                model=model_value,
                system_prompt=draft.system_prompt or None,
            ),
            capabilities=BotCapabilitiesSpec(
                read_only=draft.read_only,
                tools_allow=tools_allow,
                skills=SkillsCapabilitySpec(
                    enabled=bool(skills_allow or extra_dirs),
                    allow=skills_allow or None,
                    extra_dirs=extra_dirs,
                ),
            ),
            workspace=WorkspaceSpec(
                mode="per_project",
                root=workspace_root,
            ),
        )
        written.append(save_bot_spec(spec, out_dir))
    return written


__all__ = [
    "SKILL_GLOBS",
    "BotDraft",
    "DiscoveredSkill",
    "ImportScanResult",
    "apply_bot_drafts",
    "build_fallback_drafts",
    "discover_directory_skills",
    "scan_directory_for_bots",
]
