"""Session-scoped sidecar persistence for Coding Swarm.

Layout mirrors :mod:`zenagent.subagent.store`::

    <sessions dir>/swarms/<session stem>/
    ├── state.json
    ├── board.jsonl
    ├── archives/
    └── members/
        └── <name>.jsonl
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
from pathlib import Path

from zenagent.swarm.types import SwarmState, validate_member_name
from zenagent.types import Message, message_from_json

__all__ = [
    "SWARMS_DIRNAME",
    "SwarmStore",
    "swarm_dir",
    "trash_swarm_dir",
]

SWARMS_DIRNAME = "swarms"


def swarm_dir(session_path: str | Path) -> Path:
    """``<sessions dir>/swarms/<session stem>/`` for one session file."""
    path = Path(session_path)
    return path.parent / SWARMS_DIRNAME / path.stem


def trash_swarm_dir(session_path: str | Path, trash_dir: str | Path) -> Path | None:
    """Move a deleted session's swarm directory into the trash."""
    source = swarm_dir(session_path)
    if not source.is_dir():
        return None
    try:
        trash = Path(trash_dir)
        trash.mkdir(parents=True, exist_ok=True)
        stem = Path(session_path).stem
        target = trash / f"{stem}.swarm"
        if target.exists():
            target = trash / f"{stem}-{int(time.time())}.swarm"
        shutil.move(str(source), str(target))
        return target
    except OSError:
        return None


class SwarmStore:
    """Manages ``state.json``, ``archives/``, and ``members/<name>.jsonl``."""

    def __init__(self, root: str | Path) -> None:
        self._root = Path(root)

    @property
    def root(self) -> Path:
        return self._root

    @property
    def state_path(self) -> Path:
        return self._root / "state.json"

    @property
    def board_path(self) -> Path:
        return self._root / "board.jsonl"

    @property
    def members_dir(self) -> Path:
        return self._root / "members"

    @property
    def archives_dir(self) -> Path:
        return self._root / "archives"

    def load_state(self) -> SwarmState | None:
        """Load persisted ``state.json``, or return None if absent/unreadable."""
        if not self.state_path.is_file():
            return None
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict):
            return None
        try:
            return SwarmState.from_json(raw)
        except (KeyError, TypeError, ValueError):
            return None

    def save_state(self, state: SwarmState) -> None:
        """Atomically persist ``state.json`` via temp file + ``os.replace``."""
        payload = json.dumps(state.to_json(), ensure_ascii=False, indent=2) + "\n"
        _atomic_write_text(self.state_path, payload)

    def archive_current(self) -> Path | None:
        """Move existing ``state.json``, ``board.jsonl``, and ``members/`` to ``archives/``."""
        candidates = [
            path
            for path in (self.state_path, self.board_path, self.members_dir)
            if path.exists()
        ]
        if not candidates:
            return None

        self.archives_dir.mkdir(parents=True, exist_ok=True)
        stamp = str(int(time.time()))
        dest = self.archives_dir / stamp
        suffix = 1
        while dest.exists():
            dest = self.archives_dir / f"{stamp}-{suffix}"
            suffix += 1
        dest.mkdir(parents=True, exist_ok=False)

        for src in candidates:
            shutil.move(str(src), str(dest / src.name))
        return dest

    def member_transcript_path(self, name: str) -> Path:
        """Return ``members/<name>.jsonl`` after validating the member name."""
        if name != "coordinator":
            validate_member_name(name)
        return self.members_dir / f"{name}.jsonl"

    def load_member_messages(self, name: str) -> list[Message]:
        """Load a member's JSONL transcript using ``message_from_json``."""
        path = self.member_transcript_path(name)
        if not path.is_file():
            return []
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return []
        messages: list[Message] = []
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            try:
                messages.append(message_from_json(payload))
            except (TypeError, ValueError):
                continue
        return messages

    def save_member_messages(self, name: str, messages: list[Message]) -> None:
        """Atomically write a member's messages to ``members/<name>.jsonl``."""
        path = self.member_transcript_path(name)
        lines = [
            json.dumps(message.to_json(), ensure_ascii=False) for message in messages
        ]
        content = ("\n".join(lines) + "\n") if lines else ""
        _atomic_write_text(path, content)

    def fork_member_messages(
        self, source_messages: list[Message], target_name: str
    ) -> None:
        """Seed ``target_name``'s transcript with a snapshot of ``source_messages``."""
        self.save_member_messages(target_name, list(source_messages))


def _atomic_write_text(path: Path, content: str) -> None:
    """Write ``content`` to ``path`` atomically via a same-directory temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
