"""Unit and real-kernel tests for OS execution sandboxing."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from zenagent.tools.sandbox import (
    BubblewrapBackend,
    SandboxError,
    SandboxPolicy,
    SeatbeltBackend,
    default_policy,
    is_sandbox_denial,
    resolve_active_policy,
    resolve_sandbox_backend,
)

HAS_SEATBELT = sys.platform == "darwin" and SeatbeltBackend().is_available()


async def _run_wrapped(
    backend: SeatbeltBackend,
    policy: SandboxPolicy,
    command: str,
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> tuple[int, str]:
    executable, argv = backend.wrap("/bin/sh", ["-c", command], policy=policy)
    proc = await asyncio.create_subprocess_exec(
        executable,
        *argv,
        cwd=str(cwd),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await proc.communicate()
    assert proc.returncode is not None
    return proc.returncode, out.decode("utf-8", errors="replace")


# -- Unit tests (portable across all OSes) ------------------------------------


def test_resolve_active_policy_defaults_to_off(tmp_path, monkeypatch):
    monkeypatch.delenv("ZENAGENT_SANDBOX", raising=False)
    policy = resolve_active_policy(tmp_path)
    assert policy.mode == "off"
    assert policy.workspace == tmp_path.resolve()


def test_resolve_active_policy_rejects_unknown_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SANDBOX", "turbo-mode")
    with pytest.raises(SandboxError, match="unknown ZENAGENT_SANDBOX"):
        resolve_active_policy(tmp_path)


def test_resolve_active_policy_auto_degrades_when_no_backend(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SANDBOX", "auto")
    monkeypatch.setattr("zenagent.tools.sandbox.available_backend", lambda: None)
    policy = resolve_active_policy(tmp_path)
    assert policy.mode == "off"


def test_resolve_sandbox_backend_fails_closed_when_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr("zenagent.tools.sandbox.available_backend", lambda: None)
    policy = default_policy(tmp_path, mode="workspace-write")
    with pytest.raises(SandboxError, match="no OS sandbox backend"):
        resolve_sandbox_backend(policy)


def test_seatbelt_profile_orders_denies_after_allows_and_carves_out_skills(
    tmp_path, monkeypatch
):
    fake_home = tmp_path / "home"
    (fake_home / ".ssh").mkdir(parents=True)
    (fake_home / ".zenagent" / "skills").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(fake_home))

    # Even if workspace is set to HOME itself, protected credential paths must
    # remain denied because SBPL is last-match wins.
    policy = default_policy(fake_home, mode="workspace-write", allow_network=False)
    profile = SeatbeltBackend().build_profile(policy)

    allow_ws_idx = profile.index(f'(allow file-write* (subpath "{fake_home.resolve()}"))')
    deny_ssh_write_idx = profile.index(
        f'(deny file-write* (subpath "{(fake_home / ".ssh").resolve()}"))'
    )
    deny_ssh_read_idx = profile.index(
        f'(deny file-read-data (subpath "{(fake_home / ".ssh").resolve()}"))'
    )
    deny_zen_read_idx = profile.index(
        f'(deny file-read-data (subpath "{(fake_home / ".zenagent").resolve()}"))'
    )
    allow_skills_read_idx = profile.index(
        f'(allow file-read-data (subpath "{(fake_home / ".zenagent" / "skills").resolve()}"))'
    )

    assert allow_ws_idx < deny_ssh_write_idx < deny_ssh_read_idx
    assert deny_zen_read_idx < allow_skills_read_idx
    assert "(deny network-outbound (remote ip))" in profile


def test_bubblewrap_argv_binds_workspace_and_masks_existing_secrets(
    tmp_path, monkeypatch
):
    fake_home = tmp_path / "home"
    ssh_dir = fake_home / ".ssh"
    ssh_dir.mkdir(parents=True)
    netrc = fake_home / ".netrc"
    netrc.write_text("secret", encoding="utf-8")
    zen_skills = fake_home / ".zenagent" / "skills"
    zen_skills.mkdir(parents=True)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))

    policy = default_policy(workspace, mode="workspace-write", allow_network=False)
    backend = BubblewrapBackend(executable="/usr/bin/bwrap")
    exe, argv = backend.wrap("/bin/sh", ["-c", "echo hi"], policy=policy)

    assert exe == "/usr/bin/bwrap"
    assert "--ro-bind" in argv
    assert "--unshare-net" in argv
    assert str(workspace.resolve()) in argv
    assert "--tmpfs" in argv
    assert str(ssh_dir.resolve()) in argv
    assert str(netrc.resolve()) in argv
    assert str(zen_skills.resolve()) in argv
    assert argv[-4:] == ["--", "/bin/sh", "-c", "echo hi"]


def test_is_sandbox_denial_detects_os_errors():
    assert is_sandbox_denial(1, "touch: /x: Operation not permitted") is True
    assert is_sandbox_denial(1, "cat: /x: Permission denied") is True
    assert is_sandbox_denial(1, "Read-only file system") is True
    assert is_sandbox_denial(0, "Operation not permitted") is False
    assert is_sandbox_denial(1, "normal test assertion failed") is False


# -- Real kernel tests (macOS Seatbelt) ---------------------------------------


@pytest.mark.skipif(not HAS_SEATBELT, reason="macOS sandbox-exec unavailable")
async def test_seatbelt_allows_workspace_write_and_blocks_outside_write(tmp_path):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()

    policy = default_policy(workspace, mode="workspace-write")
    backend = SeatbeltBackend()

    rc_ok, out_ok = await _run_wrapped(
        backend, policy, f"touch '{workspace}/ok.txt'", cwd=workspace
    )
    assert rc_ok == 0, out_ok
    assert (workspace / "ok.txt").is_file()

    escape = outside / "escape.txt"
    rc_bad, out_bad = await _run_wrapped(
        backend, policy, f"touch '{escape}'", cwd=workspace
    )
    assert rc_bad != 0
    assert not escape.exists()
    assert is_sandbox_denial(rc_bad, out_bad)


@pytest.mark.skipif(not HAS_SEATBELT, reason="macOS sandbox-exec unavailable")
async def test_seatbelt_blocks_credential_reads_and_carves_out_zenagent_skills(
    tmp_path, monkeypatch
):
    fake_home = tmp_path / "home"
    ssh_dir = fake_home / ".ssh"
    ssh_dir.mkdir(parents=True)
    key_file = ssh_dir / "id_rsa"
    key_file.write_text("SENTINEL_SSH_PRIVATE_KEY", encoding="utf-8")

    zen_dir = fake_home / ".zenagent"
    skills_dir = zen_dir / "skills"
    skills_dir.mkdir(parents=True)
    settings_file = zen_dir / "settings.json"
    settings_file.write_text('{"api_keys":{"K":"SENTINEL_ZEN_KEY"}}', encoding="utf-8")
    skill_file = skills_dir / "demo.md"
    skill_file.write_text("# demo skill", encoding="utf-8")

    workspace = tmp_path / "ws"
    workspace.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))

    policy = default_policy(workspace, mode="workspace-write")
    backend = SeatbeltBackend()
    env = {**os.environ, "HOME": str(fake_home)}

    # Reading ~/.ssh/id_rsa must fail and never leak sentinel bytes.
    rc_ssh, out_ssh = await _run_wrapped(
        backend, policy, f"cat '{key_file}'", cwd=workspace, env=env
    )
    assert rc_ssh != 0
    assert "SENTINEL_SSH_PRIVATE_KEY" not in out_ssh

    # Reading ~/.zenagent/settings.json must fail and never leak sentinel bytes.
    rc_cfg, out_cfg = await _run_wrapped(
        backend, policy, f"cat '{settings_file}'", cwd=workspace, env=env
    )
    assert rc_cfg != 0
    assert "SENTINEL_ZEN_KEY" not in out_cfg

    # Reading authored ~/.zenagent/skills/demo.md succeeds, writing fails.
    rc_skill_r, out_skill_r = await _run_wrapped(
        backend, policy, f"cat '{skill_file}'", cwd=workspace, env=env
    )
    assert rc_skill_r == 0, out_skill_r
    assert "# demo skill" in out_skill_r

    rc_skill_w, _ = await _run_wrapped(
        backend, policy, f"echo hack >> '{skill_file}'", cwd=workspace, env=env
    )
    assert rc_skill_w != 0
    assert skill_file.read_text(encoding="utf-8") == "# demo skill"


@pytest.mark.skipif(not HAS_SEATBELT, reason="macOS sandbox-exec unavailable")
async def test_seatbelt_blocks_symlink_escape_and_readonly_workspace_write(tmp_path):
    workspace = tmp_path / "ws"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    target = outside / "target.txt"
    link = workspace / "link.txt"
    link.symlink_to(target)

    backend = SeatbeltBackend()
    ws_policy = default_policy(workspace, mode="workspace-write")
    rc_sym, _ = await _run_wrapped(
        backend, ws_policy, f"echo pwn > '{link}'", cwd=workspace
    )
    assert rc_sym != 0
    assert not target.exists()

    ro_policy = default_policy(workspace, mode="read-only")
    rc_ro, _ = await _run_wrapped(
        backend, ro_policy, f"touch '{workspace}/nope.txt'", cwd=workspace
    )
    assert rc_ro != 0
    assert not (workspace / "nope.txt").exists()


@pytest.mark.skipif(not HAS_SEATBELT, reason="macOS sandbox-exec unavailable")
async def test_seatbelt_allows_normal_python_and_linked_git_worktree_commit(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    def _git(*args: str, cwd: Path) -> None:
        subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            check=True,
            capture_output=True,
            env={
                **os.environ,
                "GIT_AUTHOR_NAME": "Test",
                "GIT_AUTHOR_EMAIL": "test@example.com",
                "GIT_COMMITTER_NAME": "Test",
                "GIT_COMMITTER_EMAIL": "test@example.com",
            },
        )

    _git("init", "-b", "main", cwd=repo)
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    _git("add", "README.md", cwd=repo)
    _git("commit", "-m", "init", cwd=repo)

    wt = tmp_path / "wt-feature"
    _git("worktree", "add", str(wt), "-b", "feature", cwd=repo)

    policy = default_policy(wt, mode="workspace-write")
    backend = SeatbeltBackend()
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }

    # Python and git add/commit inside linked worktree succeed.
    rc_py, out_py = await _run_wrapped(
        backend, policy, f"'{sys.executable}' -c 'print(42)'", cwd=wt, env=env
    )
    assert rc_py == 0, out_py
    assert "42" in out_py

    rc_git, out_git = await _run_wrapped(
        backend,
        policy,
        "echo change > note.txt && git add note.txt && git commit -m 'sandbox commit'",
        cwd=wt,
        env=env,
    )
    assert rc_git == 0, out_git

    # Writing outside the worktree is still blocked.
    escape = outside / "nope.txt"
    rc_esc, _ = await _run_wrapped(
        backend, policy, f"touch '{escape}'", cwd=wt, env=env
    )
    assert rc_esc != 0
    assert not escape.exists()


# -- End-to-end tool & verifier wiring tests ----------------------------------


@pytest.mark.skipif(not HAS_SEATBELT, reason="macOS sandbox-exec unavailable")
async def test_bash_tool_enforces_sandbox_and_blocks_cwd_widening(
    tmp_path, monkeypatch
):
    from zenagent.tools.bash import build_bash_tool

    workspace = tmp_path / "ws"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    monkeypatch.setenv("ZENAGENT_SANDBOX", "workspace-write")

    tool = build_bash_tool(cwd=workspace)

    ok_res = await tool.execute("c1", {"command": "touch ok.txt"}, None)
    assert not ok_res.is_error
    assert ok_res.details["exit_code"] == 0
    assert (workspace / "ok.txt").is_file()

    bad_file = outside / "escape.txt"
    bad_res = await tool.execute("c2", {"command": f"touch '{bad_file}'"}, None)
    assert bad_res.details["exit_code"] != 0
    assert bad_res.details.get("sandbox_denied") is True
    assert bad_res.details.get("sandbox_mode") == "workspace-write"
    assert "sandbox (workspace-write)" in bad_res.content[0].text
    assert not bad_file.exists()

    # Passing args["cwd"] = outside must NOT widen the sandbox workspace root.
    tricky = outside / "tricky.txt"
    wide_res = await tool.execute(
        "c3",
        {"command": f"touch '{tricky}'", "cwd": str(outside)},
        None,
    )
    assert wide_res.details["exit_code"] != 0
    assert wide_res.details.get("sandbox_denied") is True
    assert not tricky.exists()


async def test_bash_tool_fails_closed_when_sandbox_unavailable(tmp_path, monkeypatch):
    from zenagent.tools.bash import build_bash_tool

    workspace = tmp_path / "ws"
    workspace.mkdir()
    marker = workspace / "should-not-exist.txt"
    monkeypatch.setenv("ZENAGENT_SANDBOX", "workspace-write")
    monkeypatch.setattr("zenagent.tools.sandbox.available_backend", lambda: None)

    tool = build_bash_tool(cwd=workspace)
    res = await tool.execute("c1", {"command": f"touch '{marker}'"}, None)
    assert res.is_error is True
    assert "no OS sandbox backend" in res.content[0].text
    assert not marker.exists()


@pytest.mark.skipif(not HAS_SEATBELT, reason="macOS sandbox-exec unavailable")
async def test_job_manager_enforces_sandbox_for_background_jobs(tmp_path, monkeypatch):
    from zenagent.tools.jobs import JobManager

    workspace = tmp_path / "ws"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    monkeypatch.setenv("ZENAGENT_SANDBOX", "workspace-write")

    mgr = JobManager()
    try:
        escape = outside / "bg-escape.txt"
        job = await mgr.start(f"touch '{escape}'", cwd=workspace, timeout_s=10.0)
        done = await mgr.wait(job.id, timeout_s=10.0)
        assert done is not None
        assert done.exit_code != 0
        assert not escape.exists()
    finally:
        await mgr.close()


@pytest.mark.skipif(not HAS_SEATBELT, reason="macOS sandbox-exec unavailable")
async def test_check_verifier_enforces_sandbox_and_scrubs_env(tmp_path, monkeypatch):
    from zenagent.app.goal import GoalState, GoalTurnContext
    from zenagent.app.goal_verifier import CheckVerifier

    workspace = tmp_path / "ws"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    monkeypatch.setenv("ZENAGENT_SANDBOX", "workspace-write")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sentinel-check-key")

    escape = outside / "check-escape.txt"
    verifier = CheckVerifier(timeout_s=10.0, cwd=workspace)
    goal = GoalState(
        goal_id="g1",
        objective="verify sandbox",
        status="active",
        check=f"touch '{escape}'",
    )
    ctx = GoalTurnContext(
        messages=[],
        auto=True,
        tool_calls=0,
        termination=None,
        tokens_delta=0,
        subagent_tokens_delta=0,
        elapsed_s=0.1,
        user_queued=False,
    )
    verdict = await verifier.verify(goal, ctx)
    assert verdict.verdict == "not_met"
    assert not escape.exists()
