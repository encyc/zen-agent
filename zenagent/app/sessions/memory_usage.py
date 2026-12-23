"""Per-entry memory usage: a machine-local sidecar of which notes get used.

The prompt index is ordered by ``updated`` alone, so a note nobody has opened
in months competes with one written an hour ago. The signal that says which
notes matter (a read, a search hit, a write) is only visible in the agent's
tool stream, and the tool itself must not record it: ``memory`` is
``approval="read"`` and a read-tier tool never writes to disk
(``zenagent/app/permissions.py``, ``zenagent/agent/session_index.py``).

So an app-layer event observer watches ``tool_execution_end`` for the two
memory tools and appends one line to ``memory-usage.jsonl`` beside
``metrics.jsonl`` — machine-local, never committed, never part of the
git-shared library. Every failure degrades to "no stats": a torn line, a bad
directory or an unwritable file may never disturb a run.

The scoring function (:func:`importance`) lives in the kernel
(``agent/memory_store.py``) so the store can order the index without importing
the app layer; it is re-exported here for the callers that already know app
names.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from zenagent.agent.memory_store import importance
from zenagent.project import project_dir

__all__ = [
    "MemoryUsageObserver",
    "importance",
    "load_usage",
    "memory_usage_path",
]

#: File appended to the per-project state dir (next to ``metrics.jsonl``).
USAGE_FILENAME = "memory-usage.jsonl"

#: Bytes read from the tail of the sidecar; older lines are ignored on purpose.
TAIL_BYTES = 2 * 1024 * 1024

#: Tools whose calls are usage.
_MEMORY_TOOLS = frozenset({"memory", "memory_write"})


def memory_usage_path(root: Path) -> Path:
    """Where this project's memory usage lives (never inside the project)."""
    return project_dir(root=root) / USAGE_FILENAME


def _empty() -> dict:
    return {"reads": 0, "search_hits": 0, "writes": 0, "last_hit": None}


def load_usage(path: Path | None) -> dict[str, dict]:
    """Fold the sidecar into ``{entry_id: {reads, search_hits, writes, last_hit}}``.

    Read-only and total: a missing file, a torn line, a line with the wrong
    types or an unreadable path all contribute nothing instead of raising.
    """
    if path is None:
        return {}
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            if size > TAIL_BYTES:
                handle.seek(size - TAIL_BYTES)
            raw = handle.read()
    except OSError:
        return {}
    usage: dict[str, dict] = {}
    for line in raw.decode("utf-8", errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        op = event.get("op")
        entry_id = event.get("id")
        if not isinstance(op, str) or not isinstance(entry_id, str):
            continue
        bucket = usage.setdefault(entry_id, _empty())
        if op == "read":
            bucket["reads"] += 1
        elif op == "search_hit":
            bucket["search_hits"] += 1
        elif op in ("add", "update", "delete"):
            bucket["writes"] += 1
        else:
            continue
        stamp = event.get("ts")
        if isinstance(stamp, str) and (
            bucket["last_hit"] is None or stamp > bucket["last_hit"]
        ):
            bucket["last_hit"] = stamp
    return usage


class MemoryUsageObserver:
    """Agent listener: one usage line per memory tool call (never blocks a run)."""

    def __init__(
        self, path: Path, *, session: Callable[[], str | None] | None = None
    ) -> None:
        self.path = Path(path)
        self._session = session

    def attach(self, agent) -> None:
        agent.subscribe(self)

    def __call__(self, event) -> None:
        if event.type != "tool_execution_end":
            return
        if event.tool_name not in _MEMORY_TOOLS or event.is_error:
            return
        details = getattr(event.result, "details", None) or {}
        args = event.args if isinstance(event.args, dict) else {}
        action = str(details.get("action") or args.get("action") or "")
        ts = _now_iso()
        session = self._session() if self._session is not None else None
        for entry_id in self._targets(action, details, args):
            self._append(ts, _op_for(action), entry_id, session)

    @staticmethod
    def _targets(action: str, details: dict, args: dict) -> list[str]:
        if action == "search":
            raw = details.get("ids")
            return [item for item in raw if isinstance(item, str)] if isinstance(raw, list) else []
        entry_id = details.get("id") or args.get("id")
        return [entry_id] if isinstance(entry_id, str) and entry_id else []

    def _append(self, ts: str, op: str, entry_id: str, session: str | None) -> None:
        line = json.dumps(
            {"ts": ts, "op": op, "id": entry_id, "session": session},
            ensure_ascii=False,
        ) + "\n"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError:
            return  # telemetry is advisory: never disturb the run


def _op_for(action: str) -> str:
    return "search_hit" if action == "search" else action


def _now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S")
