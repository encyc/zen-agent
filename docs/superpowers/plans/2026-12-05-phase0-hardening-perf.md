# Phase 0: Security Hardening, Diff Consistency, Streaming Perf & CI Gate Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eliminate all P0 security, diff-staleness, and streaming-render bottlenecks across Rust/Tauri, Python backend, and React desktop frontend, and unify desktop verification into a single local/CI gate script.

**Architecture:** Five orthogonal, independently testable slices: (1) replace Windows `cmd /C start` in Tauri `open_external` with direct `ShellExecuteW` FFI and stricter URL validation; (2) strip sensitive credential/API-key env vars in `zenagent.tools.shell.command_env()` with an explicit opt-in passthrough env var; (3) invalidate `gitStore` diff cache on `loadChanges()`, refresh active file selection, and wire `frameRouter` `tool_execution_end` events across primary and split panes; (4) coalesce streaming text/thinking deltas per animation frame, collapse double `useMarkdown` + folded `ThinkingRow` parsing into a single pass, and memoize transcript turns/nodes; (5) extract `scripts/check-desktop.sh` and wire GitHub Actions `desktop` job to it.

**Tech Stack:** Rust/Tauri 2 (`desktop/src-tauri`), Python 3.11+ / pytest / ruff / mypy (`zenagent/`), TypeScript 5.9 / React 18 / Zustand 5 / `node --test` / ESLint / Vite (`desktop/`), Bash / GitHub Actions.

## Global Constraints

- Zero new third-party dependencies in Rust (`Cargo.toml`), Python (`pyproject.toml`), or Node (`desktop/package.json`).
- Preserve all existing architecture shape budgets (`scripts/check_shape.py`) — zero new import cycles in Python or `desktop/`.
- Preserve synchronous unit-test semantics for `chatStore.applyEvent` and `frameRouter.handleFrame` under Node (`node --test`).
- All Windows-only Rust code must compile cleanly under `#[cfg(target_os = "windows")]` without external crates.
- All checks must pass: `ruff check .`, `mypy zenagent`, `scripts/check_shape.py`, `scripts/gen_rpc_ts.py --check`, `pytest -q`, `scripts/check-desktop.sh --with-rust`.

## Review Focus

- Windows URLs with `&`, `|`, `^`, `%`, whitespace, or empty host (`http://`) must never reach a shell interpreter; valid URLs with query strings (`https://example.com/?a=1&b=2`) must remain openable via `ShellExecuteW`.
- `command_env()` must strip LLM/cloud secrets even with lowercase/mixed-case variants or custom `*_API_KEY`/`*_SECRET_KEY` names, while preserving normal developer vars (`PATH`, `HOME`, `VIRTUAL_ENV`, `DATABASE_URL`) and honoring `ZENAGENT_PASSTHROUGH_ENV`.
- `gitStore.loadChanges()` must only clear `diffCache` entries for the active `scope`, avoid racing stale `git_diff` responses when selection changes mid-flight, and refresh on `tool_execution_end` from both primary session and split panes without introducing a `frameRouter -> gitStore` import cycle.
- Delta coalescing must flush immediately before any non-delta event (`message_end`, `tool_execution_start`, `thinking_end`, `agent_end`, `result`, `error`, `sessionEnded`) so ordering is strictly preserved and cross-session deltas never mix.
- Single-pass markdown + file-ref extraction must preserve exact `DOMPurify` sanitization, update links when a referenced path settles as missing, and avoid re-parsing unrelated messages when an unrelated path verdict settles.

---

### Task 1: Fix Windows `open_external` Command Injection in Tauri Shell

**Files:**
- Modify: `desktop/src-tauri/src/rpc.rs:983-1043`

**Interfaces:**
- Produces: hardened `open_external(url: String) -> Result<(), String>` and `is_openable_http_url(url: &str) -> bool`.

- [ ] **Step 1: Add failing unit tests in `open_external_tests`**
  - Verify `is_openable_http_url` rejects empty host (`"http://"`, `"https://"`), whitespace (`"https://example.com/a b"`, `"https://example.com/\tx"`), and accepts valid query strings (`"https://example.com/path?a=1&b=2"`).
- [ ] **Step 2: Run `cargo test --manifest-path desktop/src-tauri/Cargo.toml open_external_tests`**
  - Expected: FAIL on empty-host and whitespace assertions.
- [ ] **Step 3: Replace Windows `cmd /C start` with `ShellExecuteW` FFI and harden `is_openable_http_url`**
  - Add `#[cfg(target_os = "windows")] fn open_url_windows(url: &str) -> Result<(), String>` calling `shell32::ShellExecuteW` via `std::os::windows::ffi::OsStrExt::encode_wide`.
  - Reject whitespace and empty authority in `is_openable_http_url`.
- [ ] **Step 4: Run `cargo test --manifest-path desktop/src-tauri/Cargo.toml` and `cargo check --tests --manifest-path desktop/src-tauri/Cargo.toml`**
  - Expected: PASS with 0 warnings/errors.
- [ ] **Step 5: Commit**
  - `git add desktop/src-tauri/src/rpc.rs && git commit -m "fix(desktop): use ShellExecuteW for open_external on Windows"`

---

### Task 2: Scrub Sensitive Environment Variables in `zenagent.tools.shell.command_env()`

**Files:**
- Modify: `zenagent/tools/shell.py:134-141`
- Test: `tests/test_tools_bash.py`

**Interfaces:**
- Produces: `command_env(*, passthrough: Iterable[str] = ()) -> dict[str, str]` and `is_sensitive_env_key(name: str) -> bool`.

- [ ] **Step 1: Write failing tests in `tests/test_tools_bash.py`**
  - Test `command_env()` strips `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `DEEPSEEK_API_KEY`, `AWS_SECRET_ACCESS_KEY`, `GH_TOKEN`, custom `FOO_API_KEY` / `MY_PRIVATE_KEY`.
  - Test `command_env()` keeps `PATH`, `HOME`, `VIRTUAL_ENV`, `DATABASE_URL`, and ordinary vars.
  - Test `ZENAGENT_PASSTHROUGH_ENV` and `passthrough=` allow explicit opt-in keys through.
  - Test real `BASH.execute("call_1", {"command": "env"}, None)` does not leak an injected sentinel `ANTHROPIC_API_KEY`.
- [ ] **Step 2: Run `uv run pytest tests/test_tools_bash.py -k env -v`**
  - Expected: FAIL (keys currently leak).
- [ ] **Step 3: Implement `is_sensitive_env_key()` and scrubbed `command_env()` in `zenagent/tools/shell.py`**
  - Strip exact known secret/token names and sensitive suffixes (`_API_KEY`, `_API_KEYS`, `_API_TOKEN`, `_SECRET_KEY`, `_ACCESS_KEY`, `_SECRET_ACCESS_KEY`, `_PRIVATE_KEY`, `_AUTH_TOKEN`, `_ACCESS_TOKEN`, `_SESSION_TOKEN`) unless listed in `ZENAGENT_PASSTHROUGH_ENV` or `passthrough`.
- [ ] **Step 4: Run `uv run pytest tests/test_tools_bash.py tests/test_jobs.py -v` and `uv run mypy zenagent/tools/shell.py`**
  - Expected: PASS.
- [ ] **Step 5: Commit**
  - `git add zenagent/tools/shell.py tests/test_tools_bash.py && git commit -m "fix(tools): scrub sensitive credentials from bash command_env"`

---

### Task 3: Fix `gitStore.diffCache` Invalidation & Multi-Pane Tool Refresh

**Files:**
- Modify: `desktop/src/state/frameRouter.ts`
- Modify: `desktop/src/state/gitStore.ts`
- Test: `desktop/tests/gitStore.test.ts`

**Interfaces:**
- Produces in `frameRouter.ts`: `onToolExecutionEnd(listener: () => void): () => void`.
- Consumes in `gitStore.ts`: `onToolExecutionEnd` (unidirectional: `gitStore -> frameRouter`, zero cycles).

- [ ] **Step 1: Write failing tests in `desktop/tests/gitStore.test.ts`**
  - After `loadChanges()`, `openFile` fetches a fresh `git_diff` instead of returning stale cache; other worktree scopes remain intact.
  - When a file is currently selected, `loadChanges()` refreshes its cached diff and updates selection state.
  - Dispatching `tool_execution_end` via `frameRouter.handleFrame` for either primary session or an open pane triggers a debounced `git_changes` refresh when work panel is open.
- [ ] **Step 2: Run `node --test desktop/tests/gitStore.test.ts`**
  - Expected: FAIL.
- [ ] **Step 3: Implement `onToolExecutionEnd` in `frameRouter.ts` and scoped cache invalidation + active diff reload in `gitStore.ts`**
  - Invalidate only `${scope?.path ?? ''}:` keys on successful `loadChanges()`, guard in-flight `git_diff` updates with a request generation token, and subscribe `scheduleGitRefresh()` to `onToolExecutionEnd`.
- [ ] **Step 4: Run `node --test desktop/tests/gitStore.test.ts desktop/tests/frameRouter.test.ts` and `python3 scripts/check_shape.py`**
  - Expected: PASS, 0 cycles.
- [ ] **Step 5: Commit**
  - `git add desktop/src/state/frameRouter.ts desktop/src/state/gitStore.ts desktop/tests/gitStore.test.ts && git commit -m "fix(desktop): invalidate git diff cache and refresh on pane tool completion"`

---

### Task 4: Streaming Performance — RAF Delta Coalescing, Single-Pass Markdown & Memoization

**Files:**
- Create: `desktop/src/state/deltaCoalescer.ts`
- Modify: `desktop/src/state/frameRouter.ts`
- Modify: `desktop/src/ui/chat/markdown.ts`
- Modify: `desktop/src/state/fileExistence.ts`
- Modify: `desktop/src/ui/chat/AssistantNodeView.tsx`
- Modify: `desktop/src/ui/chat/ChatView.tsx`
- Modify: `desktop/src/ui/chat/ToolRowView.tsx`
- Create: `desktop/tests/deltaCoalescer.test.ts`
- Modify: `desktop/tests/markdown.test.ts`

**Interfaces:**
- Produces in `deltaCoalescer.ts`: `createDeltaCoalescer(deliver, schedule?)` with `enqueue(target, event)`, `flush(target?)`, `clear()`.
- Produces in `markdown.ts`: `renderMarkdownWithRefs(text, labels, options): { html: string; fileRefs: string[] }` and `useMarkdownWithRefs(text, labels, options)`.
- Produces in `fileExistence.ts`: `useCheckedFileRefPaths(refs: readonly string[]): Readonly<Record<string, boolean>>` (returns stable subset keyed to `refs`).

- [ ] **Step 1: Write failing tests in `desktop/tests/deltaCoalescer.test.ts` and `desktop/tests/markdown.test.ts`**
  - Coalescer batches consecutive `text_delta` / `thinking_delta` per target into one delivery per scheduled frame; flushes synchronously before any non-delta event or `thinking_delta <-> text_delta` switch; isolates targets (`primary` vs pane sessions).
  - `renderMarkdownWithRefs` returns both sanitized `html` and deduplicated `fileRefs` in a single pass, including paths marked missing in `missingPaths` (so probes stay stable without double render).
- [ ] **Step 2: Run `node --test desktop/tests/deltaCoalescer.test.ts desktop/tests/markdown.test.ts`**
  - Expected: FAIL.
- [ ] **Step 3: Implement `deltaCoalescer.ts`, wire into `frameRouter.ts`, implement single-pass `renderMarkdownWithRefs` + `useCheckedFileRefPaths`, split `ThinkingBody` for lazy folded mount, and add `React.memo` / `useMemo(groupTurns)`**
  - Ensure Node env without `requestAnimationFrame` flushes synchronously so all existing `frameRouter.test.ts` tests remain unchanged.
  - Ensure `ThinkingRow` does not run `useMarkdownWithRefs` while `open === false`.
- [ ] **Step 4: Run `pnpm --dir desktop test && pnpm --dir desktop lint && pnpm --dir desktop build` and `python3 scripts/check_shape.py`**
  - Expected: PASS with 0 warnings and 0 cycles.
- [ ] **Step 5: Commit**
  - `git add desktop/src/ desktop/tests/ && git commit -m "perf(desktop): coalesce streaming deltas, single-pass markdown, and memoize transcript"`

---

### Task 5: Unify Desktop Quality Gate Script & CI Wiring

**Files:**
- Create: `scripts/check-desktop.sh`
- Modify: `.github/workflows/ci.yml`

**Interfaces:**
- Produces: executable `scripts/check-desktop.sh [--with-e2e] [--with-rust]`.

- [ ] **Step 1: Create `scripts/check-desktop.sh`**
  - Run all 5 style guards (`lint:tokens`, `lint:motion`, `lint:radius`, `lint:refs`, `lint:scales`), `pnpm lint`, `pnpm test`, `pnpm build`; optionally run `pnpm e2e` (`--with-e2e`) and `cargo check --tests` + `cargo test` (`--with-rust`).
- [ ] **Step 2: Wire `.github/workflows/ci.yml` `desktop` job to run `bash ../scripts/check-desktop.sh --with-e2e` (after playwright browser install)**
- [ ] **Step 3: Run `bash scripts/check-desktop.sh --with-rust`**
  - Expected: all style checks, ESLint, 100+ unit tests, TypeScript + Vite build, and Rust cargo tests pass.
- [ ] **Step 4: Commit**
  - `git add scripts/check-desktop.sh .github/workflows/ci.yml && git commit -m "chore(ci): unify desktop checks into scripts/check-desktop.sh"`
