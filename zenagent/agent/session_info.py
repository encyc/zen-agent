"""Lightweight session metadata and summary extraction (leaf module)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from zenagent.agent.session_sidecars import read_session_titles
from zenagent.types import AssistantMessage, Message, UserMessage, message_from_json

__all__ = [
    "SessionInfo",
    "brief",
    "goal_objective",
    "read_session_info",
    "summarize_session_info",
]

#: Characters that commonly start a Markdown line and carry no title meaning.
_MARKDOWN_PREFIX_CHARS = "#>-*+`"

#: Envelope record type written at the head of a session file.
_HEADER_TYPE = "session"
_ENVELOPE_RECORD_TYPES = frozenset({_HEADER_TYPE})


def _clean_title_line(line: str) -> str:
    """Flatten one line and drop leading Markdown punctuation."""
    flat = " ".join(line.split())
    return flat.lstrip(_MARKDOWN_PREFIX_CHARS + " ").strip()


def brief(text: str, *, limit: int = 40) -> str:
    """First readable line of ``text``, flattened and shortened for display."""
    cleaned = ""
    for line in text.splitlines():
        cleaned = _clean_title_line(line)
        if cleaned:
            break
    if not cleaned:
        return "(empty)"
    if limit <= 0:
        return ""
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"


def goal_objective(text: str) -> str:
    """The ``<objective>`` body of a goal turn; ``""`` when there is none."""
    start = text.find("<objective>")
    if start < 0:
        return ""
    start += len("<objective>")
    end = text.find("</objective>", start)
    return text[start:end].strip() if end >= 0 else text[start:].strip()


def goal_record_objective(records: list[dict]) -> str:
    """The newest goal record's objective; empty when the file has no goal."""
    for record in reversed(records):
        if record.get("type") != "goal":
            continue
        goal = record.get("goal")
        if isinstance(goal, dict):
            objective = goal.get("objective")
            if isinstance(objective, str) and objective.strip():
                return objective.strip()
    return ""


def session_started(records: list[dict]) -> bool:
    """True once the file records more than its envelope (the header)."""
    return any(record.get("type") not in _ENVELOPE_RECORD_TYPES for record in records)


def title_from_messages(messages: list[Message]) -> str:
    """Brief of the first text user message; a goal turn uses its objective."""
    first_goal = ""
    for message in messages:
        if isinstance(message, UserMessage) and isinstance(message.content, str):
            if message.goal:
                if not first_goal:
                    first_goal = message.content
                continue
            return brief(message.content)
    if first_goal:
        objective = goal_objective(first_goal)
        if objective:
            return brief(objective)
    return "(empty)"


@dataclass
class SessionInfo:
    """Cheap description of a saved session for listings."""

    path: Path
    mtime: float
    messages: int
    title: str
    project: str = ""
    #: Header ``createdAt``, or mtime for legacy files without a header.
    created_at: float = 0.0
    #: Provider model id of the last assistant message; empty when none.
    model: str = ""
    #: Header ``derivedFrom``; empty for an original session.
    derived_from: str = ""
    #: True when the file holds more than its envelope (the header): a run
    #: in progress, a goal, or a stored conversation.
    started: bool = False
    #: True when the archive sidecar puts this session away; filled by
    #: :func:`list_sessions` (the index cache does not know the sidecar).
    archived: bool = False
    #: When the session was archived (epoch seconds); 0.0 when it was not.
    archived_at: float = 0.0


def summarize_session_info(
    path: Path,
    messages: list[Message],
    records: list[dict],
    header: dict | None,
    *,
    titles: dict[str, str] | None = None,
) -> SessionInfo:
    """Assemble ``SessionInfo`` from already-parsed transcript pieces."""
    overrides = read_session_titles(path.parent) if titles is None else titles
    mtime = path.stat().st_mtime
    created_at = mtime
    if header is not None:
        raw = header.get("createdAt")
        if isinstance(raw, (int, float)):
            created_at = float(raw)
    model = next(
        (
            message.model
            for message in reversed(messages)
            if isinstance(message, AssistantMessage)
        ),
        "",
    )
    derived_from = ""
    if header is not None:
        raw = header.get("derivedFrom")
        if isinstance(raw, str):
            derived_from = raw
    title = overrides.get(path.name) or title_from_messages(messages)
    if title == "(empty)":
        objective = goal_record_objective(records)
        if objective:
            title = brief(objective)
    return SessionInfo(
        path=path,
        mtime=mtime,
        messages=len(messages),
        title=title,
        created_at=created_at,
        model=model,
        derived_from=derived_from,
        started=session_started(records),
    )


def read_session_info(
    path: Path, *, titles: dict[str, str] | None = None
) -> SessionInfo:
    """Parse ``path`` directly and return its ``SessionInfo``."""
    target = Path(path)
    messages: list[Message] = []
    records: list[dict] = []
    header: dict | None = None
    had_warning = False
    if target.is_file():
        for raw in target.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                had_warning = True
                continue
            if (
                isinstance(record, dict)
                and "role" not in record
                and isinstance(record.get("type"), str)
            ):
                records.append(record)
                if record["type"] == _HEADER_TYPE and header is None:
                    header = record
                continue
            try:
                messages.append(message_from_json(record))
            except (ValueError, TypeError):
                had_warning = True
    if not messages and had_warning:
        raise ValueError(f"{target.name} is unreadable")
    return summarize_session_info(target, messages, records, header, titles=titles)
