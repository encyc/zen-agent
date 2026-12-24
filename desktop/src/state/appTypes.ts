/** The app store's public shape and the hooks its slices receive.
 *
 * Extracted from `appStore.ts` (that file may only shrink under the
 * architecture budget). The type lives here rather than beside the store so a
 * slice can name the full state without importing the store back — the same
 * no-cycle rule `frameRouter.ts` and `viewSwitch.ts` follow. */

import type { RpcClient } from '../rpc/client.ts'
import type {
  ErrorFrame,
  LimitsResult,
  Mode,
  ProviderModelInput,
  ProvidersFetchModelsResult,
} from '../rpc/types.ts'
import type { StartFailure } from './startFailure.ts'
import type { SwitchHooks, Switching } from './viewSwitch.ts'

export type ConnectionState = 'idle' | 'starting' | 'ready' | 'exited'

export type ExportFormat = 'md' | 'html'

export type McpLayer = 'global' | 'project'

export interface McpServerInput {
  name: string
  transport: 'stdio' | 'http'
  command?: string
  url?: string
  env?: Record<string, string>
  headers?: Record<string, string>
  layer: McpLayer
}

export interface RouterSaveInput {
  enabled: boolean
  fast: string
  balanced: string
  strong: string
}

export interface ProviderSaveInput {
  kind: 'builtin' | 'custom'
  provider_id?: string
  name?: string
  base_url: string
  adapter?: string
  api_key?: string
  clear_api_key?: boolean
  models: ProviderModelInput[]
}

export interface FetchProviderModelsInput {
  base_url: string
  adapter?: string
  provider_id?: string
  api_key?: string
}

export interface AppState {
  connection: ConnectionState
  /** The project the resident host is serving (from hello / project ops). */
  project: string | null
  /** Set while a project switch is replacing the runtime (or a session bind
   * is preparing one, `kind: 'session'`); the shell stays mounted so the
   * switch reads as a content swap, not a reload. */
  switching: Switching | null
  exitCode: number | null
  stderrTail: string[]
  startFailure: StartFailure | null
  pid: number | null
  busy: boolean
  connect(bin?: string, cwd?: string, args?: string[]): Promise<void>
  disconnect(): Promise<void>
  client(): RpcClient
  refreshStatus(): Promise<void>
  refreshSessions(options?: { adopt?: boolean }): Promise<void>
  refreshArchivedSessions(): Promise<void>
  refreshCatalog(): Promise<void>
  refreshSecrets(): Promise<void>
  saveSecret(name: string, value: string): Promise<Record<string, unknown>>
  clearSecret(name: string): Promise<Record<string, unknown>>
  testSecret(scope: 'model' | 'search', target: string): Promise<Record<string, unknown>>
  refreshProviders(): Promise<void>
  saveProvider(input: ProviderSaveInput): Promise<Record<string, unknown>>
  refreshRouter(): Promise<void>
  saveRouter(input: RouterSaveInput): Promise<Record<string, unknown>>
  deleteProvider(providerId: string): Promise<Record<string, unknown>>
  resetProvider(providerId: string, clearKey?: boolean): Promise<Record<string, unknown>>
  fetchProviderModels(input: FetchProviderModelsInput): Promise<ProvidersFetchModelsResult | Record<string, unknown>>
  refreshSkills(): Promise<void>
  fetchLimits(): Promise<LimitsResult | ErrorFrame>
  setLimit(key: string, value: number | string | null): Promise<LimitsResult | ErrorFrame>
  resetLimit(key: string): Promise<LimitsResult | ErrorFrame>
  readSkill(name: string): Promise<Record<string, unknown>>
  rescanSkills(): Promise<Record<string, unknown>>
  toggleSkill(name: string, enabled: boolean): Promise<Record<string, unknown>>
  refreshMcp(): Promise<void>
  setBuiltinMcp(id: string, enabled: boolean): Promise<Record<string, unknown>>
  addMcpServer(input: McpServerInput): Promise<Record<string, unknown>>
  removeMcpServer(name: string, layer: McpLayer): Promise<Record<string, unknown>>
  setMcpEnabled(name: string, enabled: boolean): Promise<Record<string, unknown>>
  moveMcpServer(name: string, layer: McpLayer): Promise<Record<string, unknown>>
  testMcpServer(name: string): Promise<Record<string, unknown>>
  relocateProject(from: string, to: string): Promise<Record<string, unknown>>
  /** Delete a project: leave it when it is on screen, close its runtimes and
   * move its transcripts to the trash on the host, then forget the rail
   * entries under it. `path` is the rail entry, `root` the canonical project
   * root its sessions live under. Resolves false when nothing was deleted. */
  deleteProject(path: string, root: string): Promise<boolean>
  /** Switch the runtime to another project: a `target` path resumes it on
   * spawn, `null` starts fresh, the default lands on the newest real
   * conversation. `opts.replayPrefs: false` skips the settings replay (an
   * automation round owns the slot's settings). Returns the reply frame —
   * `null` on a no-op, an `error` frame on a refusal. */
  openProject(path: string, target?: string | null, opts?: { replayPrefs?: boolean }): Promise<Record<string, unknown> | null>
  refreshTranscript(): Promise<boolean>
  loadOlderTranscript(): Promise<boolean>
  submit(): Promise<void>
  steer(text: string): Promise<void>
  /** Extend the running turn: the kernel answers this when it would stop. */
  followUp(text: string): Promise<void>
  cancel(): Promise<void>
  approve(requestId: string, decision: 'allow' | 'always' | 'deny'): Promise<void>
  resolveAsk(requestId: string, answers: (string[] | null)[]): Promise<void>
  runCommand(name: string, argument: string): Promise<void>
  setModel(modelId: string): Promise<void>
  setMode(mode: Mode): Promise<void>
  setThinking(level: string): Promise<void>
  newSession(): Promise<void>
  retrySession(): Promise<void>
  forkSession(path?: string): Promise<void>
  openSession(path: string): Promise<void>
  deleteSession(path: string): Promise<void>
  archiveSession(path: string, archived: boolean): Promise<void>
  renameSession(path: string, title: string): Promise<void>
  togglePin(path: string, pinned: boolean): Promise<void>
  importSession(path: string): Promise<boolean>
  exportSession(format: ExportFormat): Promise<string | null>
  promotePending(id: number, to?: 'steer' | 'continue'): Promise<void>
  dropPending(id: number): Promise<void>
  dequeuePending(pendingId?: number): Promise<void>
  interruptPending(pendingId: number): Promise<void>
  clearPending(): Promise<void>
  clearContinuations(): Promise<void>
  clearTodos(): Promise<void>
}

/** The switch helpers' view of this store; the store keeps the state,
 * viewSwitch the sequencing (see the module docstring there). */
export function appHooks(
  get: () => AppState,
  set: (partial: Partial<AppState>) => void,
): SwitchHooks {
  return { get, set: (partial) => set(partial) }
}
