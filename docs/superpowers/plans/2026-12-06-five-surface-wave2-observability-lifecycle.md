# Five-Surface Parity Wave 2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Align Sandbox & Memory runtime controls, emit and consume a first-class mid-run `compaction` `AgentEvent` across all five surfaces, expose Phase 1B worktree/goal-budget observability + immediate REPL flush/retry feedback, and align Session/Project lifecycle actions across CLI, TUI, and REPL.

**Architecture:** Four cohesive tasks respecting acyclic layering: `events.py` + `agent/loop.py` own the `compaction` event without touching `app/`; `app/commands.py` + `app/slash_args.py` own `/sandbox`, `/memory on|off`, and `/sessions` sub-actions; `cli/tui`, `cli/repl`, `cli/main`, `cli/sessionscmd`, `cli/projectscmd`, `cli/rpc`, and `cli/acp` consume those shared surfaces cleanly.

**Tech Stack:** Python 3.11+ (pytest, ruff, mypy, Textual), TypeScript (`desktop/src/rpc/types-events.ts`), `scripts/check.sh`, `scripts/check-desktop.sh`.

**Spec:** `docs/superpowers/specs/2026-12-06-five-surface-parity-design.md` (§7 Wave 2)

## Global Constraints

- Zero import cycles (`python3 scripts/check_shape.py`); `zenagent/agent` cannot import `zenagent/app`.
- `zen -p --json` remains backward-compatible with its 7 core fields; `sandbox_denials` is additive.
- `PROTOCOL_VERSION = 4` stays compatible; new `compaction` event type is additive in `codec.py` and `desktop/src/rpc/types-events.ts`.
- Keep all functions within `scripts/check_shape.py` budgets.

## Review Focus

1. `zenagent/agent/loop.py::_maybe_compact_mid_run` emits `AgentEvent(type="compaction", ...)` ONLY when `compacted is not None` and records accurate `dropped_messages` (without breaking `compact_context` mocks that return `list[Message]`).
2. `/sandbox off` when `ZENAGENT_SANDBOX` or `--sandbox` override is active: writes `prefs.sandbox_mode` AND clearly warns the user that the env/CLI override still wins for this run.
3. `/memory on` / `/memory off` immediately updates `runtime.memory_enabled`, `runtime.memory_source = "pref"`, persists project pref, and runs `runtime.reconcile()`.
4. Headless `--json` with a sandbox-denied bash call sets `sandbox_denials >= 1` while plain mode prints `[bash: sandbox-denied]` instead of `[bash: ok]`.
5. `zen sessions archive/unarchive/delete` and `zen projects list/delete` work keyless (no API key required) and support bare session IDs via `resolve_session_reference`.

---

### Task 1: Sandbox & Memory Runtime Controls Across All Surfaces (§7.1)

**Files:**
- Modify: `zenagent/app/commands.py`
- Modify: `zenagent/app/slash_args.py`
- Modify: `zenagent/cli/tui/screens/editors.py`
- Modify: `zenagent/cli/tui/screens/memory_manager.py`
- Modify: `zenagent/cli/tui/status/segments.py`
- Modify: `zenagent/cli/render.py`
- Modify: `zenagent/cli/main.py`
- Modify: `zenagent/i18n/en.py`, `zenagent/i18n/zh.py` (for new i18n keys)
- Test: `tests/test_commands.py` (or `tests/test_memory_switch.py`), `tests/test_tui_settings_panel.py`, `tests/test_cli.py`, `tests/test_repl_commands.py`

**Interfaces:**
- Produces:
  - Shared `/sandbox [status|auto|workspace-write|read-only|off]` command + `/sandbox` in `ARG_VALUES`.
  - Shared `/memory on|off` sub-actions + `/memory` in `ARG_VALUES`.
  - TUI `SettingsPanel` `"sandbox"` choice row; `StatusBand` optional `"sandbox"` segment; `MemoryManager` header showing `memory_source` and `m` toggle binding.
  - REPL `_render_settings` showing sandbox & memory state.
  - Headless `_PlainOutput` printing `[bash: sandbox-denied]` on `details.get("sandbox_denied")` and `--json` emitting additive `"sandbox_denials": int`.

---

### Task 2: Mid-run Compaction `AgentEvent` & Five-Surface Consumption (§7.2)

**Files:**
- Modify: `zenagent/events.py`
- Modify: `zenagent/agent/loop.py`
- Modify: `zenagent/app/chat.py`
- Modify: `zenagent/cli/rpc/codec.py`
- Modify: `desktop/src/rpc/types-events.ts`
- Modify: `zenagent/cli/repl.py`
- Modify: `zenagent/cli/acp/session.py`
- Modify: `zenagent/cli/main.py`
- Test: `tests/test_mid_run_compaction.py`, `tests/test_acp_session.py`, `tests/test_repl_logic.py`, `tests/test_rpc_contract.py`, `tests/test_cli.py`

**Interfaces:**
- Produces:
  - `CompactionNotice(reason: str, dropped_messages: int, before_messages: int, after_messages: int)` in `zenagent/events.py` attached to `AgentEvent(type="compaction", compaction=...)`.
  - `agent/loop.py::_maybe_compact_mid_run` returns `CompactionNotice | None`; `agent_loop` yields `AgentEvent(type="compaction", compaction=info)`.
  - Consumed by `ChatController` (TUI notice), `codec.serialize_event` (RPC/GUI), `repl._EventPrinter`, `AcpSession._on_event` (`agent_thought_chunk`), and `cli/main._PlainOutput` (`stderr` line).

---

### Task 3: Worktree & Goal Hard-Budget Observability + REPL Flush & Retry Feedback (§7.2)

**Files:**
- Modify: `zenagent/cli/tui/widgets/tool_card.py`
- Modify: `zenagent/cli/tui/widgets/goal_hud.py`
- Modify: `zenagent/cli/tui/screens/goal.py`
- Modify: `zenagent/app/goal_commands.py`
- Modify: `zenagent/app/views.py` (include configured hard limits in `GoalView` when non-zero)
- Modify: `zenagent/cli/repl.py`
- Test: `tests/test_goal.py` (or `tests/test_goal_commands.py`), `tests/test_repl_logic.py`, `tests/test_tui_tool_card.py` (check existing names)

**Interfaces:**
- Produces:
  - `GoalView` exposes `max_turns`, `max_tokens`, `max_wall_seconds` (optional ints/floats, default 0) so TUI `GoalHud`/`GoalPanel` and `/goal status` display limits alongside usage.
  - TUI `ToolCard._family_detail("task")` displays `worktree_branch` and `len(worktree_files)` when present; REPL `_EventPrinter` prints a dedicated `[worktree: <branch> · <path>]` line on `tool_execution_end`.
  - REPL `_EventPrinter` handles `retry_attempt`; `repl.py` triggers immediate end-of-run flush (status line + notices + last_error) as soon as `agent_end` settles instead of waiting for next Enter.

---

### Task 4: Session & Project Lifecycle Parity Across CLI, TUI, and REPL (§7.3)

**Files:**
- Create: `zenagent/cli/projectscmd.py`
- Modify: `zenagent/cli/sessionscmd.py`
- Modify: `zenagent/cli/main.py` (dispatch `zen projects`)
- Modify: `zenagent/app/commands.py` (`/sessions switch|archive|unarchive|delete <id|index>`)
- Modify: `zenagent/cli/tui/screens/palette_pickers.py` (`SessionPicker` archive/unarchive `a` + archived toggle `v`)
- Modify: `zenagent/cli/tui/app_parts/sessions.py` (handle archive/unarchive action)
- Test: `tests/test_sessions_cli.py` (or `tests/test_session_archive.py`), `tests/test_repl_commands.py`, `tests/test_tui_sessions.py`

**Interfaces:**
- Produces:
  - `zen sessions archive <ref>` / `unarchive <ref>` / `delete <ref> [--yes]`
  - `zen projects list [--json]` / `delete <path> [--yes]`
  - `/sessions switch|archive|unarchive|delete <target>` in shared `CommandRegistry`
  - TUI `SessionPicker` archive/unarchive (`a`) and archived-view toggle (`v`)
