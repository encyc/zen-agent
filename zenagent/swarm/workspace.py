"""Workspace isolation (inherit / share / branch) and dirty-state guard for Coding Swarm."""

from __future__ import annotations

import asyncio
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from zenagent.subagent.worktree import (
    WorktreeError,
    WorktreeLease,
    create_isolated_worktree,
    git_repo_root,
)
from zenagent.swarm.types import WorkspaceMode

__all__ = [
    "DirtyWorkspaceError",
    "SwarmWorkspaceManager",
    "WorkspaceLeaseInfo",
]

_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9_-]+")
_VALID_MODES: frozenset[str] = frozenset({"inherit", "share", "branch"})


@dataclass(frozen=True)
class WorkspaceLeaseInfo:
    """Workspace binding owned by one swarm member."""

    mode: WorkspaceMode
    path: Path
    repo_root: Path | None = None
    base_sha: str = ""
    branch: str | None = None


class DirtyWorkspaceError(RuntimeError):
    """Raised when cleaning up an isolated worktree with uncommitted or unmerged changes."""

    def __init__(
        self,
        message: str,
        *,
        diff_stat: str = "",
        changed_files: list[str] | None = None,
        unmerged_commits: int = 0,
    ) -> None:
        super().__init__(message)
        self.diff_stat = diff_stat
        self.changed_files = list(changed_files or [])
        self.unmerged_commits = unmerged_commits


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


def _safe_segment(raw: str, *, fallback: str, max_len: int) -> str:
    cleaned = _SAFE_SEGMENT_RE.sub("-", raw.strip())[:max_len].strip("-")
    return cleaned or fallback


class SwarmWorkspaceManager:
    """Manages inherit, detached-worktree (share), and named-branch (branch) workspaces."""

    async def prepare(
        self,
        mode: WorkspaceMode,
        *,
        base_dir: Path,
        swarm_id: str,
        member_name: str,
        read_only: bool = False,
    ) -> WorkspaceLeaseInfo:
        """Prepare a workspace for a swarm member according to ``mode``."""
        if mode not in _VALID_MODES:
            raise ValueError(f"Unsupported workspace mode: {mode!r}")

        if read_only and mode != "inherit":
            raise ValueError(
                f"Workspace mode {mode!r} is not allowed in read-only (plan) mode; "
                "use 'inherit' instead."
            )

        if mode == "inherit":
            root = await git_repo_root(base_dir)
            return WorkspaceLeaseInfo(
                mode="inherit",
                path=base_dir.resolve(),
                repo_root=root,
                base_sha="",
                branch=None,
            )

        if mode == "share":
            lease: WorktreeLease = await create_isolated_worktree(
                base_dir, label=f"swarm-{member_name}"
            )
            return WorkspaceLeaseInfo(
                mode="share",
                path=lease.path,
                repo_root=lease.repo_root,
                base_sha=lease.base_sha,
                branch=lease.branch,
            )

        # mode == "branch"
        root = await git_repo_root(base_dir)
        if root is None:
            raise WorktreeError(
                f"not inside a Git repository: {base_dir}. "
                "Use workspace='inherit' instead."
            )

        short_id = _safe_segment(swarm_id[:8], fallback="swarm", max_len=8)
        safe_name = _safe_segment(member_name, fallback="member", max_len=24)
        branch = f"swarm/{short_id}/{safe_name}"

        parent = Path(
            tempfile.mkdtemp(prefix=f"zenagent-swarm-{safe_name}-{short_id}-")
        )
        wt_path = parent / "worktree"
        rc, _, err = await _run_git(
            root, "worktree", "add", "-b", branch, str(wt_path), "HEAD"
        )
        if rc != 0:
            shutil.rmtree(parent, ignore_errors=True)
            raise WorktreeError(f"git worktree add failed: {err.strip()}")

        _, head_out, _ = await _run_git(wt_path, "rev-parse", "HEAD")
        return WorkspaceLeaseInfo(
            mode="branch",
            path=wt_path.resolve(),
            repo_root=root,
            base_sha=head_out.strip(),
            branch=branch,
        )

    async def inspect_dirty(
        self, lease: WorkspaceLeaseInfo
    ) -> tuple[bool, str, list[str], int]:
        """Inspect a workspace for uncommitted changes or unmerged commits.

        Returns ``(is_dirty, diff_stat, changed_files, unmerged_commits)``.
        """
        if lease.mode == "inherit" or not lease.path.exists():
            return (False, "", [], 0)

        rc_st, status_out, status_err = await _run_git(
            lease.path, "-c", "core.quotepath=false", "status", "--porcelain"
        )
        if rc_st != 0:
            raise WorktreeError(
                f"git status failed in {lease.path}: "
                f"{status_err.strip() or f'exit {rc_st}'}"
            )
        status_lines = [line for line in status_out.splitlines() if line.strip()]

        changed: list[str] = []
        seen: set[str] = set()
        for line in status_lines:
            raw_path = line[3:].strip() if len(line) > 3 else ""
            if " -> " in raw_path:
                raw_path = raw_path.split(" -> ", 1)[1].strip()
            if raw_path and raw_path not in seen:
                seen.add(raw_path)
                changed.append(raw_path)

        unmerged_commits = 0
        if lease.base_sha:
            rc_cnt, cnt_out, cnt_err = await _run_git(
                lease.path, "rev-list", "--count", f"{lease.base_sha}..HEAD"
            )
            if rc_cnt != 0 or not cnt_out.strip().isdigit():
                raise WorktreeError(
                    f"git rev-list failed in {lease.path}: "
                    f"{cnt_err.strip() or f'exit {rc_cnt}'}"
                )
            unmerged_commits = int(cnt_out.strip())

        if unmerged_commits > 0 and lease.base_sha:
            _, names_out, _ = await _run_git(
                lease.path,
                "-c",
                "core.quotepath=false",
                "diff",
                "--name-only",
                f"{lease.base_sha}..HEAD",
            )
            for name in names_out.splitlines():
                cleaned = name.strip()
                if cleaned and cleaned not in seen:
                    seen.add(cleaned)
                    changed.append(cleaned)

        is_dirty = bool(status_lines) or unmerged_commits > 0
        diff_stat = ""
        if is_dirty:
            diff_ref = lease.base_sha or "HEAD"
            rc_diff, stat_out, _ = await _run_git(
                lease.path, "diff", "--stat", diff_ref
            )
            if rc_diff == 0 and stat_out.strip():
                diff_stat = stat_out.strip()
            elif status_lines:
                diff_stat = "\n".join(status_lines)

        return (is_dirty, diff_stat, changed, unmerged_commits)

    async def cleanup(
        self, lease: WorkspaceLeaseInfo, *, force: bool = False
    ) -> str:
        """Clean up a member's workspace, refusing dirty worktrees unless ``force=True``."""
        if lease.mode == "inherit":
            return "Inherited workspace kept."

        if not lease.path.exists():
            if lease.repo_root is not None and lease.repo_root.exists():
                await _run_git(lease.repo_root, "worktree", "prune")
            if lease.branch:
                return (
                    f"Worktree already removed: {lease.path} "
                    f"(branch '{lease.branch}' preserved)."
                )
            return f"Worktree already removed: {lease.path}."

        if not force:
            is_dirty, diff_stat, changed_files, unmerged_commits = (
                await self.inspect_dirty(lease)
            )
            if is_dirty:
                details: list[str] = []
                if changed_files:
                    details.append(f"{len(changed_files)} changed file(s)")
                if unmerged_commits:
                    details.append(f"{unmerged_commits} unmerged commit(s)")
                detail_str = f" ({', '.join(details)})" if details else ""
                msg = (
                    f"Refusing to remove dirty worktree {lease.path}{detail_str}. "
                    "Land/merge changes or pass force=True."
                )
                if diff_stat:
                    msg = f"{msg}\n{diff_stat}"
                raise DirtyWorkspaceError(
                    msg,
                    diff_stat=diff_stat,
                    changed_files=changed_files,
                    unmerged_commits=unmerged_commits,
                )

        if lease.repo_root is not None and lease.repo_root.exists():
            rc_rm, _, _ = await _run_git(
                lease.repo_root, "worktree", "remove", "--force", str(lease.path)
            )
            if rc_rm != 0:
                shutil.rmtree(lease.path, ignore_errors=True)
                await _run_git(lease.repo_root, "worktree", "prune")
        else:
            shutil.rmtree(lease.path, ignore_errors=True)

        parent = lease.path.parent
        if lease.path.name == "worktree" and parent.name.startswith("zenagent-"):
            shutil.rmtree(parent, ignore_errors=True)

        if lease.branch:
            return (
                f"Removed isolated worktree {lease.path} "
                f"(branch '{lease.branch}' preserved)."
            )
        return f"Removed isolated worktree {lease.path}."
