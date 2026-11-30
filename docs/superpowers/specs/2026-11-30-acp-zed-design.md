# ZenAgent ACP Surface (Zed) — Design

**Status:** approved direction (user: "目标客户端是 Zed")
**Date:** 2026-11-30
**Scope:** P0 — a working `zen acp` surface that Zed can spawn, prompt, stream,
approve tools through, and cancel. No session load/replay, no client fs/terminal
routing, no client-provided MCP servers yet.

## Intent

ZenAgent already has one runtime and four surfaces (TUI, REPL, headless, JSONL
RPC). The desktop app is another client of the same runtime. ACP adds a fifth
surface for code editors: Zed spawns `zen acp`, speaks JSON-RPC 2.0 over stdio,
and drives the same `Runtime` / `ChatController` / `PermissionBroker` objects.

The goal is not to replace the RPC protocol. The RPC surface keeps the
host-level features ACP does not model (projects, automations, secrets, plugins,
runs, terminals, multi-session management). ACP only covers the editor contract:
one session, prompt turns, streamed updates, permission requests, cancel.

## Goals

- `zen acp` starts a JSON-RPC over stdio server; stdout carries protocol frames
  only, everything else goes to stderr.
- Zed can `initialize`, `session/new`, `session/prompt`, see streamed assistant
  text/thinking and tool-call updates, answer `session/request_permission`, and
  `session/cancel`.
- `session/set_mode` switches plan/ask/auto and emits `current_mode_update`.
- `session/close` aborts and releases the runtime.
- Multiple concurrent ACP sessions work: one `RuntimeSlot` (actually one
  `PreparedFrontend`) per session, created lazily on `session/new`.
- The core `zenagent/agent/` and `zenagent/app/` layers never import ACP.

## Non-goals (P1+)

- `session/load` history replay, `session/list`, `session/resume`,
  `session/fork`.
- Client-provided MCP servers (`session/new.mcpServers`); host MCP discovery
  stays in charge for now.
- `fs/read_text_file`, `fs/write_text_file`, `terminal/*` routing; tools act
  locally. ACP treats these as optional capabilities.
- `elicitation/create` (the `ask` tool), subagent sessions, slash-command
  advertising, usage updates, diff content blocks.
- Rewriting the JSONL RPC protocol or migrating the desktop shell.

## Architecture

```
zenagent/acp/                 # protocol + transport, stdlib only, no app imports
  jsonrpc.py                  # envelope helpers, RpcError, error codes
  connection.py               # NDJSON read loop, request dispatch, agent→client
                              # requests, pending-response futures

zenagent/cli/acp/             # adapter layer (may import app/agent)
  main.py                     # `zen acp` argparse + stdio isolation + run loop
  agent.py                    # AcpAgent: initialize/session/new/prompt/cancel/close
  session.py                  # AcpSession: PreparedFrontend + prompt queue +
                              # event projection + cancel barrier
  mapper.py                   # pure AgentEvent → ACP session/update helpers
  permissions.py              # PermissionBroker callback → session/request_permission
```

The adapter creates a `PreparedFrontend` through the existing
`app/bootstrap.prepare()` so broker, runtime, chat controller, commands, MCP,
skills and extensions are assembled exactly like every other frontend.

## Key decisions

1. **One runtime per ACP session.** `Runtime` is single-session
   (`SessionManager.current`), so concurrent ACP sessions need one prepared
   runtime each. This matches the product rule "one session, one agent".
2. **No client capability routing in P0.** We advertise only what we implement:
   `loadSession: false`, `promptCapabilities.image: true`, empty auth methods.
   Tools keep acting locally; ACP clients still render tool calls and
   permissions.
3. **Permissions use the existing broker.** `PermissionBroker` gains a
   `current_tool_call` attribute set around the confirm callback, because
   `session/request_permission` must carry the same `toolCallId` that was
   already announced in `tool_call`.
4. **stdout isolation mirrors the RPC surface.** Capture the real stdout for the
   transport, replace `sys.stdout` with stderr, and write frames with a lock.
5. **ACP v1 stable only.** No v2 preview fields. Extensions, if needed later,
   go in `_meta` or `_`-prefixed methods.
6. **Prompt turns are serialized per session** with an `asyncio.Lock`; a second
   prompt waits. `session/cancel` aborts the active turn and makes a queued
   prompt return `cancelled` without starting.

## P0 protocol surface

Agent side:

- `initialize` → `protocolVersion: 1`, `agentCapabilities.loadSession: false`,
  `promptCapabilities.image: true`, `agentInfo`, `authMethods: []`.
- `authenticate` → `{}` (no methods advertised).
- `session/new` → `{sessionId, modes}` where modes are `plan`/`ask`/`auto`.
- `session/prompt` → `{stopReason}` after the turn; streams
  `agent_message_chunk`, `agent_thought_chunk`, `tool_call`,
  `tool_call_update`, `plan`.
- `session/set_mode` → `{}` and a `current_mode_update` notification.
- `session/close` → `{}`.
- `session/cancel` notification → abort; the pending prompt returns
  `stopReason: "cancelled"`.

Client side (requests from ZenAgent):

- `session/request_permission` with `allow_once` / `allow_always` /
  `reject_once` options, absolute `locations`, and a tool-call update.

## Error handling

- JSON parse error → `-32700`, request kept alive.
- Unknown method → `-32601`.
- Invalid params (missing session, relative cwd, unknown mode) → `-32602`.
- Connection closed while a permission request is pending → the confirm returns
  `deny`; a running prompt still settles through `agent_end`.
- Exceptions inside a request become `-32603` with a short message; the
  traceback stays on stderr.

## Verification

- Unit: transport framing/correlation, mapper table, permission mapping,
  session prompt/cancel/tool flow.
- Integration: spawn `zen acp`, initialize + session/new + close over real
  pipes; assert the first stdout frame is a JSON-RPC response and stderr does
  not leak into stdout.
- Gate: `bash scripts/check.sh` (ruff, mypy, architecture budget, full pytest).
- Manual (user): Zed `agent_servers` entry `command = zen`, `args = ["acp"]`.
