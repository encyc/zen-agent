"""Session-scoped subagent transcripts: one JSONL file per subagent call.

Layout mirrors :mod:`zenagent.agent.artifacts`::

    <sessions dir>/subagents/<session stem>/<call_id>.jsonl

Each file holds a ``meta`` header, ``Message.to_json()`` lines (with optional
``compaction`` boundary records), and an ``end`` footer. Writing is
best-effort: any ``OSError`` degrades that call to stopped/memory-only.
"""

from __future__ import annotations

import builtins
import json
import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from zenagent.subagent.config import SubagentLimits
from zenagent.types import Message, message_from_json

__all__ = [
    "SUBAGENTS_DIRNAME",
    "SubagentMeta",
    "SubagentStore",
    "carry_subagent_dir",
    "subagent_dir",
    "trash_subagent_dir",
]

SUBAGENTS_DIRNAME = "subagents"
_TAIL_BYTES = 4096
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
_SUBAGENT_STATUSES = ("ok", "error", "aborted", "truncated", "interrupted")


def subagent_dir(session_path: str | Path) -> Path:
    """``<sessions dir>/subagents/<session stem>/`` for one session file."""
    path = Path(session_path)
    return path.parent / SUBAGENTS_DIRNAME / path.stem


def carry_subagent_dir(
    old_session: str | Path,
    new_session: str | Path,
    *,
    skip: set[str] | None = None,
) -> None:
    """Copy a session's subagent transcripts to its continuation (fork/undo/retry)."""
    source = subagent_dir(old_session)
    if not source.is_dir():
        return
    skip_stems = skip or set()
    try:
        target = subagent_dir(new_session)
        target.parent.mkdir(parents=True, exist_ok=True)

        def _skip_inflight(_dir: str, files: list[str]) -> list[str]:
            return [
                name
                for name in files
                if name.endswith(".jsonl")
                and name[: -len(".jsonl")] in skip_stems
            ]

        shutil.copytree(source, target, dirs_exist_ok=True, ignore=_skip_inflight)
    except OSError:
        return


def trash_subagent_dir(session_path: str | Path, trash_dir: str | Path) -> Path | None:
    """Move a deleted session's subagent transcripts into the trash."""
    source = subagent_dir(session_path)
    if not source.is_dir():
        return None
    try:
        trash = Path(trash_dir)
        trash.mkdir(parents=True, exist_ok=True)
        stem = Path(session_path).stem
        target = trash / f"{stem}.subagents"
        if target.exists():
            target = trash / f"{stem}-{int(time.time())}.subagents"
        shutil.move(str(source), str(target))
        return target
    except OSError:
        return None


@dataclass(frozen=True)
class SubagentMeta:
    """Header and footer metadata of one subagent transcript."""

    call_id: str
    name: str
    model: str
    started_at: float
    status: str = "running"
    duration_ms: int = 0
    cost: float = 0.0
    tokens: int = 0
    truncated: bool = False
    delegation_depth: int = 0
    resumed_from: str = ""
    profile: str = ""
    worktree_used: bool = False
    worktree_path: str = ""
    worktree_branch: str = ""
    worktree_base_sha: str = ""


class SubagentStore:
    """One session's subagent transcripts (memory-only without a session)."""

    def __init__(
        self,
        session_path: str | Path | None,
        limits: SubagentLimits | None = None,
    ) -> None:
        self._limits = limits or SubagentLimits()
        self._session: Path | None = None
        self._directory: Path | None = None
        self._written: dict[str, int] = {}
        self._stopped: set[str] = set()
        self._memory: dict[str, dict[str, Any]] = {}
        self.bind_session(session_path)

    def bind_session(self, session_path: str | Path | None) -> None:
        """Point the store at another session (``None`` = memory-only)."""
        self._session = Path(session_path) if session_path is not None else None
        self._directory = (
            subagent_dir(self._session) if self._session is not None else None
        )
        self._written.clear()
        self._stopped.clear()
        self._memory.clear()

    def begin(
        self,
        call_id: str,
        name: str,
        model: str,
        *,
        delegation_depth: int = 0,
        resumed_from: str = "",
        profile: str = "",
        tier: str = "",
        route_fallback: str = "",
    ) -> None:
        """Start a transcript: write the header line (or keep it in memory)."""
        started_at = time.time()
        if self._directory is None:
            self._memory[call_id] = {
                "name": name,
                "model": model,
                "started_at": started_at,
                "status": "running",
                "duration_ms": 0,
                "cost": 0.0,
                "tokens": 0,
                "delegation_depth": delegation_depth,
                "resumed_from": resumed_from,
                "profile": profile,
                "tier": tier,
                "route_fallback": route_fallback,
                "worktree_used": False,
                "worktree_path": "",
                "worktree_branch": "",
                "worktree_base_sha": "",
                "messages": [],
            }
            return
        path = self._path(call_id)
        if path is None:
            return
        try:
            self._directory.mkdir(parents=True, exist_ok=True)
            _chmod(self._directory, 0o700)
            path.write_text("", encoding="utf-8")
            _chmod(path, 0o600)
            meta: dict[str, Any] = {
                "type": "meta",
                "call_id": call_id,
                "name": name,
                "model": model,
                "started_at": started_at,
            }
            if delegation_depth > 0:
                meta["delegationDepth"] = delegation_depth
            if resumed_from:
                meta["resumed_from"] = resumed_from
            if profile:
                meta["profile"] = profile
            if tier:
                meta["tier"] = tier
            if route_fallback:
                meta["route_fallback"] = route_fallback
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(meta, ensure_ascii=False) + "\n")
            self._written[call_id] = 0
            self._prune()
        except OSError:
            self._stopped.add(call_id)

    def append(self, call_id: str, messages: list[Message]) -> None:
        """Append messages added since the last append or compaction."""
        if self._directory is None:
            entry = self._memory.get(call_id)
            if entry is not None:
                entry["messages"] = list(messages)
            return
        path = self._path(call_id)
        if path is None or call_id in self._stopped or not path.is_file():
            return
        written = self._written.get(call_id, 0)
        pending = messages[written:]
        if not pending:
            return
        try:
            lines = [
                json.dumps(message.to_json(), ensure_ascii=False) for message in pending
            ]
            size = path.stat().st_size + sum(len(line) + 1 for line in lines)
            if size > self._limits.max_file_bytes:
                with path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps({"type": "truncated"}) + "\n")
                self._stopped.add(call_id)
                return
            with path.open("a", encoding="utf-8") as handle:
                for line in lines:
                    handle.write(line + "\n")
                handle.flush()
            self._written[call_id] = len(messages)
        except OSError:
            self._stopped.add(call_id)

    def record_compaction(
        self,
        call_id: str,
        compacted_messages: list[Message],
        *,
        dropped: int,
        before: int,
        after: int,
    ) -> None:
        """Write a compaction boundary and reset the append cursor."""
        if self._directory is None:
            entry = self._memory.get(call_id)
            if entry is not None:
                entry["messages"] = list(compacted_messages)
            return
        path = self._path(call_id)
        if path is None or call_id in self._stopped or not path.is_file():
            return
        try:
            marker = json.dumps(
                {
                    "type": "compaction",
                    "dropped": dropped,
                    "before": before,
                    "after": after,
                },
                ensure_ascii=False,
            )
            lines = [
                marker,
                *[
                    json.dumps(message.to_json(), ensure_ascii=False)
                    for message in compacted_messages
                ],
            ]
            with path.open("a", encoding="utf-8") as handle:
                for line in lines:
                    handle.write(line + "\n")
                handle.flush()
            self._written[call_id] = len(compacted_messages)
        except OSError:
            self._stopped.add(call_id)

    def finish(
        self,
        call_id: str,
        *,
        status: str,
        duration_ms: int,
        cost: float,
        tokens: int,
        worktree_used: bool = False,
        worktree_path: str = "",
        worktree_branch: str = "",
        worktree_base_sha: str = "",
    ) -> None:
        """Write the footer line with terminal stats and worktree metadata."""
        if self._directory is None:
            memory = self._memory.get(call_id)
            if memory is not None:
                memory.update(
                    status=status,
                    duration_ms=duration_ms,
                    cost=cost,
                    tokens=tokens,
                    worktree_used=worktree_used,
                    worktree_path=worktree_path,
                    worktree_branch=worktree_branch,
                    worktree_base_sha=worktree_base_sha,
                )
            return
        path = self._path(call_id)
        if path is None or not path.is_file():
            return
        footer: dict[str, Any] = {
            "type": "end",
            "status": status,
            "duration_ms": duration_ms,
            "cost": cost,
            "tokens": tokens,
        }
        if worktree_used or worktree_path or worktree_branch or worktree_base_sha:
            footer["worktree_used"] = worktree_used
            footer["worktree_path"] = worktree_path
            footer["worktree_branch"] = worktree_branch
            footer["worktree_base_sha"] = worktree_base_sha
        try:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(footer, ensure_ascii=False) + "\n")
                handle.flush()
        except OSError:
            self._stopped.add(call_id)
        self._prune()

    def update_worktree_meta(
        self,
        call_id: str,
        *,
        worktree_used: bool,
        worktree_path: str = "",
        worktree_branch: str = "",
        worktree_base_sha: str = "",
    ) -> None:
        """Persist finalized worktree metadata onto the transcript's ``end`` record."""
        if self._directory is None:
            memory = self._memory.get(call_id)
            if memory is not None:
                memory.update(
                    worktree_used=worktree_used,
                    worktree_path=worktree_path,
                    worktree_branch=worktree_branch,
                    worktree_base_sha=worktree_base_sha,
                )
            return
        path = self._path(call_id)
        if path is None or not path.is_file():
            return
        try:
            existing = _read_meta(path)
            footer: dict[str, Any] = {
                "type": "end",
                "status": existing.status if existing is not None else "ok",
                "duration_ms": existing.duration_ms if existing is not None else 0,
                "cost": existing.cost if existing is not None else 0.0,
                "tokens": existing.tokens if existing is not None else 0,
                "worktree_used": worktree_used,
                "worktree_path": worktree_path,
                "worktree_branch": worktree_branch,
                "worktree_base_sha": worktree_base_sha,
            }
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(footer, ensure_ascii=False) + "\n")
                handle.flush()
        except OSError:
            self._stopped.add(call_id)

    def list(self) -> list[SubagentMeta]:
        """Every known transcript, newest first (disk wins over memory)."""
        metas: list[SubagentMeta] = []
        seen: set[str] = set()
        if self._directory is not None and self._directory.is_dir():
            for path in self._directory.glob("*.jsonl"):
                meta = _read_meta(path)
                if meta is not None:
                    metas.append(meta)
                    seen.add(meta.call_id)
        for call_id, memory in self._memory.items():
            if call_id not in seen:
                metas.append(_meta_from_memory(call_id, memory))
        metas.sort(key=lambda meta: meta.started_at, reverse=True)
        return metas

    def meta(self, call_id: str) -> SubagentMeta | None:
        """Metadata for one transcript, or None if not found."""
        path = self._path(call_id)
        if path is not None and path.is_file():
            return _read_meta(path)
        memory = self._memory.get(call_id)
        if memory is not None:
            return _meta_from_memory(call_id, memory)
        return None

    def load(self, call_id: str) -> builtins.list[Message] | None:
        """Replay messages from the latest compaction boundary (or memory cache)."""
        if self._directory is None:
            entry = self._memory.get(call_id)
            return list(entry["messages"]) if entry is not None else None
        path = self._path(call_id)
        if path is None or not path.is_file():
            return None
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return None
        return _replay_messages(text)

    def path_for(self, call_id: str) -> str:
        """Path of one call's transcript (empty when memory-only)."""
        path = self._path(call_id)
        return str(path) if path is not None else ""

    def _path(self, call_id: str) -> Path | None:
        if self._directory is None:
            return None
        safe = _UNSAFE.sub("_", str(call_id)).strip("._-")[:80] or "subagent"
        return self._directory / f"{safe}.jsonl"

    def _prune(self) -> None:
        directory = self._directory
        if directory is None:
            return
        try:
            files = [path for path in directory.glob("*.jsonl") if path.is_file()]
            if not files:
                return
            entries = sorted(files, key=lambda path: path.stat().st_mtime_ns)
            total = sum(path.stat().st_size for path in entries)
            while len(entries) > 1 and (
                len(entries) > self._limits.keep_transcripts
                or total > self._limits.max_total_bytes
            ):
                victim = entries.pop(0)
                total -= victim.stat().st_size
                victim.unlink(missing_ok=True)
        except OSError:
            return


def _replay_messages(text: str) -> list[Message]:
    messages: list[Message] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if not isinstance(payload, dict):
            continue
        kind = payload.get("type")
        if kind == "compaction":
            messages = []
            continue
        if kind in ("meta", "end", "truncated"):
            continue
        try:
            messages.append(message_from_json(payload))
        except (ValueError, TypeError):
            continue
    return messages


def _meta_from_memory(call_id: str, memory: dict[str, Any]) -> SubagentMeta:
    return SubagentMeta(
        call_id=call_id,
        name=str(memory.get("name") or ""),
        model=str(memory.get("model") or ""),
        started_at=float(memory.get("started_at") or 0.0),
        status=str(memory.get("status") or "running"),
        duration_ms=int(memory.get("duration_ms") or 0),
        cost=float(memory.get("cost") or 0.0),
        tokens=int(memory.get("tokens") or 0),
        delegation_depth=int(memory.get("delegation_depth") or 0),
        resumed_from=str(memory.get("resumed_from") or ""),
        profile=str(memory.get("profile") or ""),
        worktree_used=bool(memory.get("worktree_used", False)),
        worktree_path=str(memory.get("worktree_path") or ""),
        worktree_branch=str(memory.get("worktree_branch") or ""),
        worktree_base_sha=str(memory.get("worktree_base_sha") or ""),
    )


def _read_meta(path: Path) -> SubagentMeta | None:
    """Parse one transcript's header + tail; None when the header is unusable."""
    try:
        with path.open("rb") as handle:
            header = handle.readline().decode("utf-8", "replace")
            header_end = handle.tell()
            size = path.stat().st_size
            seek_pos = size - _TAIL_BYTES
            prefix = b""
            if seek_pos > header_end:
                handle.seek(seek_pos)
                first_fragment = handle.readline()
                if not first_fragment.endswith(b"\n"):
                    prefix = first_fragment
            tail = (prefix + handle.read()).decode("utf-8", "replace")
    except OSError:
        return None
    try:
        meta = json.loads(header)
    except ValueError:
        return None
    if not isinstance(meta, dict) or meta.get("type") != "meta":
        return None

    end, truncated = _scan_tail(tail)
    status = str(meta.get("status") or "")
    if end is not None:
        status = str(end.get("status") or "ok")
        if status not in _SUBAGENT_STATUSES:
            status = "ok"
    elif status == "":
        status = "interrupted"
    return SubagentMeta(
        call_id=str(meta.get("call_id") or path.stem),
        name=str(meta.get("name") or ""),
        model=str(meta.get("model") or ""),
        started_at=float(meta.get("started_at") or 0.0),
        status=status,
        duration_ms=int(end.get("duration_ms") or 0) if end else 0,
        cost=float(end.get("cost") or 0.0) if end else 0.0,
        tokens=int(end.get("tokens") or 0) if end else 0,
        truncated=truncated,
        delegation_depth=int(meta.get("delegationDepth") or 0),
        resumed_from=str(meta.get("resumed_from") or ""),
        profile=str(meta.get("profile") or ""),
        worktree_used=bool(end.get("worktree_used", False)) if end else False,
        worktree_path=str(end.get("worktree_path") or "") if end else "",
        worktree_branch=str(end.get("worktree_branch") or "") if end else "",
        worktree_base_sha=str(end.get("worktree_base_sha") or "") if end else "",
    )


def _scan_tail(tail: str) -> tuple[dict[str, Any] | None, bool]:
    """Return ``(end_payload, truncated)`` by scanning tail lines in reverse."""
    truncated = False
    end: dict[str, Any] | None = None
    for raw in reversed(tail.splitlines()):
        line = raw.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            truncated = True
            continue
        if not isinstance(payload, dict):
            continue
        if payload.get("type") == "truncated":
            truncated = True
            continue
        if payload.get("type") == "end" and end is None:
            end = payload
    return end, truncated


def _chmod(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        return
