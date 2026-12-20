"""Tests for zenagent.swarm.workspace."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from zenagent.subagent.worktree import WorktreeError
from zenagent.swarm.workspace import (
    DirtyWorkspaceError,
    SwarmWorkspaceManager,
    WorkspaceLeaseInfo,
)


def _init_repo(repo: Path) -> str:
    """Create a real temporary Git repository with one initial commit and return HEAD sha."""
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    res = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


async def _git(cwd: Path, *args: str) -> tuple[int, str, str]:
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


async def test_inherit_mode_returns_base_dir_and_cleanup_keeps_files(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    marker = repo / "keep.txt"
    marker.write_text("important\n", encoding="utf-8")

    mgr = SwarmWorkspaceManager()
    lease = await mgr.prepare(
        "inherit",
        base_dir=repo,
        swarm_id="12345678-abcd",
        member_name="reader",
    )
    assert isinstance(lease, WorkspaceLeaseInfo)
    assert lease.mode == "inherit"
    assert lease.path == repo.resolve()
    assert lease.repo_root == repo.resolve()
    assert lease.branch is None

    is_dirty, diff_stat, changed, unmerged = await mgr.inspect_dirty(lease)
    assert is_dirty is False
    assert diff_stat == ""
    assert changed == []
    assert unmerged == 0

    summary = await mgr.cleanup(lease)
    assert "inherit" in summary.lower() or "kept" in summary.lower()
    assert repo.is_dir()
    assert marker.read_text(encoding="utf-8") == "important\n"


async def test_share_mode_creates_detached_worktree_and_clean_cleanup_removes_it(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    head_sha = _init_repo(repo)

    mgr = SwarmWorkspaceManager()
    lease = await mgr.prepare(
        "share",
        base_dir=repo,
        swarm_id="abcdef12-3456",
        member_name="backend",
    )
    assert lease.mode == "share"
    assert lease.path != repo.resolve()
    assert lease.path.is_dir()
    assert lease.repo_root == repo.resolve()
    assert lease.base_sha == head_sha
    assert lease.branch is None
    assert (lease.path / "README.md").read_text(encoding="utf-8") == "hello\n"

    # Detached HEAD check
    rc, _, _ = await _git(lease.path, "symbolic-ref", "--short", "HEAD")
    assert rc != 0  # detached HEAD has no symbolic ref

    is_dirty, diff_stat, changed, unmerged = await mgr.inspect_dirty(lease)
    assert is_dirty is False
    assert diff_stat == ""
    assert changed == []
    assert unmerged == 0

    summary = await mgr.cleanup(lease)
    assert summary != ""
    assert not lease.path.exists()
    assert not lease.path.parent.exists()


async def test_branch_mode_creates_named_branch_swarm_prefix(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    head_sha = _init_repo(repo)

    mgr = SwarmWorkspaceManager()
    swarm_id = "9f8e7d6c-1122-3344"
    lease = await mgr.prepare(
        "branch",
        base_dir=repo,
        swarm_id=swarm_id,
        member_name="api-worker",
    )
    assert lease.mode == "branch"
    assert lease.path != repo.resolve()
    assert lease.path.is_dir()
    assert lease.repo_root == repo.resolve()
    assert lease.base_sha == head_sha
    assert lease.branch == "swarm/9f8e7d6c/api-worker"

    rc, cur_branch, _ = await _git(lease.path, "symbolic-ref", "--short", "HEAD")
    assert rc == 0
    assert cur_branch.strip() == "swarm/9f8e7d6c/api-worker"

    summary = await mgr.cleanup(lease)
    assert "swarm/9f8e7d6c/api-worker" in summary
    assert not lease.path.exists()
    assert not lease.path.parent.exists()


async def test_remove_dirty_worktree_refused_without_force(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    mgr = SwarmWorkspaceManager()
    lease = await mgr.prepare(
        "share",
        base_dir=repo,
        swarm_id="dirty1234-5678",
        member_name="coder",
    )

    # 1) Uncommitted untracked file blocks cleanup without force
    (lease.path / "draft.py").write_text("print('wip')\n", encoding="utf-8")
    with pytest.raises(DirtyWorkspaceError) as exc_uncommitted:
        await mgr.cleanup(lease, force=False)
    err = exc_uncommitted.value
    assert "draft.py" in err.changed_files
    assert err.unmerged_commits == 0
    assert err.diff_stat != ""
    assert lease.path.is_dir()

    # 2) Committed (unmerged relative to base_sha) change also blocks cleanup without force
    rc, _, _ = await _git(lease.path, "add", "draft.py")
    assert rc == 0
    rc, _, _ = await _git(lease.path, "commit", "-m", "wip commit")
    assert rc == 0

    with pytest.raises(DirtyWorkspaceError) as exc_committed:
        await mgr.cleanup(lease, force=False)
    err2 = exc_committed.value
    assert err2.unmerged_commits == 1
    assert "draft.py" in err2.changed_files
    assert err2.diff_stat != ""
    assert lease.path.is_dir()

    # 3) force=True removes the dirty worktree cleanly
    summary = await mgr.cleanup(lease, force=True)
    assert summary != ""
    assert not lease.path.exists()
    assert not lease.path.parent.exists()


async def test_non_git_dir_rejects_share_and_branch(tmp_path: Path) -> None:
    plain_dir = tmp_path / "not_a_repo"
    plain_dir.mkdir()

    mgr = SwarmWorkspaceManager()
    with pytest.raises(WorktreeError):
        await mgr.prepare(
            "share",
            base_dir=plain_dir,
            swarm_id="11112222",
            member_name="writer",
        )
    with pytest.raises(WorktreeError):
        await mgr.prepare(
            "branch",
            base_dir=plain_dir,
            swarm_id="11112222",
            member_name="writer",
        )

    # inherit mode still works on non-Git dirs
    lease = await mgr.prepare(
        "inherit",
        base_dir=plain_dir,
        swarm_id="11112222",
        member_name="reader",
    )
    assert lease.mode == "inherit"
    assert lease.path == plain_dir.resolve()
    assert lease.repo_root is None


async def test_plan_mode_rejects_write_worktrees(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    mgr = SwarmWorkspaceManager()
    with pytest.raises(ValueError):
        await mgr.prepare(
            "share",
            base_dir=repo,
            swarm_id="plan1234",
            member_name="writer",
            read_only=True,
        )
    with pytest.raises(ValueError):
        await mgr.prepare(
            "branch",
            base_dir=repo,
            swarm_id="plan1234",
            member_name="writer",
            read_only=True,
        )

    lease = await mgr.prepare(
        "inherit",
        base_dir=repo,
        swarm_id="plan1234",
        member_name="reviewer",
        read_only=True,
    )
    assert lease.mode == "inherit"
    assert lease.path == repo.resolve()


async def test_inspect_dirty_and_cleanup_fail_closed_on_corrupted_worktree(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    mgr = SwarmWorkspaceManager()

    # 1) Invalid base_sha causes git rev-list failure -> fail-closed
    lease_bad_sha = await mgr.prepare(
        "share",
        base_dir=repo,
        swarm_id="badsha12",
        member_name="worker-a",
    )
    bogus_lease = WorkspaceLeaseInfo(
        mode=lease_bad_sha.mode,
        path=lease_bad_sha.path,
        repo_root=lease_bad_sha.repo_root,
        base_sha="0" * 40,
        branch=lease_bad_sha.branch,
    )
    with pytest.raises(WorktreeError):
        await mgr.inspect_dirty(bogus_lease)
    with pytest.raises(WorktreeError):
        await mgr.cleanup(bogus_lease, force=False)
    assert lease_bad_sha.path.is_dir()

    # force=True still removes it
    await mgr.cleanup(bogus_lease, force=True)
    assert not lease_bad_sha.path.exists()
    assert not lease_bad_sha.path.parent.exists()

    # 2) Corrupted .git pointer causes git status failure -> fail-closed
    lease_corrupt = await mgr.prepare(
        "share",
        base_dir=repo,
        swarm_id="corrupt1",
        member_name="worker-b",
    )
    (lease_corrupt.path / ".git").write_text("gitdir: /nonexistent/path\n", encoding="utf-8")
    with pytest.raises(WorktreeError):
        await mgr.inspect_dirty(lease_corrupt)
    with pytest.raises(WorktreeError):
        await mgr.cleanup(lease_corrupt, force=False)
    assert lease_corrupt.path.is_dir()

    # force=True still removes corrupted worktree cleanly
    await mgr.cleanup(lease_corrupt, force=True)
    assert not lease_corrupt.path.exists()
    assert not lease_corrupt.path.parent.exists()
