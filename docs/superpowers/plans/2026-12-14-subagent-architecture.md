# Subagent First-Class Architecture Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Promote subagents into a first-class top-level subsystem `zenagent/subagent/` with a clean `subagent` / `subagent_control` tool surface, complete rename away from `task` (zero backwards compatibility), dual context-overflow protection, activity watchdog with graceful wind-down, `resume` / `steer` lifecycle support, and safe wakeup & slot coordination.

**Architecture:** Extract all subagent storage, worktree isolation, policy, watchdog, runtime, registry, and tools into `zenagent/subagent/` sitting above `agent/` and alongside `tools/`/`mcp/`/`plugins/`. Invert the `agent → subagent` dependency via a lightweight `BackgroundResultSource` protocol in `zenagent/agent/background_result.py` so `agent/` never imports `tools/` or `subagent/`. Inject app-layer compaction (`compact_messages_in_memory`) and live `[subagent]` config getters from `app/runtime_assembly.py`.

**Tech Stack:** Python 3.12+ (`asyncio`, `dataclasses`, `pytest`), TypeScript / React (`desktop/`), Prompt Registry (`zenagent/prompts/spec.py`), RPC Wire Codegen (`scripts/gen_rpc_ts.py`), Architecture Shape Gate (`scripts/check_shape.py`).

**Spec:** `docs/superpowers/specs/2026-12-14-subagent-architecture-design.md`

## Global Constraints

- **Target baseline:** Current `main` (`v0.21.1`); `zenagent/app/swarm/` does not exist on this branch and is out of scope.
- **Layering invariant:** `cli → app → (subagent | tools | mcp | plugins) → agent → providers → types/events`. `zenagent/subagent/` must never import `zenagent.app` or `zenagent.cli`; `zenagent/agent/` must never import `zenagent.subagent`, `zenagent.tools`, `zenagent.app`, or `zenagent.cli`. Zero new cycles in `scripts/import_graph.py --runtime`.
- **Zero backwards compatibility:** Remove `[task]` config, `task` tool, `task_N` IDs, `<task-result>` tags, `<sessions>/tasks/` dir, `task_child_system.md`, and `tools/task.md` completely.
- **Shape & quality gates:** `bash scripts/check.sh` must pass cleanly (ruff, mypy with zero new overrides, `scripts/check_shape.py`, `python3 scripts/gen_rpc_ts.py --check`, `scripts/check_worktrees.py`, `pytest -q`).
- **Prompt budgets:** Single tool description ≤ `TOOL_BUDGET_CHARS` (900 chars); update `PROMPT_VERSION` and prompt goldens when blocks change.
- **Command doc contract:** Adding `/subagents` must update `docs/guide/commands.md` and `README.md` command counts.
- **Portability:** No top-level POSIX-only imports inside `zenagent/subagent/`.

## Review Focus

1. **Corrupted tail on `resume` after hard abort / idle timeout:** A transcript ending with an `AssistantMessage` containing `ToolCall` blocks without matching `ToolResultMessage`s must have synthetic error `ToolResultMessage`s appended before the resumed prompt so providers never reject with HTTP 400. *(Pinned in Task 6)*
2. **Mid-run compaction shrinking `state.messages` mid-recording:** When a running child compacts 40 messages down to 6, `SubagentStore` must not lose subsequent messages due to stale integer offsets, and `load()` must replay cleanly from the latest `compaction` boundary. *(Pinned in Task 4 & Task 6)*
3. **Sync subagent timeout + immediate `resume` without disk session:** A headless / memory-only sync subagent that hits `idle_timeout` must still expose `id="sub_N"` in `<subagent-result>`, not trigger a duplicate background wakeup, and be resumable from in-memory transcript storage. *(Pinned in Task 4, Task 6 & Task 7)*
4. **`resume` when original worktree disappeared or mode downgraded from `auto` to `ask`:** Must never silently fall back to writing on the main working tree — auto-recreate an isolated worktree in `auto` mode with an explicit path notice, or return `error_kind="policy"` when non-`auto` requests write isolation. *(Pinned in Task 7)*
5. **Unattended automation round whose main agent spawns async subagents:** `automation_exec.settle()` must drain (within the round timeout) or cancel owner-scoped in-flight subagents *before* calling `reset_settings` and `set_unattended(False)` so a late wakeup can never stall an interactive approval prompt. *(Pinned in Task 8)*

---

### Task 1: Single-Turn Context Prune Fix & `BackgroundResultSource` Decoupling

**Files:**
- Modify: `zenagent/config.py`
- Modify: `zenagent/agent/background_result.py`
- Modify: `zenagent/agent/agent.py`
- Modify: `zenagent/tools/jobs.py`
- Test: `tests/test_context_guard.py`, `tests/test_agent_background_injection.py`, `tests/test_chat_background_wakeup.py`

**Interfaces:**
- Produces in `zenagent/config.py`: `naive_overflow_prune(messages: list[Message], context_window: int, last_usage: Usage | None = None) -> list[Message]` (now prunes atomic assistant+tool_result steps inside a single-`UserMessage` turn while preserving the anchor `UserMessage` and newest step).
- Produces in `zenagent/agent/background_result.py`:
  - `BackgroundResultItem(job_id: str, status: str, body: str, exit_code: int | None = None, duration_ms: int | None = None)`
  - `BackgroundResultSource(Protocol)` with `drain_undelivered(owner_id: str) -> list[BackgroundResultItem]`, `add_finish_hook(hook: Callable[[object], None]) -> Callable[[], None]`, `spawn_count(owner_id: str) -> int`
  - `register_source(name: str, source_getter: Callable[[], BackgroundResultSource | None]) -> None`
  - `registered_sources() -> list[BackgroundResultSource]`
- Produces in `zenagent/agent/agent.py`: `Agent.MAX_AUTO_WAKES = 16`, `Agent.MAX_CHAINED_WAKES = 3`, `Agent.wake_for_background_results() -> bool`, `Agent.reset_wake_budget() -> None`, `Agent.note_auto_wake_turn() -> None` (or internal flag tracking whether an auto-wake turn spawned new background work).

- [ ] **Step 1: Write failing tests for single-UserMessage step pruning and dual-counter background wakeup**

Add tests in `tests/test_context_guard.py`:
```python
async def test_naive_overflow_prune_trims_single_user_turn_by_atomic_steps():
    # 1 UserMessage + 6 (AssistantMessage with ToolCall + ToolResultMessage) steps
    # Assert: pruned list keeps leading SystemMessage, anchor UserMessage[0],
    # drops oldest complete (assistant + tool_results) steps, never orphans tool_call/result.
```
Add tests in `tests/test_agent_background_injection.py`:
```python
async def test_wake_budget_allows_16_parallel_completions_without_chaining():
    # 10 staggered background results from the original user turn all wake cleanly (< 16).

async def test_chained_wake_budget_stops_after_3_nested_spawns():
    # Each auto-wake turn spawns a new background job; 4th chained wake returns False.
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_context_guard.py tests/test_agent_background_injection.py -v`
Expected: FAIL (single-turn prune returns unchanged list; `MAX_AUTO_WAKES` caps at 3).

- [ ] **Step 3: Implement atomic-step pruning in `zenagent/config.py`**

Add helper `_split_turn_steps(turn: list[Message]) -> tuple[Message | None, list[list[Message]]]` separating an optional leading `UserMessage` anchor from atomic steps (each `AssistantMessage` grouped with all contiguous following `ToolResultMessage`s; any other message as a 1-item step). In `naive_overflow_prune()`, after whole-turn pruning, if `len(turns) == 1 and remaining > target`, pop oldest steps while `len(steps) > 1 and remaining > target` and rebuild `[*leading, *(anchor if present), *kept_step_messages]`.

- [ ] **Step 4: Implement `BackgroundResultSource` registry in `zenagent/agent/background_result.py` and wire `jobs.py` & `agent.py`**

In `zenagent/agent/background_result.py`, define `BackgroundResultItem`, `BackgroundResultSource`, `register_source()`, `unregister_source()`, `registered_sources()`, and `subscribe_all_finish_hooks(hook)`.
In `zenagent/tools/jobs.py`, add `drain_undelivered(owner_id)` and `spawn_count(owner_id)` (monotonic per-owner counter incremented in `start()`) on `JobManager`, and register `"jobs"` with `background_result.register_source` at module import (via a safe getter returning `None` if no running loop).
In `zenagent/agent/agent.py`, remove direct imports of `task_registry` and `tools.jobs`; pull undelivered items via `background_result.registered_sources()`. Implement `_wake_spent` (`MAX_AUTO_WAKES = 16`) and `_chained_wakes` (`MAX_CHAINED_WAKES = 3`): snapshot total `spawn_count(owner_id)` across sources before an auto-wake turn and increment `_chained_wakes` in `finally` if the turn spawned any new background item.

- [ ] **Step 5: Run tests to verify pass**

Run: `pytest tests/test_context_guard.py tests/test_agent_background_injection.py tests/test_agent_background_result.py tests/test_chat_background_wakeup.py -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add zenagent/config.py zenagent/agent/background_result.py zenagent/agent/agent.py zenagent/tools/jobs.py tests/test_context_guard.py tests/test_agent_background_injection.py
git commit -m "refactor(agent): step-level context prune and BackgroundResultSource wakeup decoupling"
```

---

### Task 2: `[subagent]` Config Section & Limits Registry (Replace `[task]`)

**Files:**
- Modify: `zenagent/limits.py`
- Modify: `zenagent/config.py`
- Modify: `zenagent/app/limits_apply.py`
- Test: `tests/test_limits.py`, `tests/test_config.py`

**Interfaces:**
- Produces in `zenagent/limits.py`: `SUBAGENT_KNOBS: tuple[Limit, ...]` replacing `TASK_KNOBS`, with table `"subagent"` and section `"subagents"`:
  - `idle_timeout_s`: default `300`, int, `0..86400`, `apply="immediate"`
  - `timeout_s`: default `0`, int, `0..86400`, `apply="immediate"`
  - `wind_down_grace_s`: default `60`, int, `0..600`, `apply="immediate"`
  - `retries`: default `2`, int, `0..10`, `apply="immediate"`
  - `keep_transcripts`: default `64`, int, `1..10000`, `apply="session"`
  - `max_transcript_bytes`: default `32 * 1024 * 1024`, int, `1MB..2GB`, `apply="session"`
  - `max_transcript_file_bytes`: default `8 * 1024 * 1024`, int, `1MB..2GB`, `apply="session"`
- Produces in `zenagent/config.py`: `DEFAULT_SUBAGENT_IDLE_TIMEOUT_S = 300`, `DEFAULT_SUBAGENT_TIMEOUT_S = 0`, `DEFAULT_SUBAGENT_WIND_DOWN_GRACE_S = 60`, `DEFAULT_SUBAGENT_RETRIES = 2`, `DEFAULT_SUBAGENT_KEEP_TRANSCRIPTS = 64`, `DEFAULT_SUBAGENT_MAX_TRANSCRIPT_BYTES = 32 * 1024 * 1024`, `DEFAULT_SUBAGENT_MAX_TRANSCRIPT_FILE_BYTES = 8 * 1024 * 1024`, and `UserConfig.subagent_*` fields. `[subagent]` is global-only; `[task]` is no longer accepted.

- [ ] **Step 1: Write failing config and limits tests**

In `tests/test_config.py` and `tests/test_limits.py`, test:
- Default `UserConfig` has `subagent_idle_timeout_s == 300`, `subagent_timeout_s == 0`, `subagent_wind_down_grace_s == 60`, `subagent_retries == 2`.
- Parsing `[subagent]` validates ranges (negative values / `retries > 10` / `wind_down_grace_s > 600` / `max_transcript_file_bytes > max_transcript_bytes` raise `ValueError`).
- Project-level `[subagent]` is rejected as global-only; legacy `[task]` raises `UnknownConfigField`.
- `write_managed` round-trips `[subagent]` losslessly and `limits_apply.copy_onto` copies all seven `subagent_*` attributes.

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_config.py tests/test_limits.py -v`
Expected: FAIL

- [ ] **Step 3: Replace `[task]` with `[subagent]` in `zenagent/limits.py`, `zenagent/config.py`, and `zenagent/app/limits_apply.py`**

Update `MANAGED_TABLES`, `MANAGED_NOTES`, `SUBAGENT_KNOBS`, `_GLOBAL_ONLY_SECTIONS`, `_SUBAGENT_KEYS`, `_parse_subagent()`, `UserConfig` fields, `_merge_user_configs()`, and `limits_apply.copy_onto()`. Remove `_TASK_KEYS`, `_TASK_RETIRED`, `TASK_KNOBS`, and `DEFAULT_TASK_*`.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_config.py tests/test_limits.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/limits.py zenagent/config.py zenagent/app/limits_apply.py tests/test_config.py tests/test_limits.py
git commit -m "feat(config): replace [task] with [subagent] watchdog and retry knobs"
```

---

### Task 3: Extract In-Memory Mid-Run Compaction Core

**Files:**
- Modify: `zenagent/app/compact.py`
- Test: `tests/test_compact.py`

**Interfaces:**
- Produces in `zenagent/app/compact.py`:
  - `async def compact_messages_in_memory(messages: list[Message], usage: Usage | None, *, model: Model, api_key: str, session_id: str | None = None, stream_fn: StreamFn | None = None, threshold: float = AUTO_COMPACT_THRESHOLD, keep_recent_tokens: int = KEEP_RECENT_TOKENS, abort: AbortToken | None = None, usage_source: str = "compact", preserve_goal_anchor: bool = False) -> tuple[UserMessage, list[Message]] | None`
  - Returns `(summary_msg, tail)` when compacted, or `None` when below threshold / aborted / failed / empty.

- [ ] **Step 1: Write failing test for `compact_messages_in_memory`**

In `tests/test_compact.py`:
```python
async def test_compact_messages_in_memory_does_not_require_session_and_preserves_usage_source():
    # Feed messages crossing threshold with a fake stream_fn, usage_source="subagent",
    # preserve_goal_anchor=True. Assert returns (summary_msg, tail), never touches disk,
    # emits usage_scope source="subagent", and includes original task prompt text in summarizer input.
```

- [ ] **Step 2: Run test to verify failure**

Run: `pytest tests/test_compact.py::test_compact_messages_in_memory_does_not_require_session_and_preserves_usage_source -v`
Expected: FAIL (`ImportError`)

- [ ] **Step 3: Implement `compact_messages_in_memory` and delegate `compact_in_run` to it in `zenagent/app/compact.py`**

Extract the threshold check, `_choose_cut`, `_render_transcript`, `compose_compact`, and `safe_stream` call from `compact_in_run` into `compact_messages_in_memory`. When `preserve_goal_anchor=True` and `previous is None`, prepend a brief instruction to `user_prompt` telling the summarizer to preserve the original task objective, file-scope constraints, and list of modified files verbatim. Have `compact_in_run` call `compact_messages_in_memory` and then perform the existing session-file append.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_compact.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/compact.py tests/test_compact.py
git commit -m "refactor(compact): extract session-free compact_messages_in_memory for subagents"
```

---

### Task 4: Top-Level `zenagent/subagent/` Foundation (`config`, `store`, `worktree`, `policy`)

**Files:**
- Create: `zenagent/subagent/__init__.py`
- Create: `zenagent/subagent/config.py`
- Create: `zenagent/subagent/store.py`
- Create: `zenagent/subagent/worktree.py`
- Create: `zenagent/subagent/policy.py`
- Modify: `tests/test_layering.py`
- Test: `tests/test_subagent_store.py`, `tests/test_subagent_worktree.py`, `tests/test_subagent_policy.py`

**Interfaces:**
- Produces:
  - `zenagent/subagent/config.py`: `SubagentLimits`, `SubagentRuntimeConfig(idle_timeout_s: int, timeout_s: int, wind_down_grace_s: int, retries: int, loop_guard_threshold: int, max_result_bytes: int, limits: SubagentLimits)`
  - `zenagent/subagent/store.py`: `SUBAGENTS_DIRNAME = "subagents"`, `subagent_dir(session_path)`, `carry_subagent_dir(old, new, *, skip=None)`, `trash_subagent_dir(session_path, trash_dir)`, `SubagentMeta(call_id, name, model, started_at, status, duration_ms, cost, tokens, truncated, delegation_depth, resumed_from="", profile="", worktree_used=False, worktree_path="", worktree_branch="", worktree_base_sha="")`, `SubagentStore` with `begin(...)`, `append(call_id, messages)`, `record_compaction(call_id, compacted_messages, *, dropped, before, after)`, `finish(call_id, *, status, duration_ms, cost, tokens, worktree_used=False, worktree_path="", worktree_branch="", worktree_base_sha="")`, `list()`, `meta(call_id)`, `load(call_id)` (replays from last `compaction` boundary on disk; returns cached messages in memory-only mode), `path_for(call_id)`.
  - `zenagent/subagent/worktree.py`: `WorktreeError`, `WorktreeLease(..., reused: bool = False)`, `git_repo_root(path)`, `create_isolated_worktree(repo_root, *, label)`, `reuse_isolated_worktree(path, *, repo_root, label, branch, base_sha)`, `finalize_isolated_worktree(lease)` (when `lease.reused` is `True`, refreshes `diff_stat` & `changed_files` and keeps branch/dir unconditionally).
  - `zenagent/subagent/policy.py`: `child_allowed(tool, *, auto)`, `child_tool_names(base_tools, *, auto)`, `wrap_worktree_gate(parent_gate, worktree_root)`, `assemble_child_spec(...)` (resolves model/thinking/tools/system_prompt/gate for plain or profiled dispatches).

- [ ] **Step 1: Write failing tests for store compaction/memory-load, worktree reuse finalize, policy denylist, and layering guard**

- `tests/test_subagent_store.py`: test `record_compaction()` resets cursor so subsequent messages append cleanly and `load()` replays only from the latest compaction boundary; test `finish()` persists `worktree_path`/`branch`/`base_sha`/`worktree_used` readable via `meta(call_id)`; test memory-only `SubagentStore(None)` retains messages and returns them from `load(call_id)`.
- `tests/test_subagent_worktree.py`: test `reuse_isolated_worktree` + `finalize_isolated_worktree` never deletes the worktree or branch even when no new edits occurred on the resumed turn.
- `tests/test_subagent_policy.py`: test `subagent` and `subagent_control` are denied to children regardless of `auto` mode; test `wrap_worktree_gate` blocks writes outside root.
- `tests/test_layering.py`: add `test_subagent_never_imports_app_or_cli()`.

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_subagent_store.py tests/test_subagent_worktree.py tests/test_subagent_policy.py tests/test_layering.py -v`
Expected: FAIL (`ModuleNotFoundError: zenagent.subagent`)

- [ ] **Step 3: Implement `zenagent/subagent/{__init__,config,store,worktree,policy}.py`**

Keep each file focused and low-complexity. In `store.py`, store `self._memory[call_id]["messages"] = list(messages)` on `append`/`record_compaction` when `self._directory is None`. On disk, `record_compaction` writes `{"type": "compaction", "dropped": dropped, "before": before, "after": after}` followed by each `Message.to_json()` in `compacted_messages`, and sets `self._written[call_id] = len(compacted_messages)`. In `load()`, scan lines and reset `messages = []` whenever `payload.get("type") == "compaction"`.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_subagent_store.py tests/test_subagent_worktree.py tests/test_subagent_policy.py tests/test_layering.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/subagent/ tests/test_subagent_store.py tests/test_subagent_worktree.py tests/test_subagent_policy.py tests/test_layering.py
git commit -m "feat(subagent): add zenagent/subagent foundation (store, worktree, policy, config)"
```

---

### Task 5: Activity Watchdog & Two-Phase Wind-Down (`zenagent/subagent/watchdog.py`)

**Files:**
- Create: `zenagent/subagent/watchdog.py`
- Test: `tests/test_subagent_watchdog.py`

**Interfaces:**
- Produces in `zenagent/subagent/watchdog.py`:
  - `WIND_DOWN_PROMPT: str`
  - `WatchdogState = Literal["active", "winding_down", "aborted_idle", "aborted_wall", "stopped"]`
  - `class SubagentWatchdog`:
    - `__init__(self, *, idle_timeout_s: float, wall_timeout_s: float, wind_down_grace_s: float, on_steer: Callable[[str], None], on_abort: Callable[[], None], on_wind_down: Callable[[], None] | None = None)`
    - `start() -> None`
    - `touch() -> None` (resets idle deadline)
    - `async def stop() -> None`
    - properties: `state: WatchdogState`, `winding_down: bool`, `stop_reason: str` (`""`, `"idle_timeout"`, `"timeout_wind_down"`, `"timeout"`)

- [ ] **Step 1: Write failing tests for all watchdog state transitions**

In `tests/test_subagent_watchdog.py` (using short millisecond budgets for deterministic fast tests):
1. `test_idle_timeout_aborts_immediately_without_steer`: no `touch()` → fires `on_abort`, `stop_reason == "idle_timeout"`, `on_steer` never called.
2. `test_activity_touches_reset_idle_timer`: periodic `touch()` keeps watchdog `active` well past `idle_timeout_s`.
3. `test_wall_timeout_triggers_wind_down_steer_then_grace_abort`: `wall_timeout_s` fires `on_steer(WIND_DOWN_PROMPT)` and `on_wind_down`, sets `winding_down == True`; if stopped before `wind_down_grace_s`, `stop_reason == "timeout_wind_down"` and `on_abort` not called; if not stopped within grace, fires `on_abort` and `stop_reason == "timeout"`.
4. `test_wall_timeout_with_zero_grace_aborts_immediately`: `wind_down_grace_s == 0` skips steer and calls `on_abort` (`stop_reason == "timeout"`).
5. `test_both_zero_disables_watchdog`: neither timer fires.

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_subagent_watchdog.py -v`
Expected: FAIL (`ModuleNotFoundError`)

- [ ] **Step 3: Implement `SubagentWatchdog` in `zenagent/subagent/watchdog.py`**

Use monotonic deadlines (`_last_activity = time.monotonic()`) with one idle monitor task and one wall-clock monitor task cleanly cancelled in `stop()`. While in `winding_down`, ignore subsequent idle expiry so the grace period alone governs the hard abort.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_subagent_watchdog.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/subagent/watchdog.py tests/test_subagent_watchdog.py
git commit -m "feat(subagent): add activity watchdog with two-phase wall-clock wind-down"
```

---

### Task 6: Subagent Registry & Runtime (`registry.py`, `runtime.py`)

**Files:**
- Create: `zenagent/subagent/registry.py`
- Create: `zenagent/subagent/runtime.py`
- Modify: `zenagent/subagent/__init__.py`
- Test: `tests/test_subagent_registry.py`, `tests/test_subagent_runtime.py`

**Interfaces:**
- Consumes: `store.py`, `watchdog.py`, `policy.py`, `config.py`, `agent/background_result.py`.
- Produces in `zenagent/subagent/registry.py`:
  - `KILL_GRACE_S = 5.0`, `SUBAGENT_RUN_RETENTION = 64`
  - `UnknownSubagentError(KeyError)`
  - `SubagentRun(subagent_id, call_id, name, model_id, started_at, is_async, status, envelope, details, spend_reported, delivered, stop_requested, run_id, profile_id, delegation_depth, worktree_used, worktree_path, worktree_branch, worktree_base_sha, ...)` with `progress() -> dict`
  - `SubagentManager` with:
    - `register_sync(call_id, name, model_id, *, profile_id="", delegation_depth=1) -> SubagentRun` (assigns `sub_N`, `is_async=False`, `delivered=True`, does NOT fire finish hooks)
    - `finish_sync(run, *, envelope, details)`
    - `start(call_id, name, model_id, coro_factory, *, profile_id="", delegation_depth=1) -> SubagentRun` (assigns `sub_N`, `is_async=True`, increments owner spawn count, fires finish hooks)
    - `find(ref: str) -> SubagentRun | None` (matches `sub_N` or `call_id`)
    - `steer(ref: str, message: str) -> SubagentRun` (raises `UnknownSubagentError` if missing, `ValueError` if not running)
    - `wait(ref: str | None = None, *, owner_id: str = "", timeout_s: float = 120.0) -> SubagentRun | None` (`ref=None` waits for first running async child of `owner_id`)
    - `kill(ref: str, *, grace_s: float = KILL_GRACE_S) -> SubagentRun`
    - `has_running(owner_id: str) -> bool`
    - `cancel_for_owner(owner_id: str, *, grace_s: float = KILL_GRACE_S) -> int`
    - `drain_undelivered(owner_id: str) -> list[BackgroundResultItem]` & `spawn_count(owner_id: str) -> int` (registered on `background_result` as `"subagents"`)
  - `envelope_text(name, status, duration_ms, cost, tokens, output, error, *, subagent_id="", call_id="", reason="", turns=0) -> str` emitting `<subagent-result id="sub_N" call_id="..." ...>` with stop notes for `idle_timeout`, `timeout_wind_down`, `timeout`, `killed` (including `subagent(resume="<id>", ...)` hint).
- Produces in `zenagent/subagent/runtime.py`:
  - `SubagentObserver`, `ObserverSource`, `CompactorFactory`
  - `sanitize_resumed_messages(messages: list[Message]) -> list[Message]`
  - `construct_child(*, model, api_key, thinking, stream_fn, system_prompt, child_tools, artifact_sink, before_tool_call, session_id=None, retries=0, loop_guard_threshold=..., max_result_bytes=..., compact_context=None, messages=None) -> Agent`
  - `run_child(*, child, prompt_body, name, call_id, store, started, config, on_update, get_observer=None, run=None, delegation_depth=None, resumed_from="", profile_id="") -> tuple[str, dict]`

- [ ] **Step 1: Write failing tests for registry (`sub_N`, sync+async, steer, wait-any, cancel_for_owner) and runtime (sanitize tail, compaction recording, watchdog touch, retries inheritance)**

In `tests/test_subagent_runtime.py`:
- `test_sanitize_resumed_messages_closes_dangling_tool_calls`: trailing `AssistantMessage` with 2 `ToolCall`s and only 1 `ToolResultMessage` → appends synthetic error `ToolResultMessage` for the missing `tool_call_id` only.
- `test_run_child_feeds_watchdog_and_records_compaction`: child triggers `context_compacted` mid-run → `SubagentStore` records compaction boundary and subsequent turns persist without offset corruption; watchdog stays alive.
- `test_run_child_inherits_retries_and_limits_and_reports_id_in_envelope`: verifies `child.retries`, `child.loop_guard_threshold`, `child.max_result_bytes`, and `<subagent-result id="sub_1" call_id="...">`.

In `tests/test_subagent_registry.py`:
- `test_sync_registration_never_triggers_wakeup_but_is_findable_by_sub_id`
- `test_steer_running_child_succeeds_and_finished_child_raises`
- `test_wait_without_id_returns_first_finished_owner_child`
- `test_has_running_and_cancel_for_owner_scopes_strictly_by_owner_id`

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_subagent_registry.py tests/test_subagent_runtime.py -v`
Expected: FAIL

- [ ] **Step 3: Implement `zenagent/subagent/registry.py` and `zenagent/subagent/runtime.py`**

Wire `_SubagentRecorder.on_event` to call `watchdog.touch()` on `message_start`, `message_update`, `tool_execution_start`, `tool_execution_update`, `tool_execution_end`, `retry_attempt`, `context_compacted`. On `context_compacted`, call `store.record_compaction(...)`. Register `run._steer` to call `child.steer(message)`, `watchdog.touch()`, and emit observer event `kind="steer"` with `{"message": message}`. Register `"subagents"` with `background_result.register_source` in `registry.py`.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_subagent_registry.py tests/test_subagent_runtime.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/subagent/ tests/test_subagent_registry.py tests/test_subagent_runtime.py
git commit -m "feat(subagent): implement SubagentManager registry and enhanced runtime"
```

---

### Task 7: `subagent` & `subagent_control` Tools, `wait` Cleanup, and Prompt Blocks

**Files:**
- Create: `zenagent/subagent/tools.py`
- Modify: `zenagent/tools/wait.py`
- Create: `zenagent/prompts/blocks/subagent_child_system.md`
- Create: `zenagent/prompts/blocks/tools/subagent.md`
- Create: `zenagent/prompts/blocks/tools/subagent_control.md`
- Delete: `zenagent/prompts/blocks/task_child_system.md`
- Delete: `zenagent/prompts/blocks/tools/task.md`
- Modify: `zenagent/prompts/blocks/tools/wait.md`
- Modify: `zenagent/prompts/blocks/system/tool_policy.md`
- Modify: `zenagent/prompts/spec.py`
- Modify: `zenagent/prompts/CHANGELOG.md`
- Test: `tests/test_subagent_tools.py`, `tests/test_tools_wait.py`, `tests/test_prompts.py`

**Interfaces:**
- Consumes: `zenagent/subagent/{config,store,worktree,policy,registry,runtime}.py`.
- Produces in `zenagent/subagent/tools.py`:
  - `SubagentTools(subagent: AgentTool, control: AgentTool, bind_session: Callable[[Path | None], None])`
  - `build_subagent_tools(*, model, base_tools, get_config: Callable[[], SubagentRuntimeConfig], compactor_factory=None, ...) -> SubagentTools`
  - `subagent` tool: `execution_mode="parallel"`, `approval="read"`, params `{prompt, name?, async?, model?, worktree?, profile?, resume?}`.
  - `subagent_control` tool: `execution_mode="sequential"`, `approval="read"`, params `{action?: "wait"|"steer"|"kill"|"list", id?, message?, timeout_s?}`.

- [ ] **Step 1: Write failing tests for `subagent`, `subagent_control`, and bash-only `wait`**

In `tests/test_subagent_tools.py`:
- `test_subagent_parallel_sync_dispatches_run_concurrently`: two sync `subagent` calls in one batch overlap in wall time (`execution_mode == "parallel"`).
- `test_worktree_true_outside_auto_returns_policy_error`: returns `is_error=True, error_kind="policy"`.
- `test_resume_sync_and_async_loads_prior_messages_and_sets_resumed_from`: resumes finished `sub_1` (both disk and memory-only), preserves `delegation_depth`, rejects running target with steer hint.
- `test_resume_worktree_matrix`: covers (a) preserved worktree reused in `auto` and kept on second finalize, (b) preserved worktree resumed read-only in `ask`, (c) vanished worktree recreated in `auto` with path notice, (d) vanished worktree rejected with `policy` in `ask`.
- `test_subagent_control_wait_steer_kill_list`: exercises all four actions, including `steer` on finished target pointing to `resume`, and `wait` with no `id`.
- `test_live_config_getter_applies_timeout_changes_without_rebuilding_tool`.

In `tests/test_tools_wait.py`:
- Update tests to assert `wait` only accepts bash `bg_N` jobs, has no `action="kill"` parameter, and returns unknown-job error for `sub_1`.

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_subagent_tools.py tests/test_tools_wait.py -v`
Expected: FAIL

- [ ] **Step 3: Implement `zenagent/subagent/tools.py`, trim `zenagent/tools/wait.py`, and update prompts**

Keep `tools.py` cleanly decomposed into small helpers (`_resolve_resume_target`, `_prepare_worktree`, `_execute_spawn`, `_execute_control`) so every function stays well under `check_shape.py` thresholds.
Remove all `task_N` / `action="kill"` / `subagents_runtime` imports from `zenagent/tools/wait.py`.
Update prompt blocks (`subagent_child_system.md`, `tools/subagent.md`, `tools/subagent_control.md`, `tools/wait.md`, `system/tool_policy.md`) staying within `TOOL_BUDGET_CHARS = 900` per tool and `system.tool_policy` word/char budgets; bump `PROMPT_VERSION` in `zenagent/prompts/spec.py` (adjust `system.environment` `budget_chars` only if the added `subagent_control` name grows the tool roster past 244 chars) and log the bump in `zenagent/prompts/CHANGELOG.md`.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_subagent_tools.py tests/test_tools_wait.py tests/test_prompts.py -v`
Expected: PASS (if prompt golden test flags expected snapshot drift, record for regeneration in Task 10 or regenerate here via the repo's golden script).

- [ ] **Step 5: Commit**

```bash
git add zenagent/subagent/tools.py zenagent/tools/wait.py zenagent/prompts/ tests/test_subagent_tools.py tests/test_tools_wait.py
git commit -m "feat(subagent): add subagent & subagent_control tools and simplify wait to bash-only"
```

---

### Task 8: App Wiring, `/subagents` Command, Slot/Automation Safety & Legacy Deletion

**Files:**
- Create: `zenagent/app/subagent_commands.py`
- Modify: `zenagent/app/runtime_assembly.py`
- Modify: `zenagent/app/runtime.py`
- Modify: `zenagent/app/runtime_types.py`
- Modify: `zenagent/app/chat.py`
- Modify: `zenagent/app/subagent_tracker.py`
- Modify: `zenagent/app/sessions.py`
- Modify: `zenagent/app/projects.py`
- Modify: `zenagent/app/automation_run.py`
- Modify: `zenagent/app/background_commands.py`
- Modify: `zenagent/app/commands.py`
- Modify: `zenagent/app/permissions.py`
- Modify: `zenagent/cli/rpc/slot_pool.py`
- Modify: `zenagent/cli/rpc/automation_exec.py`
- Modify: `zenagent/cli/rpc/automations.py`
- Modify: `zenagent/cli/sessionscmd.py`
- Modify: `zenagent/cli/repl_ops.py`
- Delete: `zenagent/agent/subagents.py`
- Delete: `zenagent/agent/subagents_runtime.py`
- Delete: `zenagent/agent/task_registry.py`
- Delete: `zenagent/agent/worktree_iso.py`
- Delete: `zenagent/tools/task.py`
- Test: `tests/test_subagent_commands.py`, `tests/test_slot_pool.py`, `tests/test_automation_exec.py`, `tests/test_subagent_tracker.py`, `tests/test_subagent_runs.py`

**Interfaces:**
- Produces in `zenagent/app/subagent_commands.py`: `async def run_subagents_command(argument: str) -> str` handling `""` (list), `"steer <id> <msg>"`, `"kill <id>"`.
- Produces in `zenagent/app/runtime.py`: `runtime.subagent_tools: SubagentTools | None` (replaces `runtime.task_tool`), wired into `tool_registry` (`subagent` + `subagent_control`) and rebound on `switch_session`.

- [ ] **Step 1: Write failing tests for `/subagents`, `slot_pool` protection, and `automation_exec.settle` subagent drain/cancel**

- `tests/test_subagent_commands.py`: test `/subagents` list, `/subagents steer sub_1 msg`, `/subagents kill sub_1`, and `/jobs` no longer listing or killing `sub_N`.
- `tests/test_slot_pool.py`: test `sweep_idle_slots()` skips an unclaimed idle slot whose `agent._wake_owner()` has a running subagent even after `WARM_S` (900s), and sweeps it once the subagent finishes.
- `tests/test_automation_exec.py`: test `settle()` with an in-flight async subagent waits for completion (or cancels via `cancel_for_owner` on timeout) *before* `reset_settings` and `set_unattended(False)`.

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_subagent_commands.py tests/test_slot_pool.py tests/test_automation_exec.py -v`
Expected: FAIL

- [ ] **Step 3: Wire `zenagent/subagent/` across `app/`, `cli/rpc/`, and `cli/`; delete the 5 legacy files**

Key wiring points:
- `runtime_assembly.py`: build live `get_config` lambda reading `runtime.user_config.subagent_*` + `runtime.limits` + `max(runtime.user_config.subagent_retries, options.retries)`; pass `compactor_factory` wrapping `compact_messages_in_memory(..., usage_source="subagent", preserve_goal_anchor=True)` (disabled when `not runtime.auto_compact`).
- `chat.py`: match `event.tool_name in ("subagent", "subagent_control")` for spend accounting and `event.tool_name == "subagent"` for disk meta invalidation; subscribe wakeup hooks via `background_result.subscribe_all_finish_hooks(...)`; use `carry_subagent_dir` + `get_subagent_manager().running_call_ids()`.
- `subagent_tracker.py`: match `card.name == "subagent"`, use `SubagentStore` & `get_subagent_manager()` from `zenagent.subagent`, handle `kind == "steer"` observer event gracefully.
- `background_commands.py`: remove `task_registry` import; `/jobs` handles bash `JobManager` only. Register `/subagents` in `commands.py` delegating to `run_subagents_command`. Update `permissions.py` read-tier allowlist (`"task"` → `"subagent"`, `"subagent_control"`). Move REPL transcript inspection from `/jobs logs` to `/subagents logs` in `repl_ops.py`.
- `slot_pool.py`: in `sweep_idle_slots()`, skip slot if `get_subagent_manager().has_running(slot.runtime.agent._wake_owner())`.
- `automation_exec.py`: in `settle()`, after `live.idle` finishes normally and before `reset_settings`/`set_unattended(False)`, wait within the remaining round `timeout_s` while `has_running(owner_id)` (and any resulting wakeup run on `chat`), and on timeout/stop call `await get_subagent_manager().cancel_for_owner(owner_id)`.
- Delete the 5 legacy files once all imports are updated.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_subagent_commands.py tests/test_slot_pool.py tests/test_automation_exec.py tests/test_subagent_tracker.py tests/test_subagent_runs.py tests/test_layering.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add -A zenagent/ tests/test_subagent_commands.py tests/test_slot_pool.py tests/test_automation_exec.py tests/test_subagent_tracker.py tests/test_subagent_runs.py
git commit -m "refactor(app): wire zenagent/subagent, add /subagents command, protect slots & automations"
```

---

### Task 9: TUI, RPC, Desktop Frontend & i18n Adaptation

**Files:**
- Modify: `zenagent/cli/tui/widgets/tool_card.py`
- Modify: `zenagent/cli/tui/app.py`
- Modify: `zenagent/cli/prompts_cmd.py`
- Modify: `zenagent/cli/acp/mapper.py`
- Modify: `zenagent/cli/rpc/codec.py`
- Modify: `zenagent/i18n/en.py`
- Modify: `zenagent/i18n/zh.py`
- Modify: `desktop/src/state/chatStore.ts`
- Modify: `desktop/src/ui/chat/ToolRowView.tsx`
- Modify: `desktop/src/ui/chat/BackgroundRow.tsx`
- Modify: `desktop/src/ui/pages/LimitSettings.tsx`
- Modify: `desktop/src/dev/bridgeSettings.ts`
- Modify: `desktop/src/i18n/messages.ts`
- Modify: `desktop/src/i18n/messages-settings.ts`
- Regenerate: `desktop/src/rpc/wire.gen.ts`
- Test: `tests/test_tui_subagent_view.py`, `tests/test_tui_subagent_resume.py`, `tests/test_subagent_stream.py`, `tests/test_i18n.py`, `desktop/` unit tests (`npm --prefix desktop test`)

**Interfaces:**
- Tool result details for async `subagent` dispatch carry `"subagent_id": "sub_N"` (replaces `"task_id"`).
- Config table name on wire/settings is `"subagent"` (replaces `"task"`), exposing the 7 knobs from Task 2.

- [ ] **Step 1: Write/update failing frontend & TUI tests**

Update `tests/test_tui_subagent_view.py`, `tests/test_tui_subagent_resume.py`, `tests/test_subagent_stream.py`, and desktop tests (search `desktop/` tests for `'task'` / `task_id`) to assert `name == "subagent"`, `subagent_id`, and `[subagent]` limit rows (`idle_timeout_s`, `wind_down_grace_s`, `retries`).

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_tui_subagent_view.py tests/test_tui_subagent_resume.py tests/test_subagent_stream.py tests/test_i18n.py -v`
Expected: FAIL

- [ ] **Step 3: Update TUI, RPC codec, i18n catalogs, and Desktop UI; regenerate wire types**

- `tool_card.py`: `if name == "subagent":`
- `tui/app.py`: update running-tool label lookup (`"task"` → `"subagent"`)
- `cli/prompts_cmd.py`: update builtin tool roster (`("todo", "subagent", "subagent_control")`)
- `cli/acp/mapper.py`: map `"subagent"` and `"subagent_control"` to `"other"`
- `chatStore.ts`: `if (node.name === 'subagent' && typeof details.subagent_id === 'string') return details.subagent_id`
- `ToolRowView.tsx`: `const isSubagent = node.name === 'subagent'`
- `BackgroundRow.tsx`: read `details.subagent_id` instead of `details.task_id`
- `LimitSettings.tsx` & `bridgeSettings.ts`: match `knob.table === 'subagent'` and include `idle_timeout_s`, `timeout_s`, `wind_down_grace_s`, `retries`, `keep_transcripts`, `max_transcript_bytes`, `max_transcript_file_bytes`.
- `en.py`, `zh.py`, `messages.ts`, `messages-settings.ts`: add `/subagents` command messages and the new `[subagent]` setting labels/descriptions; remove stale `[task]` keys.
- Run `python3 scripts/gen_rpc_ts.py` to refresh `desktop/src/rpc/wire.gen.ts`.

- [ ] **Step 4: Run Python & Desktop tests**

Run: `pytest tests/test_tui_subagent_view.py tests/test_tui_subagent_resume.py tests/test_subagent_stream.py tests/test_i18n.py -v && npm --prefix desktop test`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/cli/ zenagent/i18n/ desktop/ tests/test_tui_subagent_view.py tests/test_tui_subagent_resume.py tests/test_subagent_stream.py
git commit -m "feat(ui): adapt TUI, RPC, desktop frontend, and i18n to subagent subsystem"
```

---

### Task 10: Docs, Legacy Test Migration, Shape Budget & Full Gate Verification

**Files:**
- Modify: `docs/guide/commands.md`
- Modify: `README.md`
- Modify: `docs/architecture.md`
- Modify: `docs/architecture/budget.json`
- Delete or Migrate: `tests/test_task.py`, `tests/test_task_delivered.py`, `tests/test_subagents_runtime.py`, `tests/test_subagents_store.py`, `tests/test_subagent_depth.py`, `tests/test_subagent_profiles.py` (migrate surviving unique coverage into `tests/test_subagent_*.py` and remove obsolete `task`-named test files)
- Update: prompt goldens (under `tests/` where golden snapshots live)

- [ ] **Step 1: Migrate remaining legacy tests and update docs/goldens**

1. Inspect `tests/test_task.py`, `tests/test_task_delivered.py`, `tests/test_subagents_runtime.py`, `tests/test_subagents_store.py`, `tests/test_subagent_depth.py`, `tests/test_subagent_profiles.py`: update imports/tool names/IDs (`task` → `subagent`, `task_N` → `sub_N`, `<task-result>` → `<subagent-result>`, `[task]` → `[subagent]`), fold or rename `test_task*.py` cleanly so zero tests reference deleted modules.
2. Add `/subagents` to `docs/guide/commands.md` and bump the slash command count in `README.md`. Document `zenagent/subagent/` in `docs/architecture.md`.
3. Regenerate prompt goldens if `test_prompts.py` expects updated golden hashes/snapshots.
4. Run `python3 scripts/check_shape.py --update` and remove dead entries in `docs/architecture/budget.json` belonging to deleted `zenagent/tools/task.py` / `zenagent/agent/subagents*.py` files.

- [ ] **Step 2: Run full project verification gate**

Run: `bash scripts/check.sh`
Expected: Exit 0 — ruff clean, mypy clean (zero new overrides), `check_shape.py` clean, `gen_rpc_ts.py --check` clean, `check_worktrees.py` clean, full `pytest -q` 100% green.

- [ ] **Step 3: Run Desktop typecheck & tests**

Run: `npm --prefix desktop run typecheck && npm --prefix desktop test`
Expected: Exit 0, all green.

- [ ] **Step 4: Final grep audit for stray legacy `task` tool references**

Run: `rg -n 'task_child_system|DEFAULT_TASK_TIMEOUT|tools\.task|agent\.subagents|agent\.task_registry|agent\.worktree_iso' zenagent/ desktop/src/ tests/`
Expected: Zero matches.

- [ ] **Step 5: Commit**

```bash
git add -A
git commit -m "chore(subagent): update docs, goldens, shape budget, and migrate remaining tests"
```
