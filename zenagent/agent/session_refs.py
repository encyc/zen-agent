"""Resolve what a ``--resume`` reference names.

The TUI, ``zen rpc`` and ``zen acp`` all accept a session id where a path is
also allowed, so the lookup lives apart from the transcript reader it points
at.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from zenagent import project

__all__ = ["resolve_session_reference"]

#: A session id is a transcript file stem; anything else must be a real path.
_SESSION_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]+")


def resolve_session_reference(reference: str | Path) -> Path | None:
    """The transcript a resume reference names: a path as given, or a bare id.

    Ids are unique per project, so an id shared by two projects keeps the first
    store in ``all_session_dirs`` order; a path always wins.
    """
    text = str(reference)
    direct = Path(text).expanduser()
    if direct.is_file():
        return direct
    if not _SESSION_ID_PATTERN.fullmatch(text):
        return None
    name = f"{text}.jsonl"
    override = os.environ.get("ZENAGENT_SESSIONS_DIR", "").strip()
    dirs = ([Path(override).expanduser()] if override else []) + project.all_session_dirs()
    for directory in dirs:
        candidate = directory / name
        if candidate.is_file():
            return candidate
    return None
