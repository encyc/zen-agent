# Built-in Browser (Playwright Right-Panel Integration) Implementation Plan

**Goal:** Show Playwright MCP's headless Chrome live in the desktop right-hand "Browser" panel with human takeover (click, scroll, keyboard + IME, paste, JS dialogs), lazy start, same-port crash recovery, auto-fallback to independent window on failure, and zero changes to agent-visible tools, Tauri Rust shell, Python dependencies, or CSP.

**Architecture:**
- Leaf stdlib-only Python package `zenagent/browser/` (`executable.py`, `ws.py`, `cdp.py`, `profile.py`, `input_map.py`, `host.py`) with zero upward imports.
- `McpManager` gains optional `before_call` / `after_call` callbacks and `restart_server(name, config)` so `zenagent/mcp/` stays acyclic (`test_layering.py`).
- `plugin_wiring.py` probes Chrome before claiming a Playwright MCP server (skipping user-customized `--cdp-endpoint` / `--extension` / `--user-data-dir` / `--storage-state` / `--proxy-server` / non-Chromium `--browser` configs), injects `PLAYWRIGHT_MCP_CDP_ENDPOINT`, and wires `BrowserHost` into `Runtime`.
- `Runtime` handles `--builtin-browser` (via `RuntimeOptions.builtin_browser`), `switch_session` browser cleanup + profile-lock release, and concurrent slot-browser shutdown inside the 3s Tauri stop budget.
- `RpcHost` adds all `browser_*` ops to `SESSION_ADDRESSED_KINDS`, broadcasts `set_pref(builtin_browser)` across all resident slots via `_apply_or_defer`, and uses a standalone `zenagent/cli/rpc/ops_browser.py` dispatcher (keeping `RpcServer` WMC within shape budget). Input ops enqueue onto a bounded per-session async queue and ack immediately so `RpcHost.run()` never stalls on JS dialogs or hung pages.
- Desktop UI adds `'browser'` tab to `WorkPanelTabKind` / `RightPanel`, short-circuits `event.type === "browser"` in `frameRouter.ts` before chat/delta stores, renders JPEG frames via `createImageBitmap` + `<canvas>` (no `blob:` URLs), captures `watchedSession` explicitly for all `browser_*` requests (especially cleanup `browser_unwatch`), handles IME/paste/Esc capture, and adds the `prefs.builtin_browser` toggle in `McpSettings`.

**Tech Stack:** Python 3.11+ (stdlib only, pytest, ruff, mypy), TypeScript / React / Zustand (`node --test`, eslint, style token guards, Playwright e2e), `scripts/check.sh`, `scripts/check-desktop.sh`.

**Spec:** `docs/superpowers/specs/2026-12-07-built-in-browser-design.md`

---

## Global Constraints

- Zero new Python dependencies (`zenagent-py` remains kernel-only); zero Rust changes in `desktop/src-tauri/`; zero CSP changes (`img-src 'self' data:`).
- Zero import cycles; `zenagent/browser/` is a leaf package; `zenagent/mcp/` never imports `browser`, `app`, or `cli` (`tests/test_layering.py`).
- `PROTOCOL_VERSION = 4` backward-compatible; wire types regenerated via `uv run python scripts/gen_rpc_ts.py`.
- Shape / style / i18n gates must stay green (`scripts/check_shape.py`, `lint:tokens/motion/radius/refs/scales`, `i18nKeys.test.ts`, `locale.test.ts`).
- Privacy invariant: frames and keystrokes never enter session JSONL, trace files, logs, or `ZEN_RPC_LOG`.
- Non-desktop entrypoints (TUI, CLI, headless, ACP, third-party RPC without `--builtin-browser`) preserve exact MCP command/env byte-for-byte.

---

### Task 1: Leaf Package `zenagent/browser/` — Discovery, Profile Lock, WebSocket & CDP Client

**Files:**
- Create: `zenagent/browser/__init__.py`
- Create: `zenagent/browser/executable.py`
- Create: `zenagent/browser/profile.py`
- Create: `zenagent/browser/ws.py`
- Create: `zenagent/browser/cdp.py`
- Create: `zenagent/browser/input_map.py`
- Test: `tests/test_browser_core.py`

**Interfaces:**
- `find_browser_executable() -> Path | None`: checks `ZEN_BROWSER_EXECUTABLE` → OS Chrome/Chromium paths → Playwright cache (`chromium-*`, then `chromium_headless_shell-*`, highest version with `INSTALLATION_COMPLETE`).
- `is_playwright_mcp_claimable(config: McpServerConfig) -> bool`: stdio command containing `@playwright/mcp`, `mcp-server-playwright`, or `playwright-mcp`, excluding configs with `PLAYWRIGHT_MCP_CDP_ENDPOINT`, `--cdp-endpoint`, `--extension`, `--user-data-dir`, `--storage-state`, `--proxy-server`, or non-Chromium `--browser`.
- `ProfileLease`: acquires `~/.zenagent/browser/<project_key>/profile` (mode `0700`) via `zenagent.automations.file_lock.try_lock`; falls back to temp dir (deleted on release) with `temp_profile=True` when locked; releases lock on `close()`.
- `CdpWebSocket` (`ws.py`): stdlib RFC6455 async client over `asyncio.open_connection` (text frames, ping/pong, close, fragmented/large frames).
- `CdpClient` (`cdp.py`): JSON-RPC over `CdpWebSocket` supporting browser + session-scoped commands, event subscription (`Target.*`, `Page.screencastFrame`, `Page.javascriptDialogOpening`, `Page.frameNavigated`, etc.), and clean cancellation/shutdown.
- `input_map.py`: maps DOM key/code/modifiers + platform (`darwin` vs others) to CDP `Input.dispatchKeyEvent` payloads including macOS `commands` (`selectAll`, `undo`, `redo`, `moveLeftAndModifySelection`, `moveToBeginningOfLine`, etc.) and `Input.dispatchMouseEvent` / `Input.insertText` builders.

---

### Task 2: `BrowserHost` Orchestrator — Launcher, Screencast, Tab Follower, Input Queue & Takeover

**Files:**
- Create: `zenagent/browser/launcher.py`
- Create: `zenagent/browser/host.py`
- Test: `tests/test_browser_host.py`

**Interfaces:**
- `ChromeProcess` (`launcher.py`): allocates free loopback port, verifies port unused before spawn, spawns headless Chrome (`--headless`, `--remote-debugging-port`, `--user-data-dir`, `--window-size=1280,800`, `--no-first-run`, `--no-default-browser-check`, cleaned `--user-agent`, `--disable-blink-features=AutomationControlled`, macOS `--use-mock-keychain`), verifies `DevToolsActivePort` matches expected port, shuts down via SIGTERM (0.5s grace) → SIGKILL.
- `BrowserHost` (`host.py`):
  - Per-host `asyncio.Lock` serializing `ensure_ready()` (lazy start + crash recovery + port-occupied retry 3×1s + up to 2 port-rotation MCP restarts + auto-fallback removing `PLAYWRIGHT_MCP_CDP_ENDPOINT` & restarting MCP server).
  - `before_call(server, tool, abort)` and `after_call(server, tool, result_text)`: ensures browser ready, waits for takeover release (racing `abort`), parses `Open tabs … (current)` on tool result to sync active tab.
  - Screencast watcher: 2-minute lease (renewed by `browser_watch`), immediate `Page.screencastFrameAck`, latest-frame buffer drained by 10 fps pacer (zero frames when idle/unwatched), 15-minute idle auto-stop releasing Chrome + profile lock.
  - Bounded async input queue + dedicated worker task (coalescing consecutive `move` events) so `enqueue_input/key/text` returns immediately without awaiting CDP.
  - Takeover state, `handle_dialog(accept, text)`, `on_session_switch()`, `close()`.

---

### Task 3: MCP Hooks, Runtime Integration & Layering

**Files:**
- Modify: `zenagent/mcp/manager.py` (`before_call`, `after_call`, `restart_server(name, config)`)
- Modify: `zenagent/app/runtime_types.py` (`RuntimeOptions.builtin_browser`, `RuntimeLike.browser`)
- Modify: `zenagent/app/plugin_wiring.py` (claim Playwright MCP when all 4 conditions hold, wire `BrowserHost` hooks, handle `unavailable` when Chrome missing)
- Modify: `zenagent/app/runtime.py` (`self.browser`, `switch_session` cleanup, `close` browser before MCP)
- Modify: `zenagent/app/slot_registry.py` (concurrent browser pre-close in `close_all` so 4 slots fit in 3s shutdown budget)
- Modify: `zenagent/cli/rpc/cli.py` (`--builtin-browser` flag → `RuntimeOptions.builtin_browser`)
- Test: `tests/test_browser_runtime.py`
- Verify: `tests/test_layering.py` (add `test_browser_is_leaf` ensuring `zenagent/browser/` never imports `app`/`cli`/`mcp`/`agent`).

---

### Task 4: RPC Protocol, `ops_browser.py`, `SESSION_ADDRESSED_KINDS` & Multi-Slot Pref Broadcast

**Files:**
- Create: `zenagent/cli/rpc/ops_browser.py` (`dispatch_browser_op` + browser event bridge)
- Modify: `zenagent/cli/rpc/protocol/_chat.py` (register `browser_watch`, `browser_unwatch`, `browser_input`, `browser_key`, `browser_text`, `browser_takeover`, `browser_dialog` + `browser` event type)
- Modify: `zenagent/cli/rpc/protocol/__init__.py` (re-export request types if needed)
- Modify: `zenagent/cli/rpc/ops_config.py` (add `"builtin_browser": True` to `_BOOL_PREFS`)
- Modify: `zenagent/cli/rpc/host.py` (add `browser_*` to `SESSION_ADDRESSED_KINDS`, broadcast `set_pref(builtin_browser)` across all resident slots via `_apply_or_defer`, concurrent browser teardown in `close()`)
- Modify: `zenagent/cli/rpc/server.py` (wire `dispatch_browser_op`, emit `browser` events via `_send`, clear takeover on `cancel`)
- Modify: `zenagent/cli/rpc/slot.py` (attach browser event listener in `RuntimeSlot.adopt`)
- Modify: `desktop/src/rpc/types.ts`, `desktop/src/rpc/types-events.ts`, regenerate `desktop/src/rpc/wire.gen.ts` via `uv run python scripts/gen_rpc_ts.py`
- Test: `tests/test_browser_rpc.py` (covers wire contract, session addressing, disk-only rejection, multi-slot pref broadcast, no frames/keys in JSONL transcript or `ZEN_RPC_LOG`, non-RPC CLI/TUI parity).

---

### Task 5: Desktop UI — `BrowserPanel`, `frameRouter` Short-Circuit, Settings Toggle & i18n

**Files:**
- Modify: `desktop/src/state/prefs.ts` (`spawnArgs` appends `--builtin-browser`)
- Create: `desktop/src/state/browserStore.ts` (browser status per session, auto-open once per run, user-closed-in-run flag, pending pref apply flag)
- Modify: `desktop/src/state/frameRouter.ts` (explicit short-circuit for `event.type === 'browser'` before `noteAgentEvent` / `deltaCoalescer` / `useChatStore`)
- Modify: `desktop/src/state/stores.ts` (add `'browser'` to `WorkPanelTabKind` and `showTab`)
- Create: `desktop/src/ui/rightbar/browserInput.ts` (pure coordinate mapping, pointer batch coalescer, key classification — unit tested via `node --test`)
- Create: `desktop/src/ui/rightbar/BrowserPanel.tsx` & `BrowserPanel.module.css` (canvas `createImageBitmap` renderer, status bar, takeover banner with 「停止本轮」 & 「交还」, dialog overlay, hidden IME/paste input, capture-phase Esc handler, `watchedSession` explicit tagging + 30s lease heartbeat)
- Modify: `desktop/src/ui/rightbar/RightPanel.tsx` & `desktop/src/ui/icons.tsx` (add `'browser'` to `TOOL_TABS`, lazy-load `BrowserPanel`, globe icon)
- Modify: `desktop/src/ui/pages/McpSettings.tsx` & `desktop/src/ui/pages/McpSettings.module.css` (shared `builtin_browser` toggle near Builtin section; same action shared with BrowserPanel's 「改用独立窗口」)
- Create: `desktop/src/i18n/messages-browser.ts` & wire into `desktop/src/i18n/messages.ts` (EN + ZH keys)
- Modify: `desktop/src/dev/` fake bridge (support `browser_*` ops and scripted `browser` state/frame events)
- Test: `desktop/tests/browserInput.test.ts`, `desktop/tests/browserStore.test.ts`, `desktop/e2e/browser-panel.spec.ts`

---

### Task 6: Documentation & Full Gate Verification

**Files:**
- Modify: `docs/guide/mcp.md` (add 「内置浏览器（桌面端）」 section)
- Modify: `docs/feature-map.md` (add built-in browser row)
- Modify: `CHANGELOG.md` (add Unreleased entry)

**Verification:**
- `bash scripts/check.sh` (sync, ruff, mypy, `check_shape.py`, `gen_rpc_ts.py --check`, `check_worktrees.py`, full pytest)
- `bash scripts/check-desktop.sh --with-e2e` (style token/motion/radius/refs/scales guards, eslint, node unit tests, Vite/TS build, Playwright e2e)
- Verify macOS real-machine smoke notes / check if live Chrome smoke test can run locally.
