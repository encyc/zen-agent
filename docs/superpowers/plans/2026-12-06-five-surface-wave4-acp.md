# Wave 4 Implementation Plan: ACP Protocol Deep Alignment

> **Design Reference**: `docs/superpowers/specs/2026-12-06-five-surface-parity-design.md` (§9)
> **Goal**: Close all ACP v1 capability gaps while preserving the local-tool / OS-sandbox / PermissionGate boundary (no client `fs/*` or `terminal/*` proxying).

## Modules to Create / Update

1. **`zenagent/tools/fs.py`**:
   - Attach `old_text` (or `None` when newly created) and `new_text` to `ToolResultAgent.details` in `_write_file` and `_edit_file` (capped at 256 KB per field so huge files don't waste RAM; `details` is never persisted to JSONL).

2. **`zenagent/cli/acp/mapper.py`**:
   - Add `SANDBOX_CHOICES = ("auto", "on", "off")`.
   - Extend `content_blocks(result)` to emit ACP `{"type": "diff", "path": ..., "oldText": ..., "newText": ...}` when `details` carries `path` + `new_text` (and optional `old_text`).
   - Add `turn_usage(before: Usage, after: Usage) -> dict | None` returning ACP `usage` (`inputTokens`, `outputTokens`, `totalTokens`, plus optional `cachedReadTokens`, `cachedWriteTokens`) only when non-zero (preserving backward-compatible `{"stopReason": ...}` for zero-usage fake streams).

3. **`zenagent/cli/acp/commands.py`** (NEW):
   - Filter session-switching/exit commands (`new`, `clear`, `fork`, `quit`, `exit`) and local-UI-only screens (`hotkeys`, `theme`, `desktop`, `review`) from `available_commands(prepared)`.
   - Include `/skill:<name>` entries from `prepared.runtime.skills`.
   - `handle_slash_prompt(session, text, images)`:
     - Intercept blocked session-switch commands and return guidance pointing to ACP `session/new`, `session/fork`, `session/close`.
     - Expand `/skill:<name> ...` via `build_skill_submission` and submit as normal prompt.
     - Handle `/goal <objective>` and `/goal resume` synchronously inside the active `session/prompt` via `GoalRunner(runtime).run_to_completion()` (`session/cancel` aborts the running agent & goal).
     - Dispatch other shared commands via `prepared.commands.dispatch(...)`, render `CommandResult` to text, emit `agent_message_chunk`, refresh `configOptions`/`currentModeId` if changed, and return `{"stopReason": "end_turn"}`.

4. **`zenagent/cli/acp/elicitation.py`** (NEW):
   - `supports_elicitation(client_capabilities: dict) -> bool`.
   - `build_elicitation_handler(connection, session_id: str) -> AskHandler` mapping `ask` questions to ACP/MCP `elicitation/create` JSON-RPC requests (`enum` for single-select, `array` of `enum` for multi-select with comma-string fallback, `<id>_custom` for free-text supplement). Degrades cleanly to `[]` (dismissed) on decline/cancel/error.

5. **`zenagent/cli/acp/mcp_bridge.py`** (NEW):
   - `parse_acp_mcp_servers(raw) -> tuple[dict[str, McpServerConfig], list[str]]`: supports `stdio` and Streamable `http`; logs warning and skips `sse`.
   - `attach_session_mcp(runtime, raw_servers) -> list[str]`: respects `runtime.profile.mcp` (`--no-mcp`), merges session-scoped servers over global configs (same-name overrides), swaps `runtime.mcp` without mutating global `mcp.json`, cleaned up on `session/close`.

6. **`zenagent/cli/acp/replay.py`** (NEW):
   - `replay_updates(path: Path, cwd: Path) -> list[dict]`: full history projection emitting `user_message_chunk` (text + image), `agent_thought_chunk`, `agent_message_chunk`, and completed/failed `tool_call` + `tool_call_update`.

7. **`zenagent/cli/acp/session.py`**:
   - Accept optional `client_capabilities: dict | None = None`.
   - Install `runtime.ask_handler = build_elicitation_handler(...)` when `supports_elicitation(client_capabilities)`.
   - Subscribe `runtime.subagent_observer` to forward subagent start/tool/finish progress as `tool_call_update` text.
   - Add `emit_available_commands()` and `emit_replay_update(update)`.
   - Add `sandbox` option to `config_options()` / `set_config_option()` (respecting `ZENAGENT_SANDBOX` / `--sandbox` override).
   - Route leading `/` prompts in `prompt()` through `handle_slash_prompt(...)`; compute per-turn `usage` and attach to response when non-zero.
   - Ensure `session/load` with an active goal does NOT auto-run outside `session/prompt`.

8. **`zenagent/cli/acp/agent.py`** & **`zenagent/cli/acp/main.py`**:
   - Save `clientCapabilities` in `_initialize(params)`.
   - Advertise `sessionCapabilities: {"close": {}, "options": {}, "list": {}, "resume": {}, "fork": {}}` and `mcpCapabilities: {"http": True, "sse": False}`.
   - Implement `session/list` (paginated by `cwd`, reusing `SessionManager`), `session/resume` (reopen without replay), and `session/fork` (reusing `fork_saved_session` + opening the forked session).
   - In `session/new`, `session/load`, `session/resume`, `session/fork`: attach `mcpServers` via `attach_session_mcp`, schedule `emit_available_commands` via `loop.call_soon` so the response frame arrives before `available_commands_update`.
   - Update `zen acp --resume` stderr hint in `cli/acp/main.py`.

9. **Tests**:
   - Update `tests/test_acp_agent.py` and `tests/test_acp_cli.py` for newly advertised capabilities and `available_commands_update`.
   - Add `tests/test_wave4_acp_parity.py` covering all 5 Wave 4 tracks end-to-end.

## Verification
- `uv run pytest tests/test_acp* tests/test_wave4_acp_parity.py -q`
- `bash scripts/check.sh`
