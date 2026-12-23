"""Where a memory library lives: the project's dot-directory, or the person's.

Project memory today is the only scope: ``<root>/<dotdir>/memory``. A personal
agent needs a second one — preferences and facts that follow the person across
projects (``~/.zenagent/memory``) — and the store should not grow a second
code path when that lands. :class:`MemoryScope` names both locations in one
place, so :class:`~zenagent.agent.memory_store.MemoryStore` takes a scope
instead of hard-coding the layout.

The kernel module stays stdlib-only and imports ``zenagent.project`` lazily so
nothing in ``agent/`` gains a new import edge.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

__all__ = ["MemoryScope"]

#: ``project`` is the git-shared library; ``profile`` is the person's own.
ScopeKind = Literal["project", "profile"]


@dataclass(frozen=True)
class MemoryScope:
    """Which library a store addresses, and where that library lives.

    ``root`` is ignored for ``profile`` (the location is machine-wide) and
    required for ``project``; leaving it out for ``project`` would silently
    point a store at a relative path, so the callers always pass it.
    """

    kind: ScopeKind = "project"
    root: Path | None = None

    def memory_dir(self) -> Path:
        """The library directory for this scope (never created here)."""
        if self.kind == "profile":
            from zenagent.project import zenagent_home

            return Path(zenagent_home()).expanduser() / "memory"
        if self.root is None:
            raise ValueError("a project memory scope needs a root")
        from zenagent.project import project_dotdir_name

        return Path(self.root).expanduser() / project_dotdir_name() / "memory"
