# Five-Surface Parity Wave 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eliminate all 9 audited P0/P1/P2 bugs & contract regressions across RPC/GUI, CLI/TUI, REPL, Headless, and ACP, and align baseline `--sandbox`, `assume_yes`, and keyless startup wiring across all five surfaces.

**Architecture:** Seven independent, TDD-verified tasks targeting each root cause at the owning layer (`tools/sandbox.py`, `app/automation_run.py`, `app/permissions.py`, `app/runtime_assembly.py`, `cli/flags.py`, `cli/doctor.py`, `cli/main.py`, `cli/repl.py`, `cli/tui/screens/editors.py`, `cli/rpc/*`, `cli/acp/*`, and `desktop/src/*`). Every fix stays within the repository's acyclic layering and shape budget, and runs through `scripts/check.sh` and `scripts/check-desktop.sh`.

**Tech Stack:** Python 3.11+ (pytest, ruff, mypy, Textual, prompt_toolkit), TypeScript / React (Vitest, ESLint, Vite), `scripts/check_shape.py`, `scripts/gen_rpc_ts.py`.

**Spec:** `docs/superpowers/specs/2026-12-06-five-surface-parity-design.md` (§6 Wave 1)

## Global Constraints

- Zero import cycles (`python3 scripts/check_shape.py` must pass; `zenagent/tools` cannot import `zenagent/app` or `zenagent/cli`; `zenagent/app` cannot import `zenagent/cli`).
- `PROTOCOL_VERSION = 4` remains backward-compatible; every wire schema change updates `zenagent/cli/rpc/protocol/`, runs `uv run python scripts/gen_rpc_ts.py`, and keeps `tests/test_rpc_contract.py` green.
- `--allow-outside` passed to OS Sandbox must never bypass `_PROTECTED_HOME_DIRS` / `_PROTECTED_HOME_FILES` (`_is_forbidden_writable_root`).
- Every bug fix starts with a failing regression test hitting the real production path (no seam bypass).
- No new allowlist headroom in `scripts/check_shape.py`.

## Review Focus

1. `zen automations run` on a `read-only` task with missing API key: must fail cleanly (exit 1, no traceback) without leaving a zombie `status="running"` row, AND when a key is present, must refuse write/bash tools on the real `bootstrap.prepare` path.
2. `--allow-outside ~/.ssh` or `--allow-outside /` passed alongside `--sandbox workspace-write`: OS sandbox must silently refuse adding forbidden credential/root directories to `writable_roots`.
3. `zen -p --json` when pre-run setup fails (bad `config.toml` `ValueError`, missing key, missing `--image`, invalid `--cwd`): stdout must emit valid single-line 7-field JSON (`ok: false`) and exit 1.
4. ACP `session/load` followed immediately by `session/set_mode` or `session/set_config_option("mode", ...)`: load response includes `modes` and `configOptions`; either mode mutation emits both `current_mode_update` and `config_option_update`.
5. REPL startup without an API key, followed by `/model <tab>` completion and running `/desktop raw on` while busy: REPL starts keyless with banner, Tab completes `provider/model-id`, and `/desktop` defers cleanly without crashing.

---

### Task 1: Headless Automation Read-Only Security Fix & Clean Setup Failure (§6.1)

**Files:**
- Modify: `zenagent/app/automation_run.py`
- Modify: `zenagent/app/runtime_assembly.py`
- Modify: `zenagent/cli/automationscmd.py`
- Test: `tests/test_automation_headless.py`

**Interfaces:**
- Produces: `automation_run.run_headless` sets `mode="plan"` when `task.permission == "read-only"` and runs `_prepare_headless` before mutating `RunLog`/`TaskStore` (or marks row `"error"` if pre-submit fails); `automationscmd._run_now` catches `(RunSetupError, RuntimeError, KeyError, ValueError, LookupError)` and returns `1`.

- [ ] **Step 1: Write failing tests in `tests/test_automation_headless.py`**
  - `test_read_only_automation_headless_refuses_writes_through_real_prepare`: run `run_headless` on a `permission="read-only"` task through real `bootstrap.prepare` (fake stream attempting `write_file`), assert `runtime.gate.read_only is True`, `runtime.mode == "plan"`, and write tool is refused.
  - `test_automation_headless_setup_failure_leaves_no_running_row`: simulate missing key / `RunSetupError` during `_prepare_headless`; assert `RunLog.recent()` contains no `status="running"` row and `TaskStore.get()` did not increment `run_count`.
  - `test_automations_cli_run_catches_setup_error`: run `zenagent.cli.automationscmd.main(["run", task_id])` when `_prepare_headless` raises `RuntimeError`, assert return code `1` and clean stderr message (no unhandled exception).
- [ ] **Step 2: Run targeted pytest to confirm RED**
  - Run: `uv run pytest tests/test_automation_headless.py -q`
- [ ] **Step 3: Implement fixes**
  - In `zenagent/app/automation_run.py::run_headless`: compute `is_read_only = task.permission == "read-only"`, set `mode = "plan" if is_read_only else "auto"`; prepare session & runtime BEFORE appending `running` row and incrementing `run_count` (cleaning up empty session file on setup error).
  - In `zenagent/app/runtime_assembly.py::_resolve_model_and_gate`: if `options.read_only` and `gate` was passed externally, ensure `gate.read_only = True` is preserved after `set_mode` when `options.read_only` is True.
  - In `zenagent/cli/automationscmd.py::_run_now`: catch `(RunSetupError, RuntimeError, KeyError, ValueError, LookupError)` → print `f"zenagent: {exc}"` to stderr and return `1`.
- [ ] **Step 4: Run pytest to confirm GREEN & commit**
  - Run: `uv run pytest tests/test_automation_headless.py -q`

---

### Task 2: TUI `/settings` Memory Row Interactive Fix (§6.2)

**Files:**
- Modify: `zenagent/cli/tui/screens/editors.py`
- Test: `tests/test_tui_settings_panel.py`

**Interfaces:**
- Produces: `SettingsPanel._CHOICE_ROWS` includes `"memory"` and `SettingsPanel._current_value("memory")` returns `"on"` / `"off"` (matching `_options_for("memory")`).

- [ ] **Step 1: Write failing interactive test in `tests/test_tui_settings_panel.py`**
  - `test_memory_row_opens_dropdown_via_activate_and_toggles`: invoke `panel._activate("memory")` (not `_apply_choice`), verify `ChoiceDropdown` opens with current value matching `_current_value("memory")`, select toggle option, verify `runtime.memory_enabled` flips.
- [ ] **Step 2: Run pytest to confirm RED**
  - Run: `uv run pytest tests/test_tui_settings_panel.py -q`
- [ ] **Step 3: Add `"memory"` to `_CHOICE_ROWS` and `_current_value()` in `editors.py`**
- [ ] **Step 4: Run pytest to confirm GREEN**
  - Run: `uv run pytest tests/test_tui_settings_panel.py -q`

---

### Task 3: RPC / Desktop Bug Fixes, Contract Hardening & Registry Cleanup (§6.3)

**Files:**
- Modify: `zenagent/cli/rpc/ops_config.py`
- Modify: `zenagent/cli/rpc/ops_runs.py`
- Modify: `zenagent/cli/rpc/server.py`
- Modify: `zenagent/cli/rpc/codec.py`
- Modify: `zenagent/cli/rpc/protocol/_chat.py`
- Modify: `zenagent/cli/rpc/protocol/_host.py`
- Modify: `zenagent/cli/rpc/protocol/_views.py`
- Modify: `desktop/src/rpc/types.ts`
- Modify: `desktop/src/rpc/types-events.ts`
- Modify: `desktop/src/rpc/wire.gen.ts` (via `scripts/gen_rpc_ts.py`)
- Modify: `desktop/src/ui/automations/AutomationsPage.tsx`
- Modify: `desktop/src/ui/pages/SettingsPage.tsx`
- Test: `tests/test_rpc_contract.py`, `tests/test_rpc_prefs.py` (or existing RPC tests), `desktop/tests/*`

**Interfaces:**
- Produces: `_BOOL_PREFS = ("goal_pause_on_session_switch", "keep_awake")` with per-pref defaults (`keep_awake` defaults to `True`); `ops_runs._runs_root` uses `getattr(self, "active", None)`; `server.py` explicit dispatch for `prefs`/`set_pref` + AST/tuple-aware contract check; clean `protocol/_chat.py`, `_host.py`, `_views.py`; regenerated `wire.gen.ts`; fixed `bwrap` label and `keep_awake` rollback in Desktop.

- [ ] **Step 1: Write failing tests**
  - Python tests for: `prefs`/`set_pref` supporting `keep_awake` (default `True`, persists `False`), `ops_runs._runs_root` resolving `self.active`, RPC `/model` command clearing keyless `last_error`, `test_rpc_contract.py` detecting tuple `kind in (...)` matches.
  - Desktop test verifying `SettingsPage` recognizes `sandboxBackend === 'bwrap'` and `AutomationsPage` rolls back `keep_awake` on error frame.
- [ ] **Step 2: Run targeted tests to confirm RED**
- [ ] **Step 3: Implement RPC & Desktop fixes and run `uv run python scripts/gen_rpc_ts.py`**
- [ ] **Step 4: Run `uv run pytest tests/test_rpc_contract.py tests/test_rpc*.py -q` and `bash scripts/check-desktop.sh` to confirm GREEN**

---

### Task 4: REPL Bug Fixes & Keyless Startup (§6.4)

**Files:**
- Modify: `zenagent/cli/repl.py`
- Modify: `zenagent/cli/render.py`
- Modify: `zenagent/app/command_policy.py`
- Test: `tests/test_repl.py`

**Interfaces:**
- Produces: `repl()` passes `allow_missing_key=True` and `assume_yes=assume_yes` to `prepare()`, prints keyless guidance when `runtime.missing_api_key` is set; `/model` completion values are `f"{provider_id}/{candidate.id}"`; `"desktop"` in `DEFERRED_COMMANDS`; `dispatch_slash` catches command exceptions cleanly; `render_command_result` handles `secrets-manager` `target` and explicit branches for `usage-dashboard`, `mcp-add`, `search-settings`, `display-reset`.

- [ ] **Step 1: Write failing tests in `tests/test_repl.py`**
  - Keyless startup enters REPL instead of returning 1 and prints missing-key hint.
  - `/model` completion entries use `provider/model-id`.
  - `"desktop"` is in `DEFERRED_COMMANDS` and an exception raised inside a slash command is printed rather than crashing REPL.
  - `render_command_result` handles `display-reset` and `secrets-manager` target.
- [ ] **Step 2: Run pytest to confirm RED**
- [ ] **Step 3: Implement fixes in `repl.py`, `render.py`, `command_policy.py` (and remove unused dead closures `set_mode`, `refresh_mcp`, `reload_runtime`)**
- [ ] **Step 4: Run `uv run pytest tests/test_repl.py -q` to confirm GREEN**

---

### Task 5: ACP Protocol Wave 1 Fixes (§6.5)

**Files:**
- Modify: `zenagent/cli/acp/agent.py`
- Modify: `zenagent/cli/acp/session.py`
- Modify: `zenagent/cli/acp/mapper.py`
- Test: `tests/test_acp_agent.py`, `tests/test_acp_session.py`, `tests/test_acp_mapper.py` (inspect existing ACP test filenames first)

**Interfaces:**
- Produces: `_load_session` returns `{"modes": ..., "configOptions": ...}`; `set_mode` and `set_config_option("mode", ...)` both emit `current_mode_update` and `config_option_update`; `stop_reason("loop_detected") == "end_turn"` with `_flush_run_failure` emitting loop detail; `retry_attempt` emits a concise `agent_thought_chunk`.

- [ ] **Step 1: Write failing ACP tests**
  - `session/load` response carries `modes` and `configOptions`.
  - `session/set_mode` emits both `current_mode_update` and `config_option_update`; `session/set_config_option("mode", ...)` emits both too.
  - `loop_detected` returns `stopReason: "end_turn"` and emits `event.detail` text chunk.
  - `retry_attempt` emits an `agent_thought_chunk` notice.
- [ ] **Step 2: Run ACP tests to confirm RED**
- [ ] **Step 3: Implement fixes in `agent.py`, `session.py`, `mapper.py`**
- [ ] **Step 4: Run ACP tests to confirm GREEN**

---

### Task 6: Shared `--sandbox` Flag, `--allow-outside` Sandbox Propagation, `zen doctor` & `--yes` Symmetry (§6.6)

**Files:**
- Modify: `zenagent/tools/sandbox.py`
- Modify: `zenagent/tools/bash.py`
- Modify: `zenagent/tools/__init__.py`
- Modify: `zenagent/app/runtime_types.py`
- Modify: `zenagent/app/runtime_assembly.py`
- Modify: `zenagent/app/skills_recompose.py`
- Modify: `zenagent/app/goal_verifier.py`
- Modify: `zenagent/cli/flags.py`
- Modify: `zenagent/cli/main.py`
- Modify: `zenagent/cli/repl.py`
- Modify: `zenagent/cli/rpc/cli.py`
- Modify: `zenagent/cli/acp/main.py`
- Modify: `zenagent/cli/doctor.py`
- Test: `tests/test_sandbox.py`, `tests/test_cli_flags.py`, `tests/test_doctor.py`, `tests/test_cli.py`

**Interfaces:**
- Produces:
  - `zenagent/tools/sandbox.py::resolve_active_policy(workspace: Path, *, mode: SandboxMode | None = None, setting: SandboxSetting | None = None, allow_network: bool | None = None, extra_writable: Iterable[Path] = ()) -> SandboxPolicy`
  - `zenagent/tools/sandbox.py::default_policy` filters `extra_writable` via `_is_forbidden_writable_root` and ignores `extra_writable` when `mode == "read-only"`.
  - `zenagent/tools/sandbox.py::sandbox_status(*, override_setting: SandboxSetting | None = None) -> dict[str, str | None]`
  - `RuntimeOptions.sandbox_mode: SandboxSetting | None = None`
  - `SHARED_FLAGS` includes `"--sandbox"` (`choices=("auto", "workspace-write", "read-only", "off")`, `default=None`), threaded through Headless, TUI, REPL, RPC, ACP.
  - `zen doctor` reports sandbox status/backend.
  - `cli/main.py` TUI branch passes `assume_yes=assume_yes` to `prepare()`.

- [ ] **Step 1: Write failing tests**
  - `default_policy` includes safe `extra_writable` in `workspace-write`, drops `~/.ssh` and `/` via `_is_forbidden_writable_root`, and ignores `extra_writable` in `read-only`.
  - `resolve_active_policy` honors precedence `setting (--sandbox) > ZENAGENT_SANDBOX > prefs.sandbox_mode > auto`.
  - `--sandbox` is in `SHARED_FLAGS` and parsed by CLI, RPC, ACP parsers.
  - `zen doctor` report includes sandbox check entry.
- [ ] **Step 2: Run targeted tests to confirm RED**
- [ ] **Step 3: Implement sandbox plumbing across tools/app/cli/doctor and `--yes` symmetry**
- [ ] **Step 4: Run targeted tests to confirm GREEN**

---

### Task 7: Headless Contract Alignment (`--json` Pre-Run Errors, `ValueError`, Compaction Threshold, Broker Hints, `--lang`) (§6.7)

**Files:**
- Modify: `zenagent/cli/main.py`
- Modify: `zenagent/app/permissions.py`
- Test: `tests/test_cli.py`, `tests/test_permissions.py`

**Interfaces:**
- Produces: `run_headless` emits valid 7-field JSON on stdout for all pre-run failures when `json_output=True`, catches `ValueError`, applies `lang`, passes `threshold=runtime.limits.compact_threshold` to `maybe_auto_compact`; `PermissionBroker.before_tool_call` in non-interactive (`_confirm is None`) mode preserves `PermissionGate.check` CLI flag hints (`--yes`, `--allow-outside`, `--allow-destructive`, `--allow-protected`).

- [ ] **Step 1: Write failing tests in `tests/test_cli.py` and `tests/test_permissions.py`**
  - `zen -p "hi" --json` with missing API key, bad `config.toml` (`ValueError`), missing `--image`, invalid `--cwd` all emit valid 7-field JSON (`ok: false`, `termination: "error"`) and exit 1.
  - `maybe_auto_compact` receives `runtime.limits.compact_threshold`.
  - `PermissionBroker` with `_confirm=None` returns refusal hint mentioning `--yes` / `--allow-outside`.
- [ ] **Step 2: Run tests to confirm RED**
- [ ] **Step 3: Implement fixes in `cli/main.py` and `app/permissions.py`**
- [ ] **Step 4: Run full Wave 1 verification gate**
  - `bash scripts/check.sh`
  - `bash scripts/check-desktop.sh`
  - `uv run python scripts/check_i18n.py`
  - Refresh `docs/frontend-matrix.md` Wave 1 items & commit Wave 1.
