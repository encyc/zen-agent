"""git_review: file-level status, per-side numstat, untracked cap, diffs.

These tests drive real temporary repositories through the same shell-out
surface the RPC server uses (Task 3 wires `changes`/`diff` onto it).
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from zenagent.app import git_review
from zenagent.app.git_review import (
    changes,
    commit,
    diff,
    discard,
    log,
    show,
    stage,
    unstage,
)

GIT = shutil.which("git")

if GIT is None:
    pytest.skip("git binary not available", allow_module_level=True)


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> None:
    assert GIT is not None
    subprocess.run(
        [GIT, *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, **env} if env else None,
    )


def _commit(cwd: Path, message: str, when: int) -> None:
    """A commit with a fixed author/committer time: log order must not depend
    on how many commits happen to land in the same wall-clock second."""
    stamp = f"@{when} +0000"
    _git(
        cwd,
        "commit",
        "-m",
        message,
        env={"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp},
    )


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def make_repo(tmp_path: Path, *setup_cmds: tuple[str, ...]) -> Path:
    """An init'd repo with a test identity; each ``setup_cmds`` tuple runs
    as one git command (e.g. ``("commit", "-m", "x")``)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "t@t.local")
    _git(repo, "config", "user.name", "T")
    for args in setup_cmds:
        _git(repo, *args)
    return repo


def test_changes_groups_and_numstat(tmp_path):
    repo = make_repo(tmp_path)
    write(repo / "b.txt", "x\n")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-m", "base")
    # a.txt: staged as new (+2/-0 vs HEAD), then modified again in the worktree
    # (porcelain `AM`) — the staged/unstaged coexistence rule keeps it in the
    # staged group.
    write(repo / "a.txt", "1\n2\n")
    _git(repo, "add", "a.txt")
    write(repo / "a.txt", "1\n2\n3\n")
    # b.txt: plain unstaged edit — one line appended (+1/-0).
    write(repo / "b.txt", "x\ny\n")
    # c.txt: untracked.
    write(repo / "new.txt", "z\n")

    result = changes(repo)
    assert result["is_repo"] is True
    assert result["branch"] == "main"
    by_path = {entry["path"]: entry for entry in result["files"]}
    assert by_path["a.txt"] == {
        "path": "a.txt",
        "state": "staged",
        "plus": 2,
        "minus": 0,
    }
    assert by_path["b.txt"] == {
        "path": "b.txt",
        "state": "unstaged",
        "plus": 1,
        "minus": 0,
    }
    assert by_path["new.txt"] == {
        "path": "new.txt",
        "state": "untracked",
        "plus": None,
        "minus": None,
    }
    assert result["untracked_more"] == 0


def test_changes_untracked_cap(tmp_path):
    repo = make_repo(tmp_path)
    for index in range(205):
        (repo / f"u{index:03}.txt").write_text("x\n")

    result = changes(repo)
    untracked = [f for f in result["files"] if f["state"] == "untracked"]
    assert len(untracked) == git_review.UNTRACKED_LIMIT == 200
    assert result["untracked_more"] == 5


def test_changes_not_a_repo(tmp_path):
    result = changes(tmp_path)
    assert result == {
        "is_repo": False,
        "branch": "",
        "files": [],
        "untracked_more": 0,
    }


def _base_repo(tmp_path: Path) -> Path:
    """One committed b.txt ("x\n") as the diff fixture's HEAD."""
    repo = make_repo(tmp_path)
    write(repo / "b.txt", "x\n")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-m", "base")
    return repo


def _body_lines(text: str) -> list[str]:
    """Diff body lines: everything after the first hunk header, minus the
    +++/--- file headers (git's `diff --git`/`index` preamble is not body)."""
    body: list[str] = []
    in_hunk = False
    for line in text.splitlines():
        if line.startswith("@@"):
            in_hunk = True
            continue
        if not in_hunk or not line or line.startswith(("+++", "---")):
            continue
        body.append(line)
    return body


def test_diff_staged_and_unstaged(tmp_path):
    repo = _base_repo(tmp_path)
    # b.txt: staged to v2 ("x\ny\n"), then edited again to v3 in the worktree.
    write(repo / "b.txt", "x\ny\n")
    _git(repo, "add", "b.txt")
    write(repo / "b.txt", "x\ny\nz\n")

    staged = diff(repo, "b.txt", staged=True)
    assert "@@" in staged["text"]
    assert staged["binary"] is False and staged["truncated"] is False and staged["missing"] is False
    assert "+y" in staged["text"] and "+z" not in staged["text"]

    unstaged = diff(repo, "b.txt")
    assert "+y" in unstaged["text"] and "+z" in unstaged["text"]


def test_diff_untracked_all_additions(tmp_path):
    repo = _base_repo(tmp_path)
    write(repo / "new.txt", "a\nb\n")
    result = diff(repo, "new.txt")
    assert result["missing"] is False
    assert "@@ -0,0 +1,2 @@" in result["text"]
    assert _body_lines(result["text"]) == ["+a", "+b"]


def test_diff_binary(tmp_path):
    repo = _base_repo(tmp_path)
    (repo / "blob.bin").write_bytes(b"\x00\x01\x02icon")
    assert diff(repo, "blob.bin")["binary"] is True


def test_diff_truncated(tmp_path):
    repo = _base_repo(tmp_path)
    write(repo / "big.txt", "".join(f"l{i}\n" for i in range(3000)))
    result = diff(repo, "big.txt")
    assert result["truncated"] is True
    assert len(result["text"].splitlines()) <= 2000


def test_diff_deleted_file(tmp_path):
    repo = _base_repo(tmp_path)
    (repo / "b.txt").unlink()
    result = diff(repo, "b.txt")
    assert result["missing"] is False
    body = _body_lines(result["text"])
    assert body and all(line.startswith("-") for line in body)


def test_diff_clean_file_is_missing(tmp_path):
    repo = _base_repo(tmp_path)
    result = diff(repo, "b.txt")
    assert result["missing"] is True
    assert result["text"] == ""


def _history_repo(tmp_path: Path) -> Path:
    """main: c1 → c2 → merge of side (c1 → s1); refs on main.

    Commit times are pinned and increasing, so `git log --branches` has one
    deterministic date order regardless of how fast the fixture runs.
    """
    repo = make_repo(tmp_path)
    write(repo / "a.txt", "1\n")
    _git(repo, "add", "a.txt")
    _commit(repo, "c1", 1_763_000_000)
    _git(repo, "checkout", "-b", "side")
    write(repo / "b.txt", "side\n")
    _git(repo, "add", "b.txt")
    _commit(repo, "s1", 1_763_000_060)
    _git(repo, "checkout", "main")
    write(repo / "a.txt", "1\n2\n")
    _git(repo, "add", "a.txt")
    _commit(repo, "c2", 1_763_000_120)
    merge_stamp = "1763000180 +0000"
    _git(
        repo,
        "merge",
        "--no-ff",
        "side",
        "-m",
        "merge side",
        env={"GIT_AUTHOR_DATE": merge_stamp, "GIT_COMMITTER_DATE": merge_stamp},
    )
    return repo


def test_log_parents_and_refs(tmp_path):
    result = log(_history_repo(tmp_path))
    commits = result["commits"]
    assert len(commits) == 4
    merge = commits[0]
    assert merge["subject"] == "merge side"
    assert len(merge["parents"]) == 2
    assert all(len(parent) == 40 for parent in merge["parents"])
    assert merge["short"] == merge["hash"][:7]
    # Author comes from the environment (GIT_AUTHOR_NAME may override the
    # local config); pin non-emptiness, not the name.
    assert merge["author"] != ""
    assert merge["timestamp"] > 0
    # HEAD decorates as `HEAD -> main`; the arrow prefix is stripped.
    assert merge["refs"] == ["main"]
    # Pinned commit times make the date order deterministic: merge, c2, s1, c1.
    assert [c["subject"] for c in commits] == ["merge side", "c2", "s1", "c1"]
    assert commits[1]["parents"] == [commits[3]["hash"]]



def test_log_walks_unmerged_local_branches(tmp_path):
    repo = _history_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "unmerged")
    write(repo / "feature.txt", "feature\n")
    _git(repo, "add", "feature.txt")
    _commit(repo, "unmerged work", 1_763_000_240)
    _git(repo, "checkout", "-q", "main")

    result = log(repo)
    subjects = [commit["subject"] for commit in result["commits"]]
    # `git log HEAD` alone would hide this tip; the graph walks all local refs.
    assert "unmerged work" in subjects
    assert "unmerged" in result["commits"][subjects.index("unmerged work")]["refs"]
    # The merged history is still there.
    assert "merge side" in subjects


def test_log_pagination(tmp_path):
    repo = _history_repo(tmp_path)
    page1 = log(repo, limit=2, skip=0)["commits"]
    page2 = log(repo, limit=2, skip=2)["commits"]
    assert [c["subject"] for c in page1] == ["merge side", "c2"]
    assert [c["subject"] for c in page2] == ["s1", "c1"]


def test_show_files_and_counts(tmp_path):
    repo = _history_repo(tmp_path)
    merge = log(repo)["commits"][0]
    result = show(repo, merge["short"])
    assert result["found"] is True
    assert result["short"] == merge["short"]
    assert result["subject"] == "merge side"
    paths = {entry["path"] for entry in result["files"]}
    assert paths == {"b.txt"}
    entry = result["files"][0]
    assert entry["additions"] == 1
    assert entry["removals"] == 0
    assert "@@ " in entry["diff"] and "+side" in entry["diff"]


def test_show_merge_empty(tmp_path):
    # A genuinely empty merge: side carries its own commit and `-s ours`
    # records the merge while taking none of it. (--no-ff of a branch with
    # nothing new is a no-op in git and creates no merge commit at all.)
    repo = make_repo(tmp_path)
    write(repo / "a.txt", "1\n")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-m", "c1")
    _git(repo, "checkout", "-b", "side")
    write(repo / "b.txt", "side\n")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-m", "s1")
    _git(repo, "checkout", "main")
    _git(repo, "merge", "-s", "ours", "side", "-m", "empty merge")
    result = show(repo, "HEAD")
    assert result["found"] is True
    assert result["subject"] == "empty merge"
    assert result["files"] == []


def test_show_bad_commit(tmp_path):
    repo = _history_repo(tmp_path)
    result = show(repo, "deadbeef")
    assert result["found"] is False
    assert result["files"] == []


def test_show_root_commit_has_files(tmp_path):
    """A root commit has no %P; the empty trailing field must read as "no
    parents", not "not found" (found while wiring the graph)."""
    repo = make_repo(tmp_path)
    write(repo / "first.txt", "hello\n")
    _git(repo, "add", "first.txt")
    _git(repo, "commit", "-m", "root")
    result = show(repo, "HEAD")
    assert result["found"] is True
    assert result["subject"] == "root"
    assert [f["path"] for f in result["files"]] == ["first.txt"]
    assert result["files"][0]["additions"] == 1


def test_stage_unstage_and_commit(tmp_path):
    repo = _base_repo(tmp_path)
    write(repo / "b.txt", "x\ny\n")

    stage(repo, "b.txt")
    files = {f["path"]: f["state"] for f in changes(repo)["files"]}
    assert files == {"b.txt": "staged"}

    unstage(repo, "b.txt")
    files = {f["path"]: f["state"] for f in changes(repo)["files"]}
    assert files == {"b.txt": "unstaged"}

    stage(repo, "b.txt")
    res = commit(repo, "feat: add y\n\ndetails")
    assert res["hash"] != ""
    assert res["subject"] == "feat: add y"
    assert changes(repo)["files"] == []


def test_unstage_on_unborn_head(tmp_path):
    repo = make_repo(tmp_path)
    write(repo / "init.txt", "hello\n")
    stage(repo, "init.txt")
    assert {f["path"]: f["state"] for f in changes(repo)["files"]} == {
        "init.txt": "staged"
    }

    unstage(repo, "init.txt")
    assert {f["path"]: f["state"] for f in changes(repo)["files"]} == {
        "init.txt": "untracked"
    }


def test_discard_tracked_and_untracked(tmp_path):
    repo = _base_repo(tmp_path)
    write(repo / "b.txt", "changed\n")
    discard(repo, "b.txt", untracked=False)
    assert (repo / "b.txt").read_text() == "x\n"

    # Refuses to delete a tracked file when caller marks it untracked.
    with pytest.raises(ValueError, match="not an untracked file"):
        discard(repo, "b.txt", untracked=True)
    assert (repo / "b.txt").exists()

    # Removes a genuine untracked file.
    write(repo / "scratch.txt", "tmp\n")
    discard(repo, "scratch.txt", untracked=True)
    assert not (repo / "scratch.txt").exists()

    # Refuses to remove a directory even if it contains untracked files.
    write(repo / "dir" / "tracked.txt", "keep\n")
    _git(repo, "add", "dir/tracked.txt")
    _git(repo, "commit", "-m", "add dir")
    write(repo / "dir" / "extra.txt", "untracked\n")
    with pytest.raises(ValueError, match="not an untracked file"):
        discard(repo, "dir", untracked=True)
    assert (repo / "dir" / "tracked.txt").exists()


def test_commit_rejects_empty_message(tmp_path):
    repo = _base_repo(tmp_path)
    write(repo / "b.txt", "x\ny\n")
    stage(repo, "b.txt")
    with pytest.raises(ValueError, match="empty"):
        commit(repo, "   \n  ")


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "   ",
        "/etc/passwd",
        "../outside.txt",
        "a/../../outside.txt",
        ".git/config",
        ".GIT/config",
        "sub/.git/hooks/pre-commit",
        "a\\b.txt",
        "a\x00b.txt",
    ],
)
def test_write_ops_reject_escaping_paths(tmp_path, bad_path):
    repo = _base_repo(tmp_path)
    with pytest.raises(ValueError):
        stage(repo, bad_path)
    with pytest.raises(ValueError):
        unstage(repo, bad_path)
    with pytest.raises(ValueError):
        discard(repo, bad_path, untracked=True)


def test_write_ops_reject_symlink_escape(tmp_path):
    repo = _base_repo(tmp_path)
    outside = tmp_path / "secret.txt"
    outside.write_text("secret\n")
    link = repo / "escape.txt"
    link.symlink_to(outside)

    with pytest.raises(ValueError, match="escapes"):
        stage(repo, "escape.txt")
    with pytest.raises(ValueError, match="escapes"):
        discard(repo, "escape.txt", untracked=True)
    assert outside.exists()

    # In-repo symlink targeting .git/config must also be rejected.
    git_link = repo / "git_cfg_link"
    git_link.symlink_to(repo / ".git" / "config")
    with pytest.raises(ValueError, match="escapes"):
        stage(repo, "git_cfg_link")


def test_write_ops_disable_pathspec_wildcards_and_handle_unicode(tmp_path):
    repo = _base_repo(tmp_path)
    write(repo / "b.txt", "dirty\n")

    # Wildcard "*" must NOT checkout every modified tracked file.
    with pytest.raises(RuntimeError):
        discard(repo, "*", untracked=False)
    assert (repo / "b.txt").read_text() == "dirty\n"

    # Literal bracket filename (e.g. Next.js route) & Chinese filename both work.
    write(repo / "pages" / "[id].tsx", "export default 1\n")
    write(repo / "说明.md", "你好\n")
    listed = {f["path"]: f["state"] for f in changes(repo)["files"]}
    assert listed["pages/[id].tsx"] == "untracked"
    assert listed["说明.md"] == "untracked"

    stage(repo, "pages/[id].tsx")
    stage(repo, "说明.md")
    listed_after = {f["path"]: f["state"] for f in changes(repo)["files"]}
    assert listed_after["pages/[id].tsx"] == "staged"
    assert listed_after["说明.md"] == "staged"

    unstage(repo, "说明.md")
    discard(repo, "说明.md", untracked=True)
    assert not (repo / "说明.md").exists()
