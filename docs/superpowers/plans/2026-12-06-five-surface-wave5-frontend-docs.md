# Wave 5 Implementation Plan: Frontend Depth Polish (GUI / TUI / REPL) + Final Docs Closure

> **Design Reference**: `docs/superpowers/specs/2026-12-06-five-surface-parity-design.md` (§10)
> **Goal**: Finish the final wave of 5-surface parity: Desktop RPC op wiring, TUI Git Review panel (`/review`), REPL queue/subagent/diff-preview depth, and full documentation refresh (`docs/frontend-matrix.md`, `docs/guide/acp.md`, `docs/guide/commands.md`, `README*.md`).

## Track 1: Desktop GUI RPC Op Wiring (No Visual Redesign)

1. **`desktop/src/state/sessionOpsSlice.ts` + `desktop/src/state/appTypes.ts` + `desktop/src/ui/chat/ChatView.tsx`**:
   - Add `retrySession()` on `sessionOpsSlice` calling `{ type: 'session', op: 'retry' }` (replacing `runCommand('retry', '')` in `ChatView.tsx`).
2. **`desktop/src/state/slashMenu.ts`**:
   - Add optional `args?: string[]` to `SlashCommand` and `SlashEntry`, and support argument-level completion when the user types `/cmd <prefix>` (using `commands[].args` returned by the RPC server).
3. **`desktop/src/state/historyOps.ts`** (NEW — thin RPC client helper module, zero `appStore.ts` bloat):
   - Typed async helpers wrapping the unmounted & Wave 3 RPC ops:
     - `fetchRuns(client, { limit?, source? })` & `fetchRunDetail(client, runId)` (`runs` op)
     - `fetchUsage(client)` (`usage` op)
     - `fetchTools(client)` (`tools` op)
     - `fetchMetrics(client, op: 'current' | 'history', limit?)` (`metrics` op)
     - `fetchRewind(client, op: 'status' | 'branches' | 'clear')` (`rewind` op)
     - `fetchRestoreList(client)` & `applyRestore(client, runId)` (`restore` op)
4. **`desktop/src/ui/pages/RuntimeDiagnostics.tsx`** (NEW — clean read-only + restore-confirm panel using existing Lumen CSS tokens & primitives, mounted in `SettingsPage.tsx` under the `about` / Diagnostics tab so zero new nav chrome or visual redesign is introduced):
   - Displays live `usage` summary, `tools` inventory, `runs` ledger (`list` + click to inspect), `metrics` summary, `rewind` checkpoint/branch status, and `restore` workspace file snapshots with explicit two-step confirm before `apply`.
5. **Desktop Vitest tests** (`desktop/src/state/historyOps.test.ts` + `desktop/src/state/slashMenu.test.ts`):
   - Verify `slashEntries` consumes `commands[].args` for `/cmd <prefix>` completions.
   - Verify `historyOps` calls `runs`, `usage`, `tools`, `metrics`, `rewind`, `restore` with exact wire payloads.

## Track 2: TUI Git Review Panel (Phase 1C)

1. **`zenagent/app/diff_preview.py`** (NEW — shared between TUI `dialogs.py` and REPL `confirm_via_stdin` to eliminate duplication):
   - Extract `preview_diff(tool_name, arguments, *, max_lines=12)` from `zenagent/cli/tui/screens/dialogs.py` (re-exporting it in `dialogs.py` for backward compatibility).
2. **`zenagent/cli/tui/screens/git_review.py`** (NEW — standalone Textual `ModalScreen` keeping `app.py` slim):
   - Reuses `zenagent/app/git_review.py` (`changes`, `diff`, `log`, `show`, `stage`, `unstage`, `discard`, `commit`) via `asyncio.to_thread`.
   - Lists staged / unstaged / untracked files, shows unified diff preview, supports `s` (stage), `u` (unstage), `x` (discard with two-press confirmation), `c` (commit with message input), `l` (toggle recent commit log & `show`).
3. **`zenagent/app/commands.py` + `zenagent/cli/tui/app_parts/commands.py` + `zenagent/cli/tui/app_parts/screens.py` + `zenagent/cli/render.py` + `zenagent/i18n/{en,zh}.py`**:
   - Register `/review` command returning `CommandResult(screen="git-review")`.
   - Map `"git-review": "open_git_review"` in `CommandsMixin.SCREEN_OPENERS` and implement `open_git_review` in `ScreensMixin`.
   - Render text summary for `"git-review"` in `render_command_result` (REPL fallback showing git changes summary).
   - Update `docs/guide/commands.md`, `README.md`, `README.zh-CN.md` (59 commands).

## Track 3: REPL Deep Experience

1. **`zenagent/cli/repl.py`**:
   - Add `/followup <text>` (calls `chat.follow_up(text)`) and `/queue [list|promote <id>|drop <id>|clear|interrupt <id>]` handling directly in REPL's command router (and register `/followup` + `/queue` or handle cleanly in REPL). Wait: to keep `test_docs_commands.py` happy and keep `/followup` & `/queue` discoverable in REPL help, let's handle `/followup` and `/queue` in REPL's local command dispatcher AND add `/jobs logs <id>` support to print subagent transcript from `SubagentStore`!
   - Subscribe `runtime.subagent_observer` in `repl.py` to print concise dim status lines (`[subagent <name> started]`, `[subagent <name> done: <status>]`) without clobbering the main stream.
   - In `confirm_via_stdin`, call `preview_diff(tool_name, arguments, max_lines=12)` from `zenagent.app.diff_preview` and print colored unified diff lines before the `[y/a/n]` prompt for `write_file` / `edit_file`.

## Track 4: Final Documentation Closure & Full Verification

1. **Refresh `docs/frontend-matrix.md`**:
   - Upgrade to a 5-column matrix (`RPC / Desktop GUI`, `CLI / TUI`, `REPL`, `Headless`, `ACP`) dated `2026-12-06` reflecting all 5 Waves with exact symbols.
2. **Refresh `docs/guide/acp.md`**:
   - Document all Wave 1 + Wave 4 ACP capabilities (`session/load`, `session/list`, `session/resume`, `session/fork`, `configOptions` including `sandbox`, slash commands + `/skill:<name>` + single-turn `/goal`, `elicitation/create`, `diff` blocks, `usage`, `mcpServers`, subagent progress, and local-tool boundary).
3. **Tests**:
   - Add `tests/test_wave5_parity.py` covering `diff_preview`, TUI `GitReviewScreen` + `/review` command, REPL `/followup`, `/queue`, `/jobs logs`, `subagent_observer`, and `confirm_via_stdin` diff preview.
4. **Full CI Gates**:
   - `bash scripts/check.sh`
   - `bash scripts/check-desktop.sh`
   - `uv run python scripts/check_i18n.py`
