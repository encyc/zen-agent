"""Project-level housekeeping that belongs to no runtime slot.

Deleting a project is a *state* operation: the folder on disk is never
touched, only the machine-local history under ``~/.zenagent/projects/<key>``.
"""

from __future__ import annotations

import time
from pathlib import Path

from zenagent.project import project_sessions_dir
from zenagent.subagent.store import trash_subagent_dir
from zenagent.swarm.store import trash_swarm_dir

__all__ = ["trash_project_sessions"]


def trash_project_sessions(root: str | Path) -> int:
    """Move every saved transcript of ``root`` into ``sessions/.trash/``.

    Archived transcripts are ordinary files in the same directory, so they
    travel too. A session's subagent transcripts move alongside it. A file
    that cannot be moved survives visibly rather than failing the whole
    delete — the same policy ``SessionManager.delete`` uses. Returns how many
    transcripts moved.
    """
    directory = project_sessions_dir(root=root)
    if not directory.is_dir():
        return 0
    trash = directory / ".trash"
    moved = 0
    for path in sorted(directory.glob("*.jsonl")):
        try:
            trash.mkdir(parents=True, exist_ok=True)
            target = trash / path.name
            if target.exists():
                target = trash / f"{path.stem}-{time.strftime('%H%M%S')}.jsonl"
            path.replace(target)
        except OSError:
            continue  # a session we cannot move survives, visibly
        moved += 1
        trash_subagent_dir(path, trash)
        trash_swarm_dir(path, trash)
    return moved
