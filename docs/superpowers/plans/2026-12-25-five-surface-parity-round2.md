# Five-Surface Parity Round 2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Align ZenAgent's five surfaces (RPC/GUI, CLI/TUI, REPL, Headless, ACP) on v0.22.5 capabilities across 3 independently verifiable waves, and bring `docs/frontend-matrix.md` back to a 100% accurate source of truth.

**Architecture:** Wave 1 refreshes `docs/frontend-matrix.md` and locks the ACP `/swarm` filter plus Headless/ACP non-wakeup boundaries (`background_wakeup=False`). Wave 2 lifts MCP project-scope controls, `JsonlUsageLedger` windowed usage summaries, in-session `/ssh`, and TUI `/settings` Provider Router controls into shared `zenagent/app/commands/` and `zenagent/cli/` entry points. Wave 3 introduces a single UI-agnostic slash resolution entry point (`zenagent/app/commands/dispatch.py`) unifying `/skill:<name>` (including mid-sentence), `CommandRegistry`, `templates`, and `extension_commands` across TUI, REPL, RPC, and ACP.

**Tech Stack:** Python 3.11+ (`httpx`-only kernel, `textual` for TUI, `pytest` offline tests, `ruff`, `mypy`), TypeScript (`desktop/src/rpc/wire.gen.ts` via `scripts/gen_rpc_ts.py`), Markdown (`docs/frontend-matrix.md`).

**Spec:** [docs/superpowers/specs/2026-12-25-five-surface-parity-round2-design.md](../specs/2026-12-25-five-surface-parity-round2-design.md)

## Global Constraints

- **Python compatibility & zero kernel dependency leaks:** Code must support Python 3.11+; `textual`/`rich`/`prompt_toolkit` stay inside `[cli]`, `pyyaml`/`pydantic`/`lark-oapi`/`dingtalk-stream`/`aiohttp` stay inside `[bot]`.
- **Layering iron law (`tests/test_layering.py`):** `cli/ -> bot/ -> app/ -> tools/ -> agent/ -> providers/ -> types.py / events.py`; `app/` must not import `cli/`, `textual`, `rich`, or `prompt_toolkit`; `mcp/` depends only on `agent.protocol`; `python3 scripts/import_graph.py --runtime` stays at 0 cycles.
- **Mypy ratchet & shape gate:** Never add entries to `pyproject.toml` `[tool.mypy.overrides]` `ignore_errors`. New command modules (`app/commands/mcp.py`, `ssh.py`, `dispatch.py`) must pass `uv run mypy zenagent` and `python3 scripts/check_shape.py` without bloating existing oversized files.
- **Wire & CLI backward compatibility:** `zen usage --json` preserves existing `sessions`, `total_cost`, `total_tokens`, and `models` keys (`tests/test_usage.py` green); RPC `PROTOCOL_VERSION = 5` changes are strictly additive/optional, regenerated via `uv run python scripts/gen_rpc_ts.py` (never hand-edit `wire.gen.ts`), and pass `tests/test_rpc_contract.py`.
- **i18n symmetry:** Every new message key in `zenagent/i18n/en.py` has a matching key in `zenagent/i18n/zh.py` (`tests/test_i18n.py` green).
- **Security boundaries:** `/ssh` never prints private keys or secrets; `/mcp enable|disable|scope` never bypasses `untrusted_project_servers` trust checks.
- **Offline tests & per-wave gate:** No real network or SSH calls in tests. Each wave finishes green on `bash scripts/check.sh` (plus `bash scripts/check-desktop.sh` when RPC protocol or `desktop/` changes).

## Review Focus

1. **Mid-sentence `/skill:<name>` collides with leading `/` check:** Input like `"please /skill:review this diff"` must still expand via `build_skill_submission` before any leading-`/` check, while `"please /help"` must not trigger commands (pinned in Task 9 & Task 10).
2. **Untrusted project MCP server enabled via `/mcp enable` or `zen mcp enable`:** Enabling a project-layer server that is not yet in the trust list must not bypass `untrusted_project_servers` gating, and unknown server names must return a clear error/exit code 2 without mutating files (pinned in Task 4 & Task 5).
3. **`JsonlUsageLedger` window filtering vs Desktop `usage_stats` contract:** `summarize_window(days=N)` must exclude records older than N days and include `cost`, while existing `summarize(days=N)` behavior for Desktop `usage_stats` remains unchanged (pinned in Task 6).
4. **ACP active-turn background job completion vs idle wakeup:** With `background_wakeup=False`, an idle `AcpSession` must never start an unsolicited LLM turn when a background job finishes, whereas a job completing during an active `session/prompt` still drains cleanly within that turn (pinned in Task 3).
5. **RPC `command` op hitting a template while a turn is busy / hitting an unknown slash:** Hitting a template while busy must follow existing `chat.submit` busy/queue semantics without dropping input; unknown commands must return a structured `failure_frame` with a stable `code` rather than a bare error or crash (pinned in Task 10).

---

## File Structure

- **Wave 1 (Baseline & Boundaries)**
  - Modify: `docs/frontend-matrix.md` — refresh matrix to v0.22.5 (2026-12-25) with all new capabilities, RPC ops (`ssh`, `providers.router_*`), and explicit design boundaries.
  - Modify: `zenagent/cli/acp/commands.py` — add `UNSUPPORTED_ACP_COMMANDS = frozenset({"swarm"})` to `_FILTERED_COMMANDS` and return friendly text when manually invoked.
  - Modify: `zenagent/app/chat.py`, `zenagent/app/runtime/bootstrap.py`, `zenagent/cli/acp/main.py` — thread `background_wakeup: bool = True` through `prepare()` → `adopt_frontend_stack()` → `ChatController.__init__()`, passing `False` for ACP.
  - Create: `tests/test_parity_round2_wave1.py` — locks ACP `/swarm` filtering and Headless + ACP non-idle-wakeup boundaries.
- **Wave 2 (Shared App / CLI Control Plane)**
  - Create: `zenagent/app/commands/mcp.py` — shared `/mcp [enable|disable|scope|trust|retry|add]` implementation using `zenagent/mcp/config.py` and `zenagent/mcp/builtin.py`.
  - Modify: `zenagent/app/commands/registry.py`, `zenagent/app/commands/slash_args.py` — delegate `/mcp` to `app/commands/mcp.py`, register `/ssh`, update `/usage`, update `ARG_VALUES`.
  - Modify: `zenagent/cli/mcpcmd.py`, `zenagent/cli/main.py` — extend `zen mcp` with `list`, project-level `enable`/`disable`, and `scope <name> global|project`.
  - Modify: `zenagent/usage_ledger.py`, `zenagent/usage.py`, `zenagent/cli/usagecmd.py`, `zenagent/cli/render.py`, `zenagent/cli/tui/app.py` — add `JsonlUsageLedger.summarize_window()`, shared `render_ledger_summary()`, `--days` CLI flag, and ledger summary in `/usage`.
  - Create: `zenagent/app/commands/ssh.py` — shared `/ssh [list|show <alias>|test <alias>]` command.
  - Modify: `zenagent/cli/tui/screens/editors.py`, `zenagent/i18n/en.py`, `zenagent/i18n/zh.py` — add `"router"` toggle row to `SettingsPanel`.
  - Create: `tests/test_parity_round2_wave2.py` — tests MCP `/mcp` & `zen mcp`, `summarize_window` & `zen usage --days`, `/ssh`, and TUI `/settings` router row.
- **Wave 3 (Unified Slash Dispatch & Final Audit)**
  - Create: `zenagent/app/commands/dispatch.py` — `SlashResolution`, `resolve_slash_input()`, `execute_extension_command()`.
  - Modify: `zenagent/cli/tui/app_parts/drafts.py`, `zenagent/cli/tui/app_parts/commands.py`, `zenagent/cli/repl.py` — delegate slash/skill/template/extension resolution to `dispatch.py`.
  - Modify: `zenagent/cli/rpc/ops_config.py`, `zenagent/cli/rpc/server.py`, `zenagent/cli/rpc/protocol/_chat.py`, `desktop/src/rpc/wire.gen.ts` — wire `prompt` (skill+template expansion), `command` (builtin+extension+template + structured `failure_frame`), and `commands` (optional `source` field).
  - Modify: `zenagent/cli/acp/commands.py` — delegate `handle_slash_prompt` and `available_commands` to `dispatch.py`.
  - Modify: `docs/frontend-matrix.md` — final Wave 2/3 status upgrade.
  - Create: `tests/test_parity_round2_wave3.py` — cross-surface parity tests for `dispatch.py`, TUI, REPL, RPC, and ACP.

---

## Wave 1: Baseline Refresh & Boundary Locks

### Task 1: Refresh `docs/frontend-matrix.md` to v0.22.5 Baseline

**Files:**
- Modify: `docs/frontend-matrix.md`

**Interfaces:**
- Produces: Accurate 2026-12-25 five-surface baseline table, complete RPC v5 op inventory (`66` `REQUEST_KINDS`), and documented design boundaries for Round 2.

- [ ] **Step 1: Verify current RPC kinds & shared command count**

Run: `uv run python -c "import re; from pathlib import Path; ts = Path('desktop/src/rpc/types.ts').read_text(); m = re.search(r'REQUEST_KINDS\s*=\s*\[(.*?)\]', ts, re.S); print(len(re.findall(r'[\'\"]([^\'\"]+)[\'\"]', m.group(1))))"`
Expected: `66`

- [ ] **Step 2: Update `docs/frontend-matrix.md`**

Update header date to `2026-12-25` (`v0.22.5`, protocol `v5`, `62` shared commands, `66` RPC `REQUEST_KINDS`). Add honest baseline rows for:
- MCP 项目级作用域与开关 (`● | ◐ | ◐ | ◐ | ◐`)
- SSH 专用工具与主机管理 (`● | ◐ | ◐ | ◐ | ◐`)
- Model Provider 自定义与热重载 (`● | ◐ | ◐ | — | —`)
- Provider Router (`● | ◐ | ● | ● | ●`)
- Core Usage Ledger (`● | ◐ | ◐ | — | —`)
- Background Job Wakeup (`● | ● | ● | — | —`)
- Built-in Browser（MCP 工具 vs 桌面接管）(`● | ◐ | ◐ | ◐ | ◐`)
- Desktop Chart Tool (`render_chart`) (`● | — | — | — | —`)
- Subagent v2 与 Profile (`● | ● | ● | ◐ | ●`)

Update the RPC Op list to include `ssh` and note `providers` sub-ops (`router_get`, `router_save`). Add the 4 confirmed non-goal boundaries under「刻意保留的设计边界」.

- [ ] **Step 3: Commit**

```bash
git add docs/frontend-matrix.md
git commit -m "docs: refresh frontend-matrix to v0.22.5 baseline"
```

---

### Task 2: Explicitly Filter `/swarm` in ACP

**Files:**
- Modify: `zenagent/cli/acp/commands.py`
- Test: `tests/test_parity_round2_wave1.py`

**Interfaces:**
- Produces: `UNSUPPORTED_ACP_COMMANDS = frozenset({"swarm"})` merged into `_FILTERED_COMMANDS` in `zenagent/cli/acp/commands.py`; `handle_slash_prompt()` intercepts `/swarm` with a readable `agent_message_chunk` and `stopReason: "end_turn"`.

- [ ] **Step 1: Write the failing tests in `tests/test_parity_round2_wave1.py`**

```python
async def test_acp_filters_swarm_from_available_commands_and_intercepts_manual_input(tmp_path):
    # Prepare AcpSession with mocked connection & commands registry including "swarm".
    # 1. Assert "swarm" not in {c["name"] for c in available_commands(prepared)}.
    # 2. Call handle_slash_prompt(prepared, "/swarm status", emit_text=emitted.append, ...).
    # 3. Assert outcome.handled is True, outcome.response["stopReason"] == "end_turn".
    # 4. Assert emitted message mentions swarm is unavailable in ACP (and does not call bridge).
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_parity_round2_wave1.py -k swarm -v`
Expected: FAIL (`"swarm"` still present in `available_commands` and dispatched).

- [ ] **Step 3: Update `zenagent/cli/acp/commands.py`**

Define `UNSUPPORTED_ACP_COMMANDS = frozenset({"swarm"})`, include it in `__all__` and `_FILTERED_COMMANDS = BLOCKED_SESSION_COMMANDS | LOCAL_UI_COMMANDS | UNSUPPORTED_ACP_COMMANDS`, and handle `name in UNSUPPORTED_ACP_COMMANDS` in `handle_slash_prompt()` by emitting a clear message explaining `/swarm` requires a local Desktop/TUI/REPL swarm panel and returning `SlashOutcome(handled=True, response={"stopReason": "end_turn"})`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_parity_round2_wave1.py tests/test_wave4_acp_parity.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/cli/acp/commands.py tests/test_parity_round2_wave1.py
git commit -m "fix(acp): filter /swarm command and return clear notice on manual invoke"
```

---

### Task 3: Gate Idle Background Job Wakeup for ACP & Lock Headless/ACP Boundaries

**Files:**
- Modify: `zenagent/app/chat.py`
- Modify: `zenagent/app/runtime/bootstrap.py`
- Modify: `zenagent/cli/acp/main.py`
- Test: `tests/test_parity_round2_wave1.py`

**Interfaces:**
- Produces:
  - `ChatController.__init__(..., background_wakeup: bool = True)` in `zenagent/app/chat.py`
  - `adopt_frontend_stack(runtime, *, background_wakeup: bool = True)` and `prepare(..., background_wakeup: bool = True)` in `zenagent/app/runtime/bootstrap.py`
  - ACP factory in `zenagent/cli/acp/main.py` passes `background_wakeup=False` to `prepare()`.

- [ ] **Step 1: Write the failing tests in `tests/test_parity_round2_wave1.py`**

```python
async def test_headless_views_false_never_wakes_on_background_job(tmp_path):
    # prepare(..., views=False) returns prepared.chat is None;
    # completing a background job emits no unsolicited stream_fn call.

async def test_acp_background_wakeup_false_skips_idle_wakeup_but_keeps_active_turn_drain(tmp_path):
    # 1. prepare(..., views=True, background_wakeup=False) does NOT subscribe idle wake hooks
    #    (firing job completion while chat is idle triggers 0 LLM calls).
    # 2. Active turn tail drain path remains intact when chat is running.
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_parity_round2_wave1.py -k wakeup -v`
Expected: FAIL (`TypeError: unexpected keyword argument 'background_wakeup'`).

- [ ] **Step 3: Implement `background_wakeup: bool = True` in `chat.py`, `bootstrap.py`, and `cli/acp/main.py`**

In `ChatController.__init__`, store `self._background_wakeup = background_wakeup` and only call `_subscribe_wake_hooks(self)` when `background_wakeup` is `True` (leaving `_after_run`'s active-turn drain intact). Thread `background_wakeup: bool = True` through `adopt_frontend_stack` and `prepare`. Pass `background_wakeup=False` in `zenagent/cli/acp/main.py`'s `_default_session_factory`.

- [ ] **Step 4: Run Wave 1 verification & full Python gate**

Run: `uv run pytest tests/test_parity_round2_wave1.py tests/test_wave4_acp_parity.py -q && bash scripts/check.sh`
Expected: PASS (0 failures, mypy & shape-gate green).

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/chat.py zenagent/app/runtime/bootstrap.py zenagent/cli/acp/main.py tests/test_parity_round2_wave1.py
git commit -m "fix(acp): disable idle background job wakeup and lock headless/acp boundaries"
```

---

## Wave 2: Shared App / CLI Control Plane Alignment

### Task 4: Shared `/mcp` Project-Level Switches & Scope Command

**Files:**
- Create: `zenagent/app/commands/mcp.py`
- Modify: `zenagent/app/commands/registry.py`
- Modify: `zenagent/app/commands/slash_args.py`
- Test: `tests/test_parity_round2_wave2.py`

**Interfaces:**
- Consumes: `zenagent/mcp/config.py` (`load_mcp_layers`, `load_project_disabled`, `set_project_enabled`, `move_mcp_server`, `trust_project_server`, `untrusted_project_servers`) and `zenagent/mcp/builtin.py` (`BUILTIN_SERVERS`, `builtin_row`, `set_builtin_enabled`).
- Produces: `async def run_mcp_command(services: AppServices, argument: str) -> CommandResult` in `zenagent/app/commands/mcp.py`; `ARG_VALUES["mcp"] = ("enable", "disable", "scope", "trust", "retry", "add")`.

- [ ] **Step 1: Write the failing tests in `tests/test_parity_round2_wave2.py`**

```python
async def test_slash_mcp_lists_layers_and_toggles_project_enabled(tmp_path, monkeypatch):
    # Seed global & project mcp.json + untrusted server.
    # 1. /mcp lists global, project (including untrusted/disabled tags), and builtin rows.
    # 2. /mcp disable <global_name> writes project disabled set and calls runtime.refresh_mcp().
    # 3. /mcp enable <global_name> re-enables it; unknown name returns error without mutating files.
    # 4. /mcp enable <untrusted_project_name> does NOT add it to trust list (still untrusted).
    # 5. /mcp scope <name> project moves server layer via move_mcp_server().
    # 6. /mcp trust <untrusted_project_name> trusts it and refreshes MCP.
    # 7. /mcp retry refreshes MCP.
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_parity_round2_wave2.py -k slash_mcp -v`
Expected: FAIL (`ModuleNotFoundError: zenagent.app.commands.mcp` or old `/mcp` ignores `enable`/`disable`/`scope`).

- [ ] **Step 3: Implement `zenagent/app/commands/mcp.py` and wire `registry.py` + `slash_args.py`**

Implement `run_mcp_command(services: AppServices, argument: str) -> CommandResult` supporting: bare `/mcp`, `add`/`wizard` (`screen="mcp-add"`), `enable <name>`, `disable <name>`, `scope <name> global|project`, `trust <name>`, and `retry`. When `services.runtime.agent.is_streaming` is `True`, persist config without calling `refresh_mcp()` and append a note that changes apply after the current turn. Update `registry.py` to delegate `_mcp` to `run_mcp_command` and add `ARG_VALUES["mcp"]` in `slash_args.py`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_parity_round2_wave2.py -k slash_mcp -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/commands/mcp.py zenagent/app/commands/registry.py zenagent/app/commands/slash_args.py tests/test_parity_round2_wave2.py
git commit -m "feat(commands): add project-level enable/disable/scope/trust to shared /mcp"
```

---

### Task 5: CLI `zen mcp` Project-Level Switches & Scope Alignment

**Files:**
- Modify: `zenagent/cli/mcpcmd.py`
- Modify: `zenagent/cli/main.py`
- Test: `tests/test_parity_round2_wave2.py`

**Interfaces:**
- Consumes: `zenagent/mcp/config.py` (`load_mcp_layers`, `load_project_disabled`, `set_project_enabled`, `move_mcp_server`, `trust_project_server`, `untrusted_project_servers`).
- Produces: `run_mcp_command(action: str | None, name: str | None, extra: str | None = None) -> int` supporting `zen mcp [list]`, `zen mcp enable|disable <name>` (builtin or project-level), `zen mcp scope <name> global|project`, `zen mcp trust <name>`.

- [ ] **Step 1: Write the failing tests in `tests/test_parity_round2_wave2.py`**

```python
def test_cli_zen_mcp_project_enable_disable_and_scope(tmp_path, monkeypatch, capsys):
    # 1. zen mcp list prints global, project, untrusted, and builtin rows.
    # 2. zen mcp disable <configured_name> sets project disabled and exits 0.
    # 3. zen mcp enable <configured_name> clears project disabled and exits 0.
    # 4. zen mcp enable <unknown> exits 2 and writes nothing.
    # 5. zen mcp scope <configured_name> project moves layer and exits 0; invalid target exits 2.
    # 6. zen mcp enable <untrusted_project_name> does not auto-trust it.
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_parity_round2_wave2.py -k cli_zen_mcp -v`
Expected: FAIL (`unknown builtin mcp server` or `unknown mcp action: scope`).

- [ ] **Step 3: Update `zenagent/cli/mcpcmd.py` and `zenagent/cli/main.py`**

Extend `run_mcp_command(action: str | None, name: str | None, extra: str | None = None) -> int` to handle `list` (alias of bare `zen mcp`), `enable`/`disable` (checking `BUILTIN_SERVERS` first, then `load_mcp_layers(Path.cwd())` via `set_project_enabled`), and `scope <name> global|project` (via `move_mcp_server`). Ensure `cli/main.py`'s `mcp` dispatch forwards the optional 3rd positional argument (`extra`).

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_parity_round2_wave2.py tests/test_mcp_builtin.py tests/test_mcp_trust.py tests/test_mcp_project_scope.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/cli/mcpcmd.py zenagent/cli/main.py tests/test_parity_round2_wave2.py
git commit -m "feat(cli): align zen mcp with project-level enable/disable and scope"
```

---

### Task 6: Windowed `JsonlUsageLedger` & CLI / TUI / REPL Usage Alignment

**Files:**
- Modify: `zenagent/usage_ledger.py`
- Modify: `zenagent/usage.py`
- Modify: `zenagent/cli/usagecmd.py`
- Modify: `zenagent/cli/main.py`
- Modify: `zenagent/app/commands/registry.py`
- Modify: `zenagent/cli/render.py`
- Modify: `zenagent/cli/tui/app.py`
- Test: `tests/test_parity_round2_wave2.py`

**Interfaces:**
- Produces:
  - `JsonlUsageLedger.summarize_window(self, days: int | None = None, *, since_ms: int | None = None) -> dict` in `zenagent/usage_ledger.py` (keys: `days`, `calls`, `input`, `output`, `cache_read`, `cache_write`, `total_tokens`, `total_cost`, `models: dict[str, dict]`, leaving existing `summarize()` untouched).
  - `render_ledger_summary(stats: dict, *, days: int | None = None, sessions: int | None = None) -> str` in `zenagent/usage.py`.
  - `run_usage(since: str | None = None, days: int | None = None, json_output: bool = False, print_fn=print) -> int` in `zenagent/cli/usagecmd.py`.

- [ ] **Step 1: Write the failing tests in `tests/test_parity_round2_wave2.py`**

```python
def test_ledger_summarize_window_filters_by_days_and_keeps_cost(tmp_path):
    # Write two UsageRecords: one 2 days ago (cost=0.12), one 45 days ago (cost=9.99).
    # 1. summarize_window(days=7) includes only the recent record with total_cost == 0.12.
    # 2. Existing summarize(days=7) still returns full-history overview (Desktop contract unchanged).

def test_cli_usage_days_flag_and_backward_compat_json(tmp_path, monkeypatch):
    # Verify `run_usage(days=7, json_output=True)` returns sessions, total_cost, total_tokens, models.

async def test_slash_usage_includes_ledger_summary(tmp_path, monkeypatch):
    # `/usage 7` returns current-session summary plus 7-day ledger totals.
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_parity_round2_wave2.py -k usage -v`
Expected: FAIL (`AttributeError: 'JsonlUsageLedger' object has no attribute 'summarize_window'`).

- [ ] **Step 3: Implement `summarize_window`, `render_ledger_summary`, CLI `--days`, and `/usage`**

1. In `zenagent/usage_ledger.py`, add `summarize_window(self, days: int | None = None, *, since_ms: int | None = None) -> dict` calling `self.backfill_if_needed()` and aggregating only records with `timestamp_ms >= cutoff_ms`, preserving `cost_total` and `provider` per model.
2. In `zenagent/usage.py`, add `render_ledger_summary(stats: dict, *, days: int | None = None, sessions: int | None = None) -> str`.
3. In `zenagent/cli/usagecmd.py` and `zenagent/cli/main.py`, add `--days <N>` (default `30` when neither `--days` nor `--since` is given), convert `--since` to `since_ms`, query `JsonlUsageLedger().summarize_window(...)`, keep lightweight `sessions = len(session_paths(since))` so `--json` retains `sessions`, `total_cost`, `total_tokens`, `models`.
4. In `zenagent/app/commands/registry.py`, update `_usage` to parse optional positive integer `days` (default `30`), fetch `summarize_window(days=days)` via `asyncio.to_thread`, and append formatted ledger summary to `CommandResult.message` (which TUI `open_usage` and REPL `render_command_result` display alongside current-session usage).

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_parity_round2_wave2.py tests/test_usage.py tests/test_usage_ledger.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/usage_ledger.py zenagent/usage.py zenagent/cli/usagecmd.py zenagent/cli/main.py zenagent/app/commands/registry.py zenagent/cli/render.py zenagent/cli/tui/app.py tests/test_parity_round2_wave2.py
git commit -m "feat(usage): unify CLI and /usage on JsonlUsageLedger.summarize_window"
```

---

### Task 7: In-Session `/ssh` Read-Only & Connectivity Test Command

**Files:**
- Create: `zenagent/app/commands/ssh.py`
- Modify: `zenagent/app/commands/registry.py`
- Modify: `zenagent/app/commands/slash_args.py`
- Test: `tests/test_parity_round2_wave2.py`

**Interfaces:**
- Consumes: `zenagent/ssh/store.py` (`load_ssh_store`, `get_ssh_host`) and `zenagent/ssh/runner.py` (`test_ssh_host`).
- Produces: `async def run_ssh_command(argument: str) -> CommandResult` in `zenagent/app/commands/ssh.py`; registered as `"ssh"` in `registry.py` (total shared commands becomes `63`); `ARG_VALUES["ssh"] = ("list", "show", "test")`.

- [ ] **Step 1: Write the failing tests in `tests/test_parity_round2_wave2.py`**

```python
async def test_slash_ssh_list_show_test_and_write_guidance(tmp_path, monkeypatch):
    # Seed SSH store with host "prod" (identity_file="/keys/id_ed25519").
    # 1. /ssh and /ssh list show "prod" and never leak key file contents.
    # 2. /ssh show prod displays host/port/user/identity_file path/enabled.
    # 3. /ssh test prod calls monkeypatched test_ssh_host and prints status + latency.
    # 4. /ssh add foo returns guidance pointing to `zen ssh add` or Desktop settings.
    # 5. /ssh show missing returns unknown host message.
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_parity_round2_wave2.py -k slash_ssh -v`
Expected: FAIL (`ModuleNotFoundError: zenagent.app.commands.ssh`).

- [ ] **Step 3: Implement `zenagent/app/commands/ssh.py` and register in `registry.py` + `slash_args.py`**

Implement `run_ssh_command(argument: str) -> CommandResult` handling `""`/`list`, `show <alias>`, `test <alias>`, and returning clear CLI/Desktop guidance for mutating verbs (`add`, `remove`, `enable`, `disable`). Register `"ssh"` in `registry.py` and `ARG_VALUES["ssh"] = ("list", "show", "test")` in `slash_args.py`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_parity_round2_wave2.py tests/test_ssh_store.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/commands/ssh.py zenagent/app/commands/registry.py zenagent/app/commands/slash_args.py tests/test_parity_round2_wave2.py
git commit -m "feat(commands): add shared /ssh list/show/test command"
```

---

### Task 8: TUI `/settings` Provider Router Row & RPC Router Contract Check

**Files:**
- Modify: `zenagent/cli/tui/screens/editors.py`
- Modify: `zenagent/i18n/en.py`
- Modify: `zenagent/i18n/zh.py`
- Test: `tests/test_tui_settings_panel.py`

**Interfaces:**
- Consumes: `zenagent/providers/config_store.py::upsert_router_config`, `zenagent/app/runtime/provider_reload.py::reload_providers`, `zenagent/providers/router.py::RouterConfig`.
- Produces: `"router"` row in `SettingsPanel._CHOICE_ROWS` with `"on"` / `"off"` options and tier summary note; symmetric i18n keys in `en.py` and `zh.py`.

- [ ] **Step 1: Write the failing test in `tests/test_tui_settings_panel.py`**

```python
async def test_settings_panel_router_toggle_persists_and_reloads(tmp_path, monkeypatch):
    # Drive SettingsPanel via _activate("router") -> select "on" (when tiers configured)
    # and assert config.toml router.enabled == True and reload_providers invoked.
    # Also assert enabling when no tiers configured emits guidance without crashing.
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_tui_settings_panel.py -k router -v`
Expected: FAIL (`"router"` missing from `SettingsPanel`).

- [ ] **Step 3: Add `"router"` row to `SettingsPanel` and i18n catalogs**

Add `"router"` row (`tui.settings.router`) to `SettingsPanel` rows, `_CHOICE_ROWS`, `_current_value("router")` (`"on"` / `"off"`), `_options_for("router")`, and `_apply_choice("router", value)` calling `upsert_router_config` + `reload_providers(runtime)` (rejecting `"on"` with a clear notice if all tiers are empty). Add matching `tui.settings.router` keys in `en.py` and `zh.py`.

- [ ] **Step 4: Run Wave 2 verification & full Python gate**

Run: `uv run pytest tests/test_tui_settings_panel.py tests/test_i18n.py tests/test_rpc_contract.py tests/test_parity_round2_wave2.py -q && bash scripts/check.sh`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/cli/tui/screens/editors.py zenagent/i18n/en.py zenagent/i18n/zh.py tests/test_tui_settings_panel.py
git commit -m "feat(tui): add Provider Router toggle to /settings panel"
```

---

## Wave 3: Unified Slash Dispatch Entry Point & Final Audit

### Task 9: Extract `app/commands/dispatch.py` and Wire TUI + REPL

**Files:**
- Create: `zenagent/app/commands/dispatch.py`
- Modify: `zenagent/cli/tui/app_parts/drafts.py`
- Modify: `zenagent/cli/tui/app_parts/commands.py`
- Modify: `zenagent/cli/repl.py`
- Test: `tests/test_parity_round2_wave3.py`

**Interfaces:**
- Consumes: `zenagent/app/commands/skill.py::build_skill_submission`, `zenagent/app/commands/registry.py::CommandRegistry`, `zenagent/templates.py::expand`.
- Produces:
  - `SlashResolution(kind: Literal["none", "prompt", "command", "extension", "blocked"], prompt_text: str = "", command_name: str = "", argument: str = "", command_result: CommandResult | None = None, message: str = "", is_error: bool = False)`
  - `async def execute_extension_command(command: Any, argument: str, runtime: Any) -> tuple[str, bool]`
  - `async def resolve_slash_input(text: str, *, runtime: Any, commands: CommandRegistry | None = None, blocked_names: Collection[str] = (), prompt_only: bool = False) -> SlashResolution`

- [ ] **Step 1: Write the failing tests in `tests/test_parity_round2_wave3.py`**

```python
async def test_resolve_slash_input_priority_and_mid_sentence_skill():
    # 1. Mid-sentence "please /skill:demo run" -> kind="prompt" (before leading "/" check).
    # 2. Mid-sentence "please /help" -> kind="none".
    # 3. Leading "/blocked" in blocked_names -> kind="blocked".
    # 4. Leading "/help" -> kind="command" via CommandRegistry.
    # 5. Leading "/my-tpl arg" -> kind="prompt" via templates.expand.
    # 6. Leading "/my-ext arg" -> kind="extension" via execute_extension_command (sync & async).
    # 7. prompt_only=True expands /skill: and templates, leaves builtin/extension as kind="none".
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_parity_round2_wave3.py -k resolve_slash -v`
Expected: FAIL (`ModuleNotFoundError: zenagent.app.commands.dispatch`).

- [ ] **Step 3: Implement `zenagent/app/commands/dispatch.py` and wire TUI + REPL**

Implement `SlashResolution`, `execute_extension_command`, and `resolve_slash_input` following the exact 3-step priority (1: `build_skill_submission` with `reserved_names`; 2: non-`/` returns `kind="none"`; 3: `blocked_names` → `CommandRegistry` → `templates` → `extension_commands` → `kind="none"`). Refactor `zenagent/cli/tui/app_parts/drafts.py`, `commands.py`, and `zenagent/cli/repl.py` to delegate to `resolve_slash_input` and remove duplicate template/extension branches.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_parity_round2_wave3.py tests/test_skill_commands.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/commands/dispatch.py zenagent/cli/tui/app_parts/drafts.py zenagent/cli/tui/app_parts/commands.py zenagent/cli/repl.py tests/test_parity_round2_wave3.py
git commit -m "refactor(commands): unify slash/skill/template/extension dispatch for TUI and REPL"
```

---

### Task 10: Wire RPC + ACP to `dispatch.py`, Update Wire Schema & Finalize `docs/frontend-matrix.md`

**Files:**
- Modify: `zenagent/cli/rpc/ops_config.py`
- Modify: `zenagent/cli/rpc/server.py`
- Modify: `zenagent/cli/rpc/protocol/_chat.py`
- Modify: `desktop/src/rpc/wire.gen.ts` (generated via `scripts/gen_rpc_ts.py`)
- Modify: `zenagent/cli/acp/commands.py`
- Modify: `docs/frontend-matrix.md`
- Test: `tests/test_parity_round2_wave3.py`

**Interfaces:**
- Consumes: `resolve_slash_input` from `zenagent/app/commands/dispatch.py` (Task 9).
- Produces:
  - RPC `prompt` op expands `/skill:` (including mid-sentence) and leading `template` (`prompt_only=True`), never intercepts builtin/extension commands.
  - RPC `command` op dispatches builtin commands, `extension_commands`, and `templates` (submitting expanded template via `chat.submit` with `submitted: True`, respecting busy/queue semantics); unknown commands return `failure_frame(..., code="unknown_command")`.
  - RPC `commands` op includes templates & extension commands with optional `source: "builtin" | "template" | "extension"`.
  - ACP `handle_slash_prompt` & `available_commands` support `/skill:` (including mid-sentence), `templates`, and `extension_commands` while keeping `_FILTERED_COMMANDS` blocked.

- [ ] **Step 1: Write the failing tests in `tests/test_parity_round2_wave3.py`**

```python
async def test_rpc_prompt_command_and_commands_unified_dispatch():
    # 1. prompt op expands mid-sentence /skill: and leading /template; leaves /help untouched.
    # 2. command op executes extension command (ok=True, message=...), submits template (ok=True, submitted=True),
    #    handles template while busy via chat.submit semantics, and returns failure_frame with stable code for unknown.
    # 3. commands op returns builtin + template + extension entries with source field.

async def test_acp_unified_dispatch_supports_templates_extensions_and_mid_sentence_skill():
    # 1. available_commands() lists templates & extension commands (excluding _FILTERED_COMMANDS).
    # 2. handle_slash_prompt expands mid-sentence /skill:, expands /template, and runs /extension.
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_parity_round2_wave3.py -k "rpc_prompt or acp_unified" -v`
Expected: FAIL (RPC ignores templates/extensions; ACP ignores templates/extensions/mid-sentence skill).

- [ ] **Step 3: Wire RPC (`ops_config.py`, `server.py`, `protocol/_chat.py`) & ACP (`acp/commands.py`)**

1. In `ops_config.py` / `server.py`, call `resolve_slash_input(..., prompt_only=True)` in `prompt` op, and `resolve_slash_input(...)` in `command` op; use `failure_frame(..., code="unknown_command")` for unknown commands.
2. In `protocol/_chat.py`, add optional `source` field (`"builtin" | "template" | "extension"`) to the command info view and run `uv run python scripts/gen_rpc_ts.py` to regenerate `desktop/src/rpc/wire.gen.ts`.
3. In `zenagent/cli/acp/commands.py`, delegate `handle_slash_prompt` to `resolve_slash_input(..., blocked_names=_FILTERED_COMMANDS)` and include templates + extension commands in `available_commands()`.
4. Update `docs/frontend-matrix.md` to reflect completed Wave 2 & Wave 3 statuses (63 shared commands, MCP project scope `●` across CLI/TUI/REPL, Usage Ledger `●`, SSH `/ssh`, TUI Router `●`, unified templates/extensions `●` across all 4 interactive surfaces).

- [ ] **Step 4: Run full Python & Desktop gates**

Run: `bash scripts/check.sh && bash scripts/check-desktop.sh`
Expected: PASS (all pytest, ruff, mypy, shape-gate, gen_rpc_ts --check, worktrees, desktop style guards, eslint, unit tests, tsc & vite build green).

- [ ] **Step 5: Commit**

```bash
git add zenagent/cli/rpc/ops_config.py zenagent/cli/rpc/server.py zenagent/cli/rpc/protocol/_chat.py desktop/src/rpc/wire.gen.ts zenagent/cli/acp/commands.py docs/frontend-matrix.md tests/test_parity_round2_wave3.py
git commit -m "feat(parity): complete unified slash dispatch across RPC/ACP and finalize frontend-matrix"
```
