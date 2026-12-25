"""Skills: markdown playbooks the model loads on demand.

A skill is a directory with a ``SKILL.md``:

    ---
    name: pdf-report
    description: Build a PDF status report from a CSV
    ---
    (instructions the model reads when it decides the skill applies)

Only the name + a short routing hint go into the system prompt; the body is
fetched with the ``read_skill`` tool, so a large library costs little context.

The hint is the part worth reading carefully. A SKILL.md description is written
for a human and is often 200-1000 characters of prose; pasting it into the
system prompt at 150 skills is the dominant prompt cost. Two things keep it in
check, both in :func:`routing_hint`:

* **Deterministic preview** — the first sentence plus the trigger clause
  (``Use when…`` / ``当…时``), cut at a clause boundary. No model call, no
  network, available in the first millisecond of a session.
* **A model-compressed hint**, when one has been cached (:mod:`zenagent.llm_hints`).
  The preview is what ships until that lands, and what ships forever if the
  provider is unreachable — a skill library must never be blocked on a
  background call.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.frontmatter import parse_frontmatter
from zenagent.prompts import tool_description
from zenagent.prompts.registry import read_block
from zenagent.prompts.render import render
from zenagent.types import TextContent

__all__ = [
    "MAX_INDEX_BYTES",
    "MAX_SKILL_BODY_BYTES",
    "SKILL_FILE",
    "HintFn",
    "Skill",
    "build_skill_tool",
    "default_skill_roots",
    "discover_skills",
    "duplicate_skill_details",
    "format_skill_entries",
    "routing_hint",
    "skills_prompt_index",
]

#: The file that marks a directory as a skill.
SKILL_FILE = "SKILL.md"

#: Cap for the skill index injected into the system prompt.
#:
#: Sized for a real library, not a demo one: the superpowers set (17 skills)
#: plus mattpocock/skills (31) renders to ~8.8 KB of index text, so the old
#: 4 KB cap silently dropped 26 of 48 skills from the prompt. Past the cap
#: entries degrade to ``... more skills omitted`` and the names stay visible in
#: the ``read_skill`` tool description, so the failure mode is "no hint", not
#: "unusable".
MAX_INDEX_BYTES = 12288

#: Cap for a skill body returned by ``read_skill``.
MAX_SKILL_BODY_BYTES = 32768

#: Cap for a derived description line.
_MAX_DESCRIPTION = 120

#: Default cap for one routing hint (``[limits.skills].description_chars``).
#:
#: Measured on a 178-skill library (``~/.zenagent`` + ``~/.agents``): 90 chars
#: renders to ~12.3 KB, i.e. it fits :data:`MAX_INDEX_BYTES` on its own. Below
#: 70 the hints stop carrying a trigger clause and degrade into headline-only,
#: so the shrink ladder floors there.
DEFAULT_DESCRIPTION_CHARS = 90

#: Sentence boundaries that end a description's first sentence.
_SENTENCE_END = re.compile(r"(?<=[.。!?！？])\s*")

#: The clause that says *when* to use a skill — the half a hint must keep.
_TRIGGER = re.compile(
    r"(?i)(?:use (?:this )?(?:when|for|if|before|after)"
    r"|triggers? (?:on|when)|activate when|invoke (?:for|when)"
    r"|when (?:the user|you)|当[^，。]{0,18}时|需要[^，。]{0,18}时)"
)


@dataclass
class Skill:
    """One discovered skill."""

    name: str
    description: str
    path: Path
    body: str


#: How a skill's index line is produced: ``(skill, limit) -> hint``.
#:
#: The default is :func:`routing_hint`; the runtime passes a lookup that prefers a
#: model-compressed hint and falls back to that preview.
HintFn = Callable[["Skill", int], str]


def _first_line(text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            return stripped[:_MAX_DESCRIPTION]
    return ""


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_END.split(" ".join(text.split())) if part.strip()]


def _trigger_sentence(sentences: list[str]) -> str:
    """The sentence that names the trigger, preferring one after the headline."""
    for sentence in sentences[1:]:
        if _TRIGGER.search(sentence):
            return sentence
    for sentence in sentences:
        if _TRIGGER.search(sentence):
            return sentence
    return ""


def _cut(text: str, limit: int) -> str:
    """Truncate at a clause boundary near ``limit``, marking the cut with ``…``."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    for separator in ("; ", ", ", "，", " — ", " - "):
        at = head.rfind(separator)
        if at > limit * 0.55:
            return head[:at].rstrip(" ,;，；-—") + "…"
    at = head.rfind(" ")
    return (head[:at] if at > limit * 0.5 else head).rstrip(" ,;，；-—") + "…"


def routing_hint(description: str, limit: int = DEFAULT_DESCRIPTION_CHARS) -> str:
    """A SKILL.md description -> one line that says what *and* when.

    The headline sentence answers "what is this"; the trigger sentence answers
    the question the model is actually asking ("does this apply *now*"). Keeping
    both, each cut at a clause boundary, is what makes a 90-character line more
    useful than a 200-character one truncated mid-word.

    Deliberately pure and deterministic: it must be cheap enough to run on every
    session start and predictable enough to test.
    """
    if not description:
        return ""
    sentences = _sentences(description)
    if not sentences:
        return ""
    headline = sentences[0]
    trigger = _trigger_sentence(sentences)
    if not trigger or trigger == headline:
        return _cut(headline, limit)
    head = _cut(headline, int(limit * 0.6))
    return f"{head} {_cut(trigger, max(24, limit - len(head) - 1))}".strip()


def _scan_skills(roots: Sequence[str | Path]) -> tuple[list[Skill], list[str], list[str]]:
    """One pass over the roots: ``(skills, warnings, diverged_duplicates)``.

    ``diverged_duplicates`` names both files ("kept (shadowed)") so `zen
    doctor` can list what the one-line startup warning only counts.
    """
    skills: dict[str, Skill] = {}
    warnings: list[str] = []
    duplicated: list[str] = []
    for root in roots:
        directory_root = Path(root).expanduser()
        if not directory_root.is_dir():
            continue
        for directory in sorted(
            path for path in directory_root.iterdir() if path.is_dir()
        ):
            path = directory / SKILL_FILE
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                warnings.append(f"{path}: cannot read ({exc})")
                continue
            meta, body, problem = parse_frontmatter(text)
            if problem is not None:
                warnings.append(f"{path}: {problem}")
                continue
            name = meta.get("name") or directory.name
            description = (
                meta.get("description") or _first_line(body) or "(no description)"
            )
            kept = skills.get(name)
            if kept is not None:
                if kept.description != description or kept.body != body:
                    duplicated.append(f"{path} ({kept.path})")
                continue
            skills[name] = Skill(
                name=name, description=description, path=path, body=body
            )
    return list(skills.values()), warnings, duplicated


def discover_skills(roots: list[Path]) -> tuple[list[Skill], list[str]]:
    """Find ``<root>/<dir>/SKILL.md`` skills; returns ``(skills, warnings)``.

    Roots are searched in order and the first definition of a name wins, so put
    the project root before the user root to let a project override a global
    skill.

    Duplicates are quiet when the two files are the same skill (a ``.agents``
    library symlinked or copied into ``.zenagent`` is the normal case, not a
    mistake) and a warning only when the shadowed copy differs — that is the one
    a user wants to know about. Diverged duplicates are one fact about the
    library, not one line per skill (9 forks printed 9 startup lines,
    2026-12-25): one warning counts them and points at `zen doctor`, which
    lists both paths (``duplicate_skill_details``).
    """
    skills, warnings, duplicated = _scan_skills(roots)
    if duplicated:
        count = len(duplicated)
        noun = "skill differs" if count == 1 else "skills differ"
        warnings.append(
            f"{count} duplicate {noun} between skill roots; "
            "run `zen doctor` to list them (keeping the earlier root's copy)"
        )
    return skills, warnings


def duplicate_skill_details(roots: Sequence[str | Path] | None = None) -> list[str]:
    """``"<shadowed path> (<kept path>)"`` for every diverged duplicate skill.

    Defaults to the default skill roots; `zen doctor` prints these.
    """
    if roots is None:
        roots = default_skill_roots(Path.cwd())
    _skills, _warnings, duplicated = _scan_skills(roots)
    return duplicated


def build_skill_tool(
    skills: list[Skill], max_body_bytes: int = MAX_SKILL_BODY_BYTES
) -> AgentTool:
    """The ``read_skill`` tool backed by the discovered skills.

    ``max_body_bytes`` comes from ``[limits.skills].max_body_bytes``; the module
    constant stays the default so tests and embedders keep working.
    """
    available = {skill.name: skill for skill in skills}
    names = ", ".join(sorted(available))

    async def execute(call_id, args, abort, on_update=None) -> ToolResultAgent:
        name = str(args.get("name", ""))
        skill = available.get(name)
        if skill is None:
            return ToolResultAgent(
                content=[
                    TextContent(
                        text=f"unknown skill {name!r}; available: {names or '(none)'}"
                    )
                ],
                is_error=True,
            )
        body = skill.body
        encoded = body.encode("utf-8")
        if len(encoded) > max_body_bytes:
            body = (
                encoded[:max_body_bytes].decode("utf-8", "replace")
                + "\n[... skill truncated ...]"
            )
        return ToolResultAgent(
            content=[TextContent(text=body)],
            details={"skill": skill.name, "path": str(skill.path)},
        )

    return AgentTool(
        name="read_skill",
        description=tool_description("read_skill", skill_count=str(len(available))),
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Skill name to load."}
            },
            "required": ["name"],
        },
        execute=execute,
        approval="read",
    )


def _render_entries(
    skills: list[Skill], hint_chars: int, hint: HintFn | None = None
) -> str:
    def resolve(skill: Skill) -> str:
        if hint is not None:
            return hint(skill, hint_chars)
        return routing_hint(skill.description, hint_chars)

    return "\n".join(f"- {skill.name}: {resolve(skill)}" for skill in skills)


def format_skill_entries(
    skills: list[Skill],
    max_bytes: int = MAX_INDEX_BYTES,
    hint_chars: int = DEFAULT_DESCRIPTION_CHARS,
    hint: HintFn | None = None,
) -> str:
    """Format the bounded ``- name: hint`` entries for the skills block.

    The header lives in ``zenagent/prompts/blocks/skills.md``; its rendered
    length is included in the byte cap so the visible index stays bounded.

    ``hint`` overrides the deterministic preview — the runtime passes the
    model-compressed lookup (:mod:`zenagent.llm_hints`), which falls back to the
    preview per skill. It stays a parameter instead of an import so this module
    keeps no dependency on providers or on the cache file.

    When the library outgrows the cap, the hints shrink before anything is
    dropped: a 30-character hint for every skill beats a full paragraph for
    half of them, because the model's first question is *which* skills exist,
    not what each one says in detail. Past the shrink floor the hints go and
    the names stay (one ``- name`` line each; ``read_skill`` loads the
    instructions), so a 200-skill library costs a name list, not a truncated
    one. Only a name list that itself overflows gets cut, with
    ``... more skills omitted``.
    """
    if not skills:
        return ""
    header = render(read_block("skills"), {"entries": ""})
    budget = max_bytes - len(header.encode("utf-8"))
    ladder = [hint_chars] + [step for step in (70, 55, 40) if step < hint_chars]
    for step in ladder:
        entries = _render_entries(skills, step, hint)
        if len(entries.encode("utf-8")) <= budget:
            return entries
    names = "\n".join(f"- {skill.name}" for skill in skills)
    if len(names.encode("utf-8")) <= budget:
        return names
    kept: list[str] = []
    for skill in skills:
        text = (
            hint(skill, ladder[-1])
            if hint is not None
            else routing_hint(skill.description, ladder[-1])
        )
        entry = f"- {skill.name}: {text}"
        if len((header + "\n".join([*kept, entry])).encode("utf-8")) > max_bytes:
            kept.append("- ... more skills omitted")
            break
        kept.append(entry)
    return "\n".join(kept)


def skills_prompt_index(
    skills: list[Skill],
    max_bytes: int = MAX_INDEX_BYTES,
    hint_chars: int = DEFAULT_DESCRIPTION_CHARS,
) -> str:
    """A bounded index of available skills for the system prompt."""
    entries = format_skill_entries(skills, max_bytes, hint_chars)
    if not entries:
        return ""
    return render(read_block("skills"), {"entries": entries})


def default_skill_roots(cwd: Path, *, include_shared: bool = True) -> list[Path]:
    """Project skills first (they override global ones), then the user's.

    The project directory is the nearest ancestor with a ``.git`` marker, so
    opening the agent in a subdirectory still finds the repository's skills.

    Four roots in two tiers. ``.zenagent`` (or active app dotdir) is own layout
    and wins; the ``.agents`` tier is the cross-harness convention (Codex,
    Cursor, Copilot and Gemini CLI read it), disabled when ``include_shared=False``.
    """
    from zenagent.project import find_project_root, project_dotdir_name, zenagent_home

    root = find_project_root(cwd)
    home = Path.home()
    roots = [root / project_dotdir_name() / "skills"]
    if include_shared:
        roots.append(root / ".agents" / "skills")
    roots.append(zenagent_home() / "skills")
    if include_shared:
        roots.append(home / ".agents" / "skills")
    return roots


def skill_source(path: Path, roots: list[Path]) -> str:
    """Label the root a skill came from: ``project``/``shared``/``global``.

    Two independent axes, derived from the *root*, never from the file's
    location: the tier (a root under the project vs under the user's home) and
    the layout (``.zenagent`` is zen's own; ``.agents`` is the cross-harness
    directory). A project skill in the shared directory is
    ``project-shared`` — the settings page needs both halves to tell a shared
    library from zen's own.

    Roots are matched in order, so the caller's precedence decides the label.
    """
    home = Path.home().expanduser()
    target = Path(path).expanduser()
    for root in roots:
        candidate = Path(root).expanduser()
        try:
            target.relative_to(candidate)
        except ValueError:
            continue
        shared = candidate.parent.name == ".agents"
        project = home != candidate and home not in candidate.parents
        if project:
            return "project-shared" if shared else "project"
        return "shared" if shared else "global"
    return "global"
