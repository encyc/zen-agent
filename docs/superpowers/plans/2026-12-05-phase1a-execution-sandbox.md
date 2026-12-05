# Phase 1A: OS Execution Sandbox Minimum Closed Loop Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement a zero-dependency, kernel-enforced OS execution sandbox (`SeatbeltBackend` on macOS, `BubblewrapBackend` on Linux) integrated cleanly at `zenagent.tools.shell.spawn_shell_process`, covering foreground `bash`, background `jobs`, and `CheckVerifier`, verified by real kernel escape tests.

**Architecture:** Add a pure-stdlib leaf module `zenagent/tools/sandbox.py` (no imports from `zenagent.app.*`) defining `SandboxPolicy`, `SandboxError`, `SeatbeltBackend`, `BubblewrapBackend`, `default_policy()`, `resolve_active_policy()`, `resolve_sandbox_backend()`, and `is_sandbox_denial()`. Wire it into `zenagent/tools/shell.py::spawn_shell_process()`, pin `workspace` to `base_cwd` in `bash.py` and `jobs.py` (so a model-supplied `cwd` argument cannot widen write roots), annotate sandbox denials in `bash.py`, and route `zenagent/app/goal_verifier.py::CheckVerifier` through `spawn_shell_process`.

**Tech Stack:** Python 3.11+ stdlib only, macOS `/usr/bin/sandbox-exec` (SBPL), Linux `bwrap` (bubblewrap), pytest / ruff / mypy.

**Spec:** `docs/superpowers/specs/2026-12-05-execution-sandbox-design.md`

## Global Constraints

- Zero new third-party dependencies.
- `zenagent/tools/sandbox.py` must never import `zenagent.app.*` or `zenagent.cli.*` (`tests/test_layering.py`).
- Default mode when `ZENAGENT_SANDBOX` is unset remains `"off"` (zero disruption to existing tests and workflows); `"auto"` enables `"workspace-write"` when a backend is available and degrades to `"off"` otherwise; explicit `"workspace-write"` or `"read-only"` fails closed with `SandboxError` when no backend is available.
- Model-supplied `args["cwd"]` must never widen `SandboxPolicy.workspace` when `base_cwd` is known.
- `scripts/check_shape.py`, `mypy zenagent`, `ruff check .`, `scripts/gen_rpc_ts.py --check`, and `pytest -q` must all pass.

## Review Focus

- macOS SBPL symlink resolution (`/tmp -> /private/tmp`, `/var -> /private/var`) and last-match-wins ordering when `workspace` is `$HOME` or a parent of protected paths.
- `~/.zenagent/{skills,commands,agents,themes}` readable but non-writable while `~/.zenagent/settings.json` is neither readable nor writable.
- Linked Git worktree (`.git` file pointing to `<main>/.git/worktrees/<name>`) allows `git add`/`git commit` inside `workspace-write` while blocking writes outside the worktree.
- Model passing `cwd="/tmp"` or `cwd="/outside"` to `bash` cannot widen the sandbox `workspace` beyond `base_cwd`.
- Explicit `ZENAGENT_SANDBOX=workspace-write` with no available backend fails closed with `SandboxError` rather than running unsandboxed.

---

### Task 1: Implement `zenagent/tools/sandbox.py` Core Policy & Platform Backends

**Files:**
- Create: `zenagent/tools/sandbox.py`
- Create: `tests/test_sandbox.py`

**Interfaces:**
- Produces: `SandboxMode`, `SandboxError`, `SandboxPolicy`, `SandboxBackend`, `SeatbeltBackend`, `BubblewrapBackend`, `default_policy`, `resolve_active_policy`, `resolve_sandbox_backend`, `is_sandbox_denial`.

- [ ] **Step 1: Write failing unit & real-kernel tests in `tests/test_sandbox.py`**
  - Unit tests: policy construction, SBPL rule ordering & escaping, `BubblewrapBackend` argv generation (mocked availability), `ZENAGENT_SANDBOX` parsing (`off`/`auto`/`workspace-write`/`read-only`/invalid), fail-closed `SandboxError`, `is_sandbox_denial`.
  - Real macOS `sandbox-exec` kernel tests: workspace write succeeds, outside write blocked, `~/.ssh/id_rsa` read blocked, `~/.zenagent/skills` readable but non-writable while `~/.zenagent/settings.json` unreadable, symlink escape blocked, `read-only` blocks workspace writes, `python3`/`git status` work, linked `git worktree` commit works while outside write stays blocked.
- [ ] **Step 2: Run `uv run pytest tests/test_sandbox.py -v` and confirm failure**
- [ ] **Step 3: Implement `zenagent/tools/sandbox.py`**
- [ ] **Step 4: Run `uv run pytest tests/test_sandbox.py -v`, `uv run mypy zenagent/tools/sandbox.py`, `uv run ruff check zenagent/tools/sandbox.py tests/test_sandbox.py`**
- [ ] **Step 5: Commit**

---

### Task 2: Wire Sandbox Seam into `shell.py`, `bash.py`, `jobs.py`, and `goal_verifier.py`

**Files:**
- Modify: `zenagent/tools/shell.py`
- Modify: `zenagent/tools/bash.py`
- Modify: `zenagent/tools/jobs.py`
- Modify: `zenagent/app/goal_verifier.py`
- Modify: `tests/test_sandbox.py`

**Interfaces:**
- Consumes: `zenagent.tools.sandbox` (`SandboxError`, `SandboxPolicy`, `resolve_active_policy`, `resolve_sandbox_backend`, `is_sandbox_denial`).
- Produces: `spawn_shell_process(..., sandbox: SandboxPolicy | None = None)` and `JobManager.start(..., sandbox: SandboxPolicy | None = None)`.

- [ ] **Step 1: Add failing end-to-end integration tests in `tests/test_sandbox.py`**
  - `build_bash_tool(cwd=workspace)` under `ZENAGENT_SANDBOX=workspace-write` blocks outside write, sets `details["sandbox_denied"] = True` and `details["sandbox_mode"] = "workspace-write"`, and prevents widening workspace via `args["cwd"] = str(outside)`.
  - Background `JobManager.start(..., cwd=workspace)` under `ZENAGENT_SANDBOX=workspace-write` enforces the same boundary.
  - `CheckVerifier.verify()` under `ZENAGENT_SANDBOX=workspace-write` enforces the same boundary and scrubs env.
- [ ] **Step 2: Run `uv run pytest tests/test_sandbox.py -k "bash_tool or job_manager or check_verifier" -v` and confirm failure**
- [ ] **Step 3: Wire `sandbox` policy into `spawn_shell_process`, `_bash` / `build_bash_tool`, `JobManager.start`, and unify `CheckVerifier` onto `spawn_shell_process` + `kill_process_group`**
- [ ] **Step 4: Run `uv run pytest tests/test_sandbox.py tests/test_tools_bash.py tests/test_jobs.py tests/test_goal.py tests/test_layering.py -v`, `mypy zenagent`, `ruff check .`, `scripts/check_shape.py`**
- [ ] **Step 5: Commit**
