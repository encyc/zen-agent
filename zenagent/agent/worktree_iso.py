"""Isolated Git worktree lifecycle for write-enabled subagent tasks.

Gives a delegated coding child its own detached linked Git worktree so parallel
or experimental edits never collide with the parent working tree. When the child
finishes:

* clean worktree (no modified/untracked files) -> removed automatically;
* dirty worktree (edits made) -> promoted onto a named review branch
  ``zenagent/subagent/<label>-<id>`` and preserved with its diff stat so the
  parent agent or user can inspect and merge it.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "WorktreeError",
    "WorktreeLease",
    "create_isolated_worktree",
    "finalize_isolated_worktree",
    "git_repo_root",
]

_SAFE_LABEL = re.compile(r"[^A-Za-z0-9_-]+")


class WorktreeError(RuntimeError):
    """Could not create or inspect an isolated Git worktree."""


@dataclass
class WorktreeLease:
    """One temporary linked Git worktree owned by a subagent dispatch."""

    path: Path
    repo_root: Path
    label: str
    short_id: str
    branch: str | None = None
    kept: bool = False
    diff_stat: str = ""
    changed_files: list[str] = field(default_factory=list)


async def _run_git(cwd: Path, *args: str) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        "git",
        *args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate()
    assert proc.returncode is not None
    return (
        proc.returncode,
        out.decode("utf-8", errors="replace"),
        err.decode("utf-8", errors="replace"),
    )


async def git_repo_root(path: Path) -> Path | None:
    """Return the Git top-level directory containing ``path``, or None."""
    if not path.is_dir():
        return None
    rc, out, _ = await _run_git(path, "rev-parse", "--show-toplevel")
    if rc != 0 or not out.strip():
        return None
    return Path(out.strip()).resolve()


async def create_isolated_worktree(repo_root: Path, *, label: str) -> WorktreeLease:
    """Create a detached linked worktree at ``HEAD`` under a private temp dir."""
    root = await git_repo_root(repo_root)
    if root is None:
        raise WorktreeError(f"not inside a Git repository: {repo_root}")
    safe = _SAFE_LABEL.sub("-", label.strip() or "task").strip("-")[:24] or "task"
    short_id = uuid.uuid4().hex[:8]
    parent = Path(tempfile.mkdtemp(prefix=f"zenagent-wt-{safe}-{short_id}-"))
    wt_path = parent / "worktree"
    rc, _, err = await _run_git(
        root, "worktree", "add", "--detach", str(wt_path), "HEAD"
    )
    if rc != 0:
        shutil.rmtree(parent, ignore_errors=True)
        raise WorktreeError(f"git worktree add failed: {err.strip()}")
    return WorktreeLease(
        path=wt_path.resolve(),
        repo_root=root,
        label=safe,
        short_id=short_id,
    )


async def finalize_isolated_worktree(lease: WorktreeLease) -> WorktreeLease:
    """Drop clean worktrees automatically; branch and keep dirty ones for review."""
    if not lease.path.exists():
        lease.kept = False
        return lease
    rc, status_out, _ = await _run_git(lease.path, "status", "--porcelain")
    lines = [line for line in status_out.splitlines() if line.strip()]
    if rc == 0 and not lines:
        await _run_git(
            lease.repo_root, "worktree", "remove", "--force", str(lease.path)
        )
        shutil.rmtree(lease.path.parent, ignore_errors=True)
        lease.kept = False
        lease.changed_files = []
        lease.diff_stat = ""
        return lease

    # Changes exist: create a named branch so the work is easy to review/merge.
    branch = f"zenagent/subagent/{lease.label}-{lease.short_id}"
    rc_br, _, _ = await _run_git(lease.path, "checkout", "-b", branch)
    if rc_br == 0:
        lease.branch = branch
    lease.changed_files = [
        line[3:].strip() for line in lines if len(line) > 3 and line[3:].strip()
    ]
    _, stat_out, _ = await _run_git(lease.path, "diff", "--stat", "HEAD")
    lease.diff_stat = stat_out.strip()
    lease.kept = True
    return lease
