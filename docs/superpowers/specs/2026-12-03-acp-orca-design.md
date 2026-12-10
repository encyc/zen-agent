# ZenAgent in Orca — Design

**Status:** approved direction (user: "A+B。本地测试通过了就提pr。保持dsh的对齐度。")
**Date:** 2026-12-03
**Scope:** make ZenAgent a first-class Orca agent at the same depth Orca already
gives `dsh` — terminal launch, native ACP chat, orchestration workers, status
hooks, session history/import — verified in a local Orca dev build, then
proposed upstream to `stablyai/orca` as a PR.

## Intent

Orca (stablyai/orca, Electron + TypeScript) is an agent orchestrator: it lists
agent CLIs, launches them as terminal tabs or native chats, and dispatches
workers from one agent to another. Zed was ZenAgent's fifth surface through
ACP; Orca is the sixth, and unlike Zed it can also *supervise* ZenAgent
(workers, fleets, status rows, session vault).

"接入 Orca" therefore means two things at once:

1. `zen` appears in Orca's agent picker and can be launched — as a TUI in a
   terminal, and as a native chat over the ACP server ZenAgent already ships.
2. Orca can orchestrate it: `orca agent launch --agent zen`,
   `orca orchestration worker-start --agent zen`, status dots, session resume.

## Findings (measured, 2026-12-03)

- Orca's agent registry is hard-coded. No custom-agent setting, no plugin hook
  that registers an agent (`plugin create` templates are theme/editor/panel/
  hook only). The only per-agent knobs are `agentCmdOverrides` and
  `agentDefaultArgs`, both keyed by existing agent ids.
  Terminal surface: `src/shared/agent-launch/catalog/tui-agent-config.ts`.
  Chat surface: `src/main/acp/launch/acp-launch-registry.ts` (`ACP_LAUNCH_SPECS`).
- The installed app cannot be patched: `Info.plist` carries
  `ElectronAsarIntegrity` and the bundle is Developer-ID signed.
- Orca's native chat for `dsh`, `grok`, `opencode`, `cursor`, … is an ACP v1
  client (`src/main/acp/`), with one small per-agent "dialect" and one
  `AcpLaunchSpec`. `GENERIC_ACP_DIALECT = {}` means a dialect may be empty.
- ZenAgent's ACP surface is compatible today. Probed against the local build
  (`/tmp/zen_acp_probe.py`, `/tmp/zen_acp_turn.py`):
  - `initialize` → `protocolVersion: 1`, `agentCapabilities.loadSession: false`,
    `agentInfo: {name: "zen", title: "ZenAgent"}`
  - `session/new` → session id, `modes` plan/ask/auto, `configOptions`
    (`model` with 8 catalog entries, `thinking`, `mode`)
  - `session/prompt` → streamed `agent_message_chunk`, `stopReason: end_turn`
    in 3.8 s; `session/close` clean.
- Orca's main branch is 1.4.214 while the released app is 1.4.274; the PR
  targets main, the dev build runs from the same clone.

## Approaches

| | How | Verdict |
|---|---|---|
| A | Upstream PR to `stablyai/orca`, shaped exactly like the existing `dsh`/`zcode` integrations | durable, survives upgrades — **chosen** |
| B | Local source dev build (`pnpm dev`, own `orca-dev` profile) carrying the same patch | works today, used to verify before the PR — **chosen** |
| C | Terminal-only integration (6 files) | too thin for "dsh parity" — dropped |
| D | Patch the installed `app.asar` | breaks asar integrity hash + signature — rejected |

A+B share one patch: verify in B, ship as A.

## Design

### Orca side — Tier 1 (agent exists, chat works)

New:
- `src/main/zen/zen-acp-launch-spec.ts` — `command: 'zen'`, `args: ['acp']`,
  `GENERIC_ACP_DIALECT`, `modelDiscovery: {kind: 'session'}`,
  `instructions: deliverAppendSystemPromptInstructions` (needs the zen flag
  below, or the extension-file variant), install directories, `minimumVersions`.
- `src/main/acp/__fixtures__/zen-acp-scripted-cli.mjs` + test, following the
  repo's scripted-ACP-fixture convention.

Touched (type-forced):
- `src/shared/agent-launch/catalog/tui-agent.ts` — add `'zen'` to the union.
- `src/shared/agent-launch/catalog/tui-agent-config.ts` — terminal entry:
  `detectCmd: 'zen'`, `launchCmd: 'zen'`, `expectedProcess: 'zen'`,
  `promptInjectionMode: 'stdin-after-start'`, ready signal to be chosen after a
  PTY capture (`render-quiet-after-bracketed-paste` is the default bet for a
  Textual TUI; a `zen-composer-prompt` marker is the fallback if quiet never
  settles).
- `src/shared/agent-launch/catalog/tui-agent-display-names.ts` — `ZenAgent`.
- `src/shared/agent-status/identity/agent-kind.ts` +
  `src/shared/telemetry/schemas/telemetry-property-schemas.ts` — telemetry kind.
- `src/shared/agent-launch/startup/agent-startup-update-prompt.ts`,
  `src/shared/skills/installation/skills-cli-agent-keys.ts` — forced maps.
- `src/shared/agent-launch/permissions/agent-chat-permission-support.ts` —
  `NATIVE_CHAT_AGENTS` + `ACP_CHAT_PERMISSION_MODES` (ask / full-access).
- `src/shared/native-chat/input/commands/native-chat-agent-profiles.ts` — skill
  profile (`/` prefix, reads `.agents/skills` + `.zenagent/skills`).
- `src/main/acp/launch/acp-launch-registry.ts` — register the spec.

### Orca side — Tier 2 (dsh-level parity)

- `src/main/zen/hook-service.ts` + `hook-settings.ts` — write the managed hook
  script and `~/.zenagent/hooks.json` (install / refresh / remove), registered
  in `managed-agent-hook-registry.ts`.
- `src/shared/agent-hook-listener/providers/zen/zen-events.ts` — map zen hook
  payloads to Orca status rows (working / blocked / done, tool name).
- `src/main/zen/zen-transcript-import.ts` + `zen-session-transcript.ts` —
  parse `~/.zenagent/sessions/*.jsonl`; `sessionHistory` for resume.
- `src/main/ai-vault/scanners/zen/*` — vault scanning/search for zen sessions.
- Icons: `AgentIcon.tsx`, `agent-favicon-assets.ts`, catalog entries.

### ZenAgent side

1. **Hooks contract** (`zenagent/hooks.py` + runtime wiring + docs): Claude-Code
   compatible `~/.zenagent/hooks.json` with `SessionStart`, `UserPromptSubmit`,
   `PreToolUse`, `PostToolUse`, `Stop`; command receives the event JSON on stdin,
   inherits the environment, bounded by `timeout`. This is what allows Orca (or
   any harness) to observe a run without reading the TUI.
2. **ACP `session/load`** (resume): map a stored session to a replayable ACP
   session so Orca can reopen a chat with its context, and turn
   `loadSession: false` into `true`.
3. **Instruction channel**: `zen acp --append-system-prompt <file>` (small) so
   the launch spec can carry Orca's dispatch brief exactly like `omp`/`droid`.
   Fallback if we prefer no flag: an `--extension` file that calls
   `api.add_system_prompt(..., section='orca-instructions')` — zero surface
   change, already supported.

### Data flow

```
terminal tab   Orca → PTY → `zen` (Textual)  ← bracketed paste + Enter
                                     └→ hooks.json → managed script → POST /hook/zen
chat tab       Orca → spawn `zen acp` → NDJSON ACP v1 → journal rows
                                     └→ same hooks (status + usage)
worker         orchestration worker-start --agent zen
               → instructions file via --append-system-prompt
               → ask / worker_done over the same MCP-less text protocol
```

## Parity checklist vs `dsh`

| Capability | dsh today | zen Tier 1 | zen Tier 2 |
|---|---|---|---|
| Agent picker entry + icon | yes | yes | icon |
| Terminal launch + prompt injection | yes | yes | — |
| Native ACP chat | yes (`--profile acp`) | yes (`zen acp`) | — |
| Model / thinking / mode pickers | yes | yes (configOptions) | — |
| Permission prompts | yes | yes | — |
| Orchestration workers | yes | yes | — |
| Status hooks | yes | — | yes |
| Session resume (`session/load`) | yes | — | zen feature |
| Transcript import into chat | yes | — | yes |
| AI vault (past sessions) | yes | — | yes |
| CLI update detection | yes | optional | optional |

## Verification plan (local dev build)

1. `pnpm dev` starts; `orca agent installed` lists `zen`; `orca agent list` clean.
2. Terminal: new tab with zen → composer gets the dispatch brief, Enter submits,
   status dot goes working → done.
3. Chat: new chat with zen → model picker lists the same 8 catalog models,
   thinking selector appears for reasoning models, a tool call renders as a
   card, a write asks for permission, Stop cancels the turn.
4. Worker: `orca orchestration worker-start --agent zen --spec "<task>"` returns
   a dispatch; the worker reports `worker_done`; mail round-trips.
5. Resume: close and reopen a zen chat → same session (after `session/load`).
6. Vault: past zen sessions listed and resumable.

## PR plan

- Fork `stablyai/orca`, branch `add-zen-agent`.
- One commit per concern (registry/terminal, ACP spec + fixture, hooks,
  transcript/vault, icons), repo style (`AGENTS.md`: prove by running, tests only
  where a silent regression is costly — the ACP fixture qualifies).
- PR body: what/why, the verification evidence (captures, screenshots), and the
  parity table above.

## Risks

- Orca main (1.4.214) ≠ released app (1.4.274): APIs may shift under us; keep
  the patch small and rebase before opening the PR.
- Textual TUI readiness may need a custom marker; PTY capture decides.
- ACP `session/load` semantics must replay history the way Orca expects
  (`acp-history-replay.ts`); a wrong replay duplicates rows on reopen.
- `zen` is a common binary name; `expectedProcess` must match what the TUI sets
  (`python` vs `zen`) or dispatch reports `no_agent_detected`.

## Progress

### Done (verified in the dev build, Orca branch `add-zen-agent`, commit 8890a8ce)

- **Orca**: TuiAgent registry + terminal config (marker-driven readiness), display
  name, auto-pick order, telemetry kind, skills key, icon table + bundled PNG,
  catalog entry, chat permission modes, `NATIVE_CHAT_AGENTS`, skill profile,
  `zen-acp-launch-spec.ts` (+ instructions through a generated extension),
  ACP launch registration, `--yes` as zen's full-access flag, i18n key.
  `pnpm tc` clean, `pnpm check:changed` 42/42.
- **ZenAgent**: `zenagent/cli/tui/ready_marker.py` (OSC driven through Textual's
  writer thread; raw fd only as fallback), marker on mount and on each turn's
  falling edge, `~/.zenagent/extensions/*.py` auto-load, version 0.18.0.
- **End-to-end**: `orca agent installed` lists ZenAgent; a terminal launch pastes
  a prompt, submits it and renders the turn; a chat launch opens a structured
  ACP session that streams an assistant reply; a dispatched worker wrote its
  file (blocked only on zen's TUI approval dialog, which `--yes` now answers).

### Done in round 1 (hooks)

- **Orca**: `src/main/zen/hook-service.ts` + `hook-settings.ts` write the managed
  script and a generated bridge in `~/.zenagent/extensions/orca-hooks.py`;
  `zen-events.ts` maps Claude-shaped names to row states and reuses Claude's tool
  field reader; `/hook/zen` route, dispatch case, turn boundaries, resume
  extractor, remote (SFTP) install, registry entries. Unit tests for the provider
  and the bridge source. `check:changed` 42/42, commit `0433c8c5`.
- **ZenAgent**: `~/.zenagent/extensions/*.py` loads on every frontend (the
  bootstrap guard skipped the loader when the configured list was empty), loaded
  paths are reported, and the reload note only speaks when something loaded.
  Branch `acp-orca`, commit `8bb2995b`; 3527 tests pass.
- **Verified live**: a terminal run opens a `working` row, names `bash` while the
  tool runs, and ends `done` with the reply in the status store. A dispatched
  worker reads `liveness: live, activity: working` while it runs and settles
  `state: succeeded, activity: idle` (it read `unverifiable` before hooks).

### Remaining

1. **ACP `session/load`** in zen: persist an ACP session id (today a per-process
   uuid) beside its stored transcript, replay history as `session/update` frames,
   and continue the same session; then advertise `loadSession: true`. This is what
   makes an Orca chat reopen with its context.
2. **Transcript import + Session History**: `zen-session-transcript.ts` parsing
   `~/.zenagent/projects/<project>/sessions/*.jsonl`, a vault scanner, and
   `rowAgents: ['zen']` in the launch spec.
3. **PR**: rebase on main, split the commits, add the scripted-ACP fixture and a
   capture for the composer marker, then open the PR with the parity table.

### Notes for the next pass

- Orca main is 1.4.214 while the released app is 1.4.274; rebase before pushing.
- The dev instance runs from `/Users/mac/orca-src` (`pnpm dev`, profile
  `orca-dev`, renderer 15388, CDP 9462); the CLI is `node out/cli/index.js`
  with `ORCA_USER_DATA_PATH=~/Library/Application Support/orca-dev`.
- zen must be on PATH for detection: `~/.local/bin/zen` symlinks the venv entry.
