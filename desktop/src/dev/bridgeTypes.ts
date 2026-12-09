/** Shared types for the scripted dev/e2e bridge: the state specs mutate through
 * `window.__ZEN_E2E__`, and the context the domain handlers (`bridge-*.ts`)
 * read and mutate through. Kept out of `bridge.ts` so the domain modules can
 * import them without a runtime cycle. */

import type { PluginMockState } from './pluginsMock.ts'
import type { AutomationMockState } from './bridge-automations.ts'
import type { TranscriptMockState } from './transcriptMock.ts'

export type Lane = 'queue' | 'steer'

export interface PendingItemMock {
  id: number
  lane: Lane
  text: string
  images: number
  created_at: number
}

export interface MemoryEntryMock {
  id: string
  title: string
  body: string
  created: string
  updated: string
  source: string
}

export interface BridgeState extends PluginMockState, AutomationMockState, TranscriptMockState {
  running: boolean
  continuing?: number
  pending: PendingItemMock[]
  calls: Record<string, unknown>[]
  starts: { cwd?: string | null; pid?: number; args?: string[] }[]
  dialogSelection: string | string[] | null
  title: string
  failExport?: boolean
  noCurrent?: boolean
  projectSessions?: number
  transcript?: Record<string, unknown>[]
  /** The ledger skeleton the transcript answer carries (runs/retries/branches). */
  trace?: Record<string, unknown>
  subagents?: Record<string, unknown>[]
  /** Background jobs the overview lists (identity + state, never output). */
  jobs?: Record<string, unknown>[]
  /** Per-job captured output, answered by the `job_output` op. */
  jobOutputs?: Record<string, string>
  subagentTranscripts?: Record<string, unknown[]>
  todos?: Record<string, unknown>[]
  tools?: { name: string; description: string; approval: string }[]
  thinking?: string | null
  models?: Record<string, unknown>[]
  secretsStored?: string[]
  prefs?: Record<string, unknown>
  browserState?: Record<string, unknown>
  secretsModel?: Record<string, unknown>[]
  secretsSearch?: Record<string, unknown>[]
  secretTests?: Record<string, { connected: boolean; message: string }>
  skills?: Record<string, unknown>[]
  skillsDisabled?: string[]
  /** Knob values served for `limits get`, keyed by `table.name`; absent → default. */
  limitValues?: Record<string, number | string | null>
  /** Keys the fake considers written to the file (drives the "explicit" chip). */
  limitExplicit?: string[]
  /** How many times the shell asked the (faked) window plugin to show it. */
  showCalls?: number
  /** When set, `limits set` answers this error (hand-mangled file, bad value). */
  limitSetError?: string
  skillBodies?: Record<string, string>
  mcpServers?: Record<string, unknown>[]
  mcpProblem?: string
  mcpTests?: Record<string, { connected: boolean; tools?: string[]; message?: string }>
  sessionProjects?: string[]
  /** Project roots the fake stopped serving: a real delete trashes their rows. */
  deletedProjects?: string[]
  /** When set, a project open/switch answers this error instead. */
  switchError?: string
  /** Replaces the whole `sessions` answer (screenshot and demo fixtures); the
   * default two project sessions stand in when absent. */
  sessionRows?: Record<string, unknown>[]
  relocations?: { from: string; to: string }[]
  relocateError?: string
  /** The project the fake host is serving; set by `rpc_start` and project ops. */
  activeRoot?: string
  /** Project ops the shell sent (the resident-host switch path). */
  projectOps?: { op: string; root: string; resume?: string; background?: boolean }[]
  /** Transcript per project root; falls back to `transcript`. */
  transcripts?: Record<string, Record<string, unknown>[]>
  /** Milliseconds transcript answers wait, so cache-then-revalidate is observable. */
  transcriptDelayMs?: number
  /** Transcript requests for this root never resolve (only the cache can paint). */
  hangTranscriptFrom?: string
  fsEntries?: Record<string, Record<string, unknown>[]>
  fsIndex?: { path: string; kind: 'dir' | 'file' }[]
  fsFiles?: Record<string, Record<string, unknown>>
  memory?: MemoryEntryMock[]
  /** Per-project memory switch, keyed by project root (dev bridge only). */
  memorySwitch?: Record<string, boolean>
  worktrees?: Record<string, unknown>
  /** Replaces the whole `git_changes` payload; a three-group default stands in. */
  gitChanges?: Record<string, unknown>
  /** Per-worktree `git_changes` overrides, keyed by the requested path. */
  gitChangesByWorktree?: Record<string, Record<string, unknown>>
  /** Replaces the single `git_diff` payload served for any path. */
  gitDiff?: Record<string, unknown>
  /** Replaces the `git_log` commits (a three-commit default with one merge). */
  gitLog?: Record<string, unknown>[]
  /** Replaces the `git_show` payload served for any commit. */
  gitShow?: Record<string, unknown>
  statusSession?: string
  /** The session the project's slot is on at boot (the `--resume` default is
   * `/sessions/a.jsonl`); fixtures with custom `sessionRows` must name the
   * same session here, or the boot transcript adopts a row the list lacks. */
  heldSession?: string
  /** The runtime mode the fake status answers with (default zen). */
  statusMode?: string
  /** System notifications the fake webview was asked to show. */
  notifications?: { title: string; body: string; at: number }[]
  /** The last run failure the fake status reports (drives the inline row). */
  lastError?: string
  /** Milliseconds `rpc_start` stays in flight, so a spec can watch a project
   * switch happen (the shell must never fall back to the boot screen). */
  switchDelayMs?: number
  /** When set, `rpc_start` never resolves: the shell stays before the ready
   * tree, whose boot fail-safe must still reveal the hidden window. */
  startHangs?: boolean
  /** `get_initial_state` flags; absent → updates enabled and self-updatable. */
  updatesDisabled?: boolean
  selfUpdatable?: boolean
}

/** What a domain handler mutates beyond `state`: the fake host's live slots.
 * The status answer reads `currentMode`, the session list and transcript
 * answers read `currentSessionPath`/`slotSessions`, and resume/project/
 * `rpc_start` write them — one object so the handlers stay plain functions. */
export interface BridgeContext {
  readonly state: BridgeState
  currentMode: string
  currentSessionPath: string
  /** Resolved project root → the session its resident slot is on. A warm slot
   * ignores `resume`, exactly like `RpcHost._ensure`. */
  readonly slotSessions: Map<string, string>
}

export type BridgeHandler = (
  ctx: BridgeContext,
  payload: Record<string, unknown>,
) => Record<string, unknown> | Promise<Record<string, unknown>>

declare global {
  interface Window {
    /** What `isTauri()` reads; the boot reveal is Tauri-only. */
    isTauri?: boolean
    /** The IPC surface `invoke`/`listen` call; the real shell or this mock. */
    __TAURI_INTERNALS__?: unknown
    __ZEN_E2E__: BridgeState
    __ZEN_E2E_EMIT__(event: string, payload: unknown): void
  }
}
