"""Tests for zenagent.subagent.worktree."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

from zenagent.subagent.worktree import (
    create_isolated_worktree,
    finalize_isolated_worktree,
    git_repo_root,
    reuse_isolated_worktree,
)


def _init_repo(repo: Path) -> None:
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


async def _git(cwd: Path, *args: str) -> None:
    proc = await asyncio.create_subprocess_exec(
        "git",
        *args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    await proc.communicate()


async def test_reuse_isolated_worktree_never_deletes_on_clean_resume(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    assert await git_repo_root(repo) == repo.resolve()

    lease = await create_isolated_worktree(repo, label="coder")
    (lease.path / "README.md").write_text("modified\n", encoding="utf-8")
    settled = await finalize_isolated_worktree(lease)
    assert settled.kept is True
    assert settled.branch is not None
    assert "README.md" in settled.changed_files

    # Commit the change so the worktree is clean on the resumed turn
    await _git(settled.path, "add", "README.md")
    await _git(settled.path, "commit", "-m", "work")

    reused = await reuse_isolated_worktree(
        settled.path,
        repo_root=repo,
        label="coder",
        branch=settled.branch,
        base_sha=settled.base_sha,
    )
    assert reused.reused is True
    # No new edits on the resumed turn; finalize must still keep dir & branch
    resumed_settled = await finalize_isolated_worktree(reused)
    assert resumed_settled.kept is True
    assert resumed_settled.path.is_dir()
    assert resumed_settled.branch == settled.branch
    assert "README.md" in resumed_settled.changed_files
    assert resumed_settled.diff_stat != ""

    # Cleanup
    await _git(repo, "worktree", "remove", "--force", str(settled.path))
