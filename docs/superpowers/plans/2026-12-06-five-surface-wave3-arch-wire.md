# Five-Surface Parity Wave 3 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eliminate P1.5 and P0 structural debt across surfaces: extract `GoalRunner` for headless `--goal` and ACP single-turn goals, expose `MetricsSession` (default project persistence + query API/op/command), separate `rewind` and file `restore` wire ops, expand `slash_args.py` + RPC `commands[].args`, and add `zen -p -` stdin piping.

**Architecture:** New leaf modules `zenagent/app/goal_runner.py` and `zenagent/cli/rpc/ops_history.py` (holding `metrics`/`rewind`/`restore` RPC handlers so `server.py` and `ops_config.py` stay well under shape budgets), keeping strict acyclic layering and backward-compatible `PROTOCOL_VERSION = 4`.

**Tech Stack:** Python 3.11+ (pytest, ruff, mypy), TypeScript (`desktop/src/rpc/types.ts`, `wire.gen.ts`), `scripts/check.sh`, `scripts/check-desktop.sh`.

**Spec:** `docs/superpowers/specs/2026-12-06-five-surface-parity-design.md` (§8 Wave 3)

## Global Constraints

- Zero import cycles (`python3 scripts/check_shape.py`).
- `PROTOCOL_VERSION = 4` backward-compatible; all new RPC ops declared in `protocol/_chat.py`, `desktop/src/rpc/types.ts`, and `wire.gen.ts` regenerated via `scripts/gen_rpc_ts.py`.
- All new slash commands (`/metrics`, `/checkpoints`) documented in `docs/guide/commands.md` and command count updated in `README.md` / `README.zh-CN.md`.
- Headless `--goal`: exit 0 & `ok: true` ONLY when `goal.status == "complete"`; default `max_turns=20` when `ZENAGENT_GOAL_MAX_TURNS` unset; persisted `check` commands stay paused unless `--goal-check` or `--yes` is explicitly supplied.
- Headless stdin piping uses explicit `-p -` so non-TTY without `-p` preserves line-based REPL contract.

## Review Focus

1. `zen -p "obj" --goal` where verifier returns `not_met` repeatedly without `ZENAGENT_GOAL_MAX_TURNS`: stops at default 20 turns with `status="budget_limited"`, `ok=False`, exit code 1 (no runaway infinite loop).
2. `zen --resume <id> --goal` on a session with a persisted shell `check` command and WITHOUT `--yes` / `--goal-check`: refuses to execute untrusted shell check (stays `paused`, exit code 1).
3. `zen -p -` with piped stdin reads full prompt; empty stdin returns exit code 1 (and valid JSON error when `--json`).
4. `metrics` op works out-of-the-box without `--metrics` CLI flag (default memory recorder + `~/.zenagent/projects/<key>/metrics.jsonl`).
5. `rewind` (`status|branches|clear`) and `restore` (`list|apply`) stay cleanly separated and never interfere with each other.

---

### Task 1: Decoupled `GoalRunner` & Headless `--goal` / `--goal-check` (§8.1)

**Files:**
- Create: `zenagent/app/goal_runner.py`
- Modify: `zenagent/cli/main.py`
- Test: `tests/test_wave3_parity.py`

**Interfaces:**
- Produces:
  - `GoalRunner(runtime: RuntimeLike)` with `async def run_to_completion(objective: str | None = None, *, check: str | None = None, resume_existing: bool = False, trust_persisted_check: bool = False, default_max_turns: int | None = None, images=None) -> GoalView | None`.
  - CLI `--goal` and `--goal-check CMD` flags in `cli/main.py::build_parser` & `run_headless`.
  - Headless `--json` additive `"goal"` summary dict when `goal_mode=True`.

---

### Task 2: Default `MetricsSession` Persistence + Query API / RPC `metrics` / `/metrics` (§8.2 #1)

**Files:**
- Modify: `zenagent/app/metrics.py`
- Modify: `zenagent/app/runtime_assembly.py`
- Modify: `zenagent/app/commands.py` (`/metrics`)
- Create: `zenagent/cli/rpc/ops_history.py` (`HistoryOps`: `metrics`, `rewind`, `restore`)
- Modify: `zenagent/cli/rpc/server.py`, `zenagent/cli/rpc/protocol/_chat.py`, `desktop/src/rpc/types.ts`, `desktop/src/rpc/wire.gen.ts`
- Modify: `zenagent/i18n/en.py`, `zenagent/i18n/zh.py`, `docs/guide/commands.md`, `README.md`, `README.zh-CN.md`
- Test: `tests/test_wave3_parity.py`

**Interfaces:**
- Produces:
  - `default_metrics_path(root: Path) -> Path`, `load_metrics_history(path: Path, *, limit: int = 50) -> list[dict]`, `MetricsSession.current_snapshot(termination=None) -> dict`.
  - RPC `metrics` (`op: "current" | "history"`, `limit?: int`) + `/metrics`.

---

### Task 3: Separated `rewind` & `restore` App/RPC/Slash Surfaces (§8.2 #2)

**Files:**
- Modify: `zenagent/app/rewind.py` (`status()`, `list_branches(session)`, `clear_checkpoint()`)
- Modify: `zenagent/app/commands.py` (`/checkpoints [clear]`)
- Modify: `zenagent/app/command_policy.py` (`"checkpoints"` in `DEFERRED_COMMANDS`)
- Modify: `zenagent/cli/rpc/ops_history.py`, `server.py`, `protocol/_chat.py`, `desktop/src/rpc/types.ts`
- Test: `tests/test_wave3_parity.py`

**Interfaces:**
- Produces:
  - `RewindState.status() -> dict`, `list_branches(session) -> list[dict]`.
  - RPC `rewind` (`op: "status" | "branches" | "clear"`) and RPC `restore` (`op: "list" | "apply"`, `run?: int`).
  - Shared `/checkpoints [clear]`.

---

### Task 4: Expanded `slash_args.py` + RPC `commands[].args` + Headless `-p -` Stdin (§8.2 #3, §8.3)

**Files:**
- Modify: `zenagent/app/slash_args.py`
- Modify: `zenagent/cli/rpc/ops_config.py` (`_commands_result` includes `args`)
- Modify: `zenagent/cli/rpc/protocol/_chat.py` (`CommandSummary.args`)
- Modify: `zenagent/cli/main.py` (`-p -` reads stdin)
- Modify: `zenagent/i18n/en.py`, `zenagent/i18n/zh.py`
- Test: `tests/test_wave3_parity.py`

**Interfaces:**
- Produces:
  - Expanded `ARG_VALUES` covering `/desktop`, `/goal`, `/sessions`, `/pin`, `/shake`, `/jobs`, `/export`, `/search`, `/checkpoints`.
  - RPC `commands` returns `[{"name", "description", "args"?: list[str]}]`.
  - `zen -p -` reads prompt from `sys.stdin`.
