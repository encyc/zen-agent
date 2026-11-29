/** Orchestrator: owns the RpcClient, wires server frames into the stores, and
 * exposes every user action (prompt/steer/cancel/approve/session ops/menus).
 * The prompt/steer split mirrors the TUI composer: Enter while busy steers,
 * and Esc cancels. */

import { startFailureOf, type StartFailure } from './startFailure.ts'
import { create } from 'zustand'
import { homeDir } from '@tauri-apps/api/path'
import { TRANSCRIPT_PAGE_SIZE, olderPageCursor } from './transcriptWindow.ts'
import { RpcClient } from '../rpc/client.ts'
import type {
  CompactionRecord,
  ErrorFrame,
  LimitsResult,
  BuiltinMcpRow,
  McpServerRow,
  Mode,
  SecretProviderRow,
  SessionSummary,
  SkillRow,
  StatusResult,
} from '../rpc/types.ts'
import {
  useApprovalStore,
  useArchivedStore,
  useAskStore,
  useCatalogStore,
  useComposerStore,
  useMcpStore,
  useNoticeStore,
  useProjectStore,
  useSecretsStore,
  useSessionStore,
  useSettingsStore,
  useSkillsStore,
  useStatusStore,
  useWorkPanelStore,
} from './stores.ts'
import { useChatStore } from './chatStore.ts'
import { nextDraft } from './pending.ts'
import { latestSessionForProject } from './latestSession.ts'
import { savePref, spawnArgs } from './prefs.ts'
import { PaneCache } from './projectPanes.ts'
import { restorePrefs } from './prefsReplay.ts'
import {
  ensureFrameWiring,
  getPaneSink,
  handleResultFrame,
  recordUsageBaseline,
  showFrameError,
  type FrameHandling,
} from './frameRouter.ts'
import { frameBelongsTo, frameSessionBelongsTo } from '../rpc/frames.ts'
import { reportRefreshFailure } from './refresh.ts'
import { applyStatus } from './statusSnapshot.ts'
import {
  bindSession,
  resumeInto,
  sendForView,
  showActionError,
  viewSession,
  type SwitchHooks,
  type Switching,
} from './viewSwitch.ts'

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

const LAST_CWD_KEY = 'zen.last.cwd'

/** The switch helpers' view of this store; appStore keeps the state, viewSwitch
 * the sequencing (see the module docstring there). */
function appHooks(get: () => AppState, set: (partial: Partial<AppState>) => void): SwitchHooks {
  return { get, set: (partial) => set(partial) }
}

/** A refused bind puts the composer back exactly as it was: text ahead of
 * anything typed since, image paths reattached. */
function putDraftBack(text: string, imagePaths: string[]): void {
  const composer = useComposerStore.getState()
  composer.setDraft(composer.draft === '' ? text : `${text}\n${composer.draft}`)
  composer.addImages(imagePaths)
}

/** First-launch host: the user's home folder, so the chat shell can start
 * without a project picker. `undefined` falls through to zen's own cwd. */
export async function defaultProjectCwd(): Promise<string | undefined> {
  try {
    const home = await homeDir()
    return home === '' ? undefined : home
  } catch {
    return undefined
  }
}

export function lastProjectCwd(): string {
  try {
    return localStorage.getItem(LAST_CWD_KEY) ?? ''
  } catch {
    return ''
  }
}

/** Drop a remembered cwd that no longer exists on disk (the shell reports
 * the drop via `StartReport.cwdDropped`). */
export function forgetLastProjectCwd(): void {
  try {
    localStorage.removeItem(LAST_CWD_KEY)
  } catch {
    // ignore
  }
}

interface AppState {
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
  testMcpServer(name: string): Promise<Record<string, unknown>>
  relocateProject(from: string, to: string): Promise<Record<string, unknown>>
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
  forkSession(): Promise<void>
  openSession(path: string): Promise<void>
  deleteSession(path: string): Promise<void>
  archiveSession(path: string, archived: boolean): Promise<void>
  renameSession(title: string): Promise<void>
  togglePin(pinned: boolean): Promise<void>
  importSession(path: string): Promise<boolean>
  exportSession(format: ExportFormat): Promise<string | null>
  promotePending(id: number): Promise<void>
  dequeuePending(pendingId?: number): Promise<void>
  interruptPending(pendingId: number): Promise<void>
  clearPending(): Promise<void>
  clearContinuations(): Promise<void>
  clearTodos(): Promise<void>
  compactNow(): Promise<void>
  undoLast(): Promise<void>
}

let client: RpcClient | null = null
let pollTimer: ReturnType<typeof setInterval> | null = null
let statusInFlight = false
/** One older-page fetch at a time: the scroll handler can fire repeatedly. */
let olderInFlight = false
/** Frame listeners register once per process: connect() may run again after
 * an exit, and stacked handlers would duplicate every node in the chat. */
let wired = false
/** Transcript panes kept across project switches (pi-desktop's retained
 * panes; three covers the usual back-and-forth). */
const paneCache = new PaneCache()

interface BootOptions {
  bin?: string
  cwd?: string
  args?: string[]
  /** The session the new child opens with (`--resume`). Its transcript is
   * already loaded at the handshake, so the switch never paints a blank
   * conversation first. */
  resume?: string
  /** A switch must not leave the previous project's transcript on screen if it fails to load. */
  fromSwitch: boolean
}

/** The one boot sequence both connect and openProject ride: start the child,
 * pin its pid, handshake, remember the project, load the transcript and
 * replay the person's saved choices. Callers own the connection state. */
async function bootChild(
  set: (partial: Partial<AppState>) => void,
  get: () => AppState,
  opts: BootOptions,
): Promise<void> {
  const rpc = get().client()
  // `--mode ask` keeps old released zen binaries happy and is the safe
  // default; the user's own mode is replayed from prefs (see restorePrefs).
  const { pid, cwdDropped } = await rpc.start({
    bin: opts.bin,
    cwd: opts.cwd,
    args: opts.args,
  })
  set({ pid })
  // The shell dropped a stale remembered cwd: forget it, or every future
  // boot would drop it again and the app would never restore the project.
  if (cwdDropped) forgetLastProjectCwd()
  const active = await rpc.handshake()
  if (active !== '') set({ project: active })
  const root = active !== '' ? active : cwdDropped ? '' : opts.cwd ?? ''
  try {
    if (root !== '') localStorage.setItem(LAST_CWD_KEY, root)
  } catch {
    // ignore
  }
  if (root !== '') useProjectStore.getState().addProject(root)
  // The boot reads are independent requests, id-correlated on the wire: run
  // them together so the first paint waits for the slowest, not the sum.
  // A resumed child already carries the target session, so the global list
  // only feeds the sidebar and must not gate the swap.
  const resumed = opts.resume
  // Pin the target session before the snapshot: live frames are filtered by
  // session, so a resumed child's first deltas must not be mistaken for a
  // background session's.
  if (resumed !== undefined) useSessionStore.getState().setCurrent(resumed)
  const [loaded] = await Promise.all([
    get().refreshTranscript(),
    restorePrefs(get),
    resumed === undefined ? get().refreshSessions() : Promise.resolve(),
  ])
  if (resumed !== undefined) void get().refreshSessions()
  // A resume the child refused (the file vanished between list and click)
  // falls back to a fresh session: never leave the previous project's
  // transcript on screen in that case.
  const fellBack =
    resumed !== undefined && useStatusStore.getState().status?.session !== resumed
  if ((!loaded || fellBack) && opts.fromSwitch) useChatStore.getState().reset()
}

/** Test seam: drop the client singleton so a new bridge (and fresh wiring)
 * is picked up by the next `client()` call. */
export function _resetClientForTests(): void {
  client = null
}

export const useAppStore = create<AppState>((set, get) => ({
  connection: 'idle',
  project: null,
  switching: null,
  exitCode: null,
  stderrTail: [],
  startFailure: null,
  pid: null,
  busy: false,

  client() {
    if (client === null) client = new RpcClient()
    return client
  },

  async connect(bin, cwd, args) {
    const rpc = get().client()
    set({
      connection: 'starting',
      switching: null,
      project: null,
      exitCode: null,
      stderrTail: [],
      startFailure: null,
    })
    useChatStore.getState().reset()
    useApprovalStore.getState().clear()
    useAskStore.getState().clear()

    ensureFrameWiring(rpc, { set, get } as FrameHandling)
    if (!wired) {
      wired = true
      rpc.onStderr((line) => {
        set((state) => ({ stderrTail: [...state.stderrTail.slice(-49), line] }))
      })
      rpc.onExit((code, pid) => {
        // Restarting at another project stops the old child, whose delayed
        // exit event must not end the replacement process the store tracks.
        const current = get().pid
        if (pid !== undefined && current !== null && pid !== current) return
        if (pollTimer !== null) {
          clearInterval(pollTimer)
          pollTimer = null
        }
        useChatStore.getState().finalize()
        getPaneSink()?.sessionEnded()
        set({ connection: 'exited', exitCode: code, busy: false, switching: null })
      })
    }

    try {
      await bootChild(set, get, { bin, cwd, args: args ?? spawnArgs(), fromSwitch: false })
      set({ connection: 'ready' })
      await get().refreshCatalog()
      pollTimer = setInterval(() => {
        // A switch owns the wire while it runs; polling it would race the
        // replacement's own refresh with stale answers.
        if (get().switching === null) void get().refreshStatus()
      }, 2000)
    } catch (error) {
      const failure = startFailureOf(error)
      set({ connection: 'exited', exitCode: null, startFailure: failure })
      set((state) => ({
        stderrTail: [
          ...state.stderrTail,
          failure === null ? String(error) : `failed to start ${failure.bin} rpc: ${failure.osError}`,
        ],
      }))
    }
  },

  async disconnect() {
    if (pollTimer !== null) {
      clearInterval(pollTimer)
      pollTimer = null
    }
    await get().client().stop()
    set({ connection: 'exited', busy: false })
  },

  refreshStatus() {
    if (statusInFlight) return Promise.resolve()
    // A view no slot holds is a static disk snapshot: a status request would
    // answer the project's active slot (someone else's run), so it never
    // leaves. The next transcript refresh re-reads `resident`.
    if (!useSessionStore.getState().resident) return Promise.resolve()
    statusInFlight = true
    return get()
      .client()
      .send<StatusResult>({ type: 'status' })
      .then((status) => {
        if (status.type === 'result' && status.ok) {
          // A stale answer from before a session switch must not land.
          if (!applyStatus(status)) return
          set({ busy: Boolean(status.running) })
          recordUsageBaseline(status.session ?? '', status.usage)
        }
      })
      .catch((error) => reportRefreshFailure('status', error))
      .finally(() => {
        statusInFlight = false
      })
  },

  refreshSessions(options?: { adopt?: boolean }) {
    // pi lists every project at once; the sidebar sections do the grouping.
    return get()
      .client()
      .send({ type: 'session', op: 'list', scope: 'all' })
      .then((frame) => {
        if (frame.type === 'result' && frame.ok) {
          const sessions = (frame.sessions ?? []) as { path: string; current: boolean }[]
          useSessionStore.getState().setSessions(sessions as never)
          // The view is the client's own: a periodic listing must not yank it
          // back to the slot's current session. Follow the server only when
          // the caller asks (a session-changing action) or the viewed session
          // has left the listing — but not for a held, file-less fresh
          // session, which the listing cannot name yet.
          const current = sessions.find((session) => session.current)
          const store = useSessionStore.getState()
          const viewed = store.currentPath
          if (
            options?.adopt === true ||
            (viewed !== null && !sessions.some((session) => session.path === viewed) && !store.resident)
          ) {
            useSessionStore.getState().setCurrent(current?.path ?? null)
          }
        }
      })
      .catch((error) => reportRefreshFailure('sessions', error))
  },

  refreshArchivedSessions() {
    // The settings view's data: the same listing, filtered to archived only.
    return get()
      .client()
      .send({ type: 'session', op: 'list', scope: 'all', archived: 'only' })
      .then((frame) => {
        if (frame.type === 'result' && frame.ok) {
          useArchivedStore
            .getState()
            .setArchived((frame.sessions ?? []) as SessionSummary[])
        }
      })
      .catch((error) => reportRefreshFailure('sessions', error))
  },

  refreshCatalog() {
    const rpc = get().client()
    void rpc
      .send({ type: 'models' })
      .then((frame) => {
        if (frame.type === 'result' && frame.ok) {
          useCatalogStore.getState().setModels((frame.models ?? []) as never)
        }
      })
      .catch((error) => reportRefreshFailure('models', error))
    void rpc
      .send({ type: 'commands' })
      .then((frame) => {
        if (frame.type === 'result' && frame.ok) {
          useCatalogStore.getState().setCommands((frame.commands ?? []) as never)
        }
      })
      .catch((error) => reportRefreshFailure('commands', error))
    return Promise.resolve()
  },

  refreshSecrets() {
    return get()
      .client()
      .send({ type: 'secrets', op: 'list' })
      .then((frame) => {
        if (frame.type === 'result' && frame.ok) {
          useSecretsStore
            .getState()
            .setProviders(
              (frame.model_providers ?? []) as SecretProviderRow[],
              (frame.search_providers ?? []) as SecretProviderRow[],
            )
        }
      })
      .catch((error) => reportRefreshFailure('secrets', error))
  },

  async saveSecret(name, value) {
    const frame = await get()
      .client()
      .send({ type: 'secrets', op: 'set', name, value })
    if (frame.type === 'result' && frame.ok) {
      await get().refreshSecrets()
      void get().refreshCatalog()
    }
    return frame
  },

  async clearSecret(name) {
    const frame = await get()
      .client()
      .send({ type: 'secrets', op: 'clear', name })
    if (frame.type === 'result' && frame.ok) {
      await get().refreshSecrets()
      void get().refreshCatalog()
    }
    return frame
  },

  testSecret(scope, target) {
    return get().client().send({ type: 'secrets', op: 'test', scope, target })
  },

  refreshSkills() {
    return get()
      .client()
      .send({ type: 'skills', op: 'list' })
      .then((frame) => {
        if (frame.type === 'result' && frame.ok) {
          useSkillsStore.getState().setSkills((frame.skills ?? []) as SkillRow[])
        }
      })
      .catch((error) => reportRefreshFailure('skills', error))
  },

  fetchLimits() {
    return get().client().send<LimitsResult | ErrorFrame>({ type: 'limits', op: 'get' })
  },

  setLimit(key, value) {
    return get()
      .client()
      .send<LimitsResult | ErrorFrame>({ type: 'limits', op: 'set', key, value })
  },

  resetLimit(key) {
    return get().client().send<LimitsResult | ErrorFrame>({ type: 'limits', op: 'reset', key })
  },

  readSkill(name) {
    return get().client().send({ type: 'skills', op: 'read', name })
  },

  async rescanSkills() {
    const frame = await get().client().send({ type: 'skills', op: 'rescan' })
    if (frame.type === 'result' && frame.ok) {
      useSkillsStore.getState().setSkills((frame.skills ?? []) as SkillRow[])
    }
    return frame
  },

  async toggleSkill(name, enabled) {
    const frame = await get()
      .client()
      .send({ type: 'skills', op: 'toggle', name, enabled })
    if (frame.type === 'result' && frame.ok) await get().refreshSkills()
    return frame
  },

  refreshMcp() {
    return get()
      .client()
      .send({ type: 'mcp', op: 'list' })
      .then((frame) => {
        if (frame.type === 'result' && frame.ok) {
          useMcpStore
            .getState()
            .setServers(
              (frame.servers ?? []) as McpServerRow[],
              (frame.builtin ?? []) as BuiltinMcpRow[],
              typeof frame.problem === 'string' ? frame.problem : null,
            )
        }
      })
      .catch((error) => reportRefreshFailure('mcp', error))
  },

  async addMcpServer(input) {
    const frame = await get()
      .client()
      .send({ type: 'mcp', op: 'add', ...input })
    if (frame.type === 'result' && frame.ok) await get().refreshMcp()
    return frame
  },

  async removeMcpServer(name, layer) {
    const frame = await get()
      .client()
      .send({ type: 'mcp', op: 'remove', name, layer })
    if (frame.type === 'result' && frame.ok) await get().refreshMcp()
    return frame
  },

  testMcpServer(name) {
    return get().client().send({ type: 'mcp', op: 'test', name })
  },

  async setBuiltinMcp(id, enabled) {
    const frame = await get()
      .client()
      .send({ type: 'mcp', op: 'builtin', name: id, enabled })
    if (frame.type === 'result' && frame.ok) {
      useMcpStore
        .getState()
        .setServers(
          (frame.servers ?? []) as McpServerRow[],
          (frame.builtin ?? []) as BuiltinMcpRow[],
          typeof frame.problem === 'string' ? frame.problem : null,
        )
    }
    return frame
  },

  async relocateProject(from, to) {
    const frame = await get()
      .client()
      .send({ type: 'project', op: 'relocate', from, to })
    if (frame.type === 'result' && frame.ok) {
      // The archive sidecar moves with the state dir: the settings page's
      // archived rows would keep pointing at the old root until refreshed.
      await Promise.all([
        get().refreshSessions(),
        get().refreshArchivedSessions(),
      ])
    }
    return frame
  },

  async openProject(path, target = 'latest', opts) {
    if (path === '') return null
    const current = get().project ?? lastProjectCwd()
    if (path === current && get().connection === 'ready') return null
    // Resolve what the target slot should open with. On a cold slot the host
    // resumes during prepare; on a warm one the shell follows up with a
    // `session resume` (see below).
    const resume =
      target === null
        ? null
        : target === 'latest'
          ? latestSessionForProject(useSessionStore.getState().sessions, path)
          : target
    // Nothing to preserve before the first connection: a plain start.
    if (get().connection !== 'ready') {
      await get().connect(undefined, path, spawnArgs(resume))
      return null
    }
    if (get().switching !== null) return null

    // Retain the pane we are leaving so switching back paints it instantly.
    const chat = useChatStore.getState()
    chat.finalize()
    const previous = get().project
    if (previous !== null && previous !== path) {
      paneCache.set(previous, {
        session: useSessionStore.getState().currentPath,
        pane: chat.pane(),
      })
    }
    const cached = paneCache.get(path)
    // A cached pane is only valid for the very session this switch targets;
    // anything else would paint the wrong conversation for a moment.
    const canPaint = resume !== null && cached !== undefined && cached.session === resume
    if (canPaint) useChatStore.getState().restorePane(cached.pane)

    set({ switching: { path }, busy: false })

    const rpc = get().client()
    try {
      const frame = await rpc.send<Record<string, unknown>>({
        type: 'project',
        op: 'switch',
        root: path,
        ...(resume !== null ? { resume } : {}),
      })
      if (frame.type !== 'result' || frame.ok !== true) {
        // A refusal keeps the old slot active: put its pane back and say why.
        if (previous !== null) {
          const old = paneCache.get(previous)
          if (old !== undefined) useChatStore.getState().restorePane(old.pane)
        }
        set({ switching: null })
        showFrameError(frame)
        return frame as Record<string, unknown>
      }
      const root = typeof frame.root === 'string' && frame.root !== '' ? frame.root : path
      rpc.setProject(root)
      set({ project: root, switching: null, exitCode: null, startFailure: null })
      try {
        localStorage.setItem(LAST_CWD_KEY, root)
      } catch {
        // ignore
      }
      useProjectStore.getState().addProject(root)

      // The host answers with the session its slot holds now: an exact holder
      // is already on `resume`; an idle slot still on the old session gets an
      // explicit resume here.
      const serverSession =
        typeof frame.session === 'string' && frame.session !== '' ? frame.session : null
      let effective = serverSession
      if (resume !== null && serverSession !== resume) {
        const answer = await rpc.send({ type: 'session', op: 'resume', path: resume })
        if (answer.type === 'result' && answer.ok === true) effective = resume
      }
      if (effective !== null) useSessionStore.getState().setCurrent(effective)
      // The cached pane stays until the snapshot lands; a missed target must not show stale rows.
      if (!(canPaint && effective === resume)) useChatStore.getState().reset()
      const loaded = await get().refreshTranscript()
      // An automation round owns the slot's settings while it runs (spec
      // §7.6): open without a replay; it lands once the round finishes.
      await Promise.all([
        get().refreshSessions(),
        ...(opts?.replayPrefs !== false ? [restorePrefs(get)] : []),
      ])
      if (!loaded) useChatStore.getState().reset()
      paneCache.set(root, {
        session: effective,
        pane: useChatStore.getState().pane(),
      })
      return frame as Record<string, unknown>
    } catch (error) {
      const failure = startFailureOf(error)
      set({ connection: 'exited', switching: null, startFailure: failure, exitCode: null })
      set((state) => ({
        stderrTail: [
          ...state.stderrTail,
          failure === null
            ? String(error)
            : `failed to reach ${failure.bin} rpc: ${failure.osError}`,
        ],
      }))
      return null
    }
  },

  async refreshTranscript() {
    try {
      // First load is the tail only: a long session paints fast, and the
      // reader pages backwards when they scroll to the top.
      const frame = await get().client().send({
        type: 'transcript',
        limit: TRANSCRIPT_PAGE_SIZE,
      })
      if (frame.type !== 'result' || !frame.ok) return false
      // The request is tagged with the on-screen session; a reply naming a
      // different one (a tag that raced a switch, an older runtime) answers
      // for the wrong conversation and must not paint. A cold boot has no
      // view yet: the reply's own session IS the view.
      const replySession = typeof frame.session === 'string' ? frame.session : null
      const store = useSessionStore.getState()
      if (replySession !== null && store.currentPath === null) {
        useSessionStore.getState().setCurrent(replySession)
      }
      if (
        replySession !== null &&
        replySession !== useSessionStore.getState().currentPath
      ) {
        return false
      }
      useSessionStore.getState().setResident(frame.resident !== false)
      const transcript = (frame.transcript ?? []) as never
      const notices = (frame.notices ?? []) as never
      const compactions = (frame.compactions ?? []) as CompactionRecord[]
      useChatStore.getState().loadSnapshot({
        type: 'result',
        id: '',
        ok: true,
        transcript,
        notices,
        compactions,
        // Forwarded verbatim: this object is rebuilt by hand, so a field the
        // caller forgets here silently disappears from every consumer.
        trace: frame.trace as never,
        hasMoreBefore: frame.hasMoreBefore === true,
        total: typeof frame.total === 'number' ? frame.total : undefined,
      })
      return true
    } catch {
      return false
    }
  },

  async loadOlderTranscript() {
    if (olderInFlight) return false
    const chat = useChatStore.getState()
    const before = olderPageCursor(chat.hasMoreBefore, chat.firstLoadedIndex)
    if (before === null) return false
    olderInFlight = true
    try {
      const frame = await get().client().send({
        type: 'transcript',
        limit: TRANSCRIPT_PAGE_SIZE,
        before,
      })
      if (frame.type !== 'result' || !frame.ok) return false
      const olderSession = typeof frame.session === 'string' ? frame.session : null
      if (
        olderSession !== null &&
        olderSession !== useSessionStore.getState().currentPath
      ) {
        return false
      }
      useChatStore.getState().prependOlder({
        type: 'result',
        id: '',
        ok: true,
        transcript: (frame.transcript ?? []) as never,
        notices: [],
        compactions: [],
        hasMoreBefore: frame.hasMoreBefore === true,
      })
      return true
    } catch {
      return false
    } finally {
      olderInFlight = false
    }
  },

  async submit() {
    const composer = useComposerStore.getState()
    const text = composer.draft.trim()
    if (!text && composer.images.length === 0) return
    if (text.startsWith('/')) {
      const space = text.indexOf(' ')
      const name = space < 0 ? text.slice(1) : text.slice(1, space)
      const argument = space < 0 ? '' : text.slice(space + 1).trim()
      composer.setDraft('')
      await get().runCommand(name, argument)
      return
    }
    // A write binds first: the session on screen may be a static view (no
    // slot), and the prompt must reach its own conversation. The bind owns
    // the wire and clears the strip; the draft is re-read after it — a
    // second Enter during the bind returned early above (bindSession refuses
    // while a switch runs), so the text this submit sends is still there.
    const path = useSessionStore.getState().currentPath
    if (!(await bindSession(appHooks(get, set), path))) return
    const bound = useComposerStore.getState()
    const sendText = bound.draft.trim()
    const images = bound.images
    if (!sendText && images.length === 0) return
    bound.setDraft('')
    bound.clearImages()
    const payload: Record<string, unknown> = { type: 'prompt', text: sendText }
    if (path !== null) payload.session = path
    if (images.length > 0) payload.images = images.map((image) => image.path)
    try {
      let frame = await get().client().send(payload)
      // The on-screen session's slot can be gone (LRU eviction, another
      // window's resume reloading this project's idle slot): the host refuses
      // with session_invalid instead of answering for the wrong session.
      // Resuming re-opens the slot, then the prompt goes through — no dead
      // end, no wrong conversation. A refused bind gives up: the draft goes
      // back to the composer, nothing half-sent.
      if (frame.type === 'error' && frame.code === 'session_invalid') {
        if (!(await resumeInto(appHooks(get, set), path ?? ''))) {
          putDraftBack(sendText, images.map((image) => image.path))
          return
        }
        frame = await get().client().send(payload)
      }
      // The person may have switched sessions while this turn ran: its result
      // (and usage row) belongs to the session it was sent to, not the pane
      // that is on screen now.
      if (
        frameBelongsTo(frame, get().project) &&
        frameSessionBelongsTo(frame, useSessionStore.getState().currentPath)
      ) {
        handleResultFrame(frame, { set, get })
      } else {
        void get().refreshStatus()
        void get().refreshSessions()
      }
    } catch {
      // transport-level failure: the exit listener already flagged it
    }
  },

  async followUp(text) {
    const trimmed = text.trim()
    if (!trimmed) return
    useComposerStore.getState().setDraft('')
    await sendForView(appHooks(get, set), { type: 'follow_up', text: trimmed })
    void get().refreshStatus()
  },

  async steer(text) {
    const trimmed = text.trim()
    if (!trimmed) return
    useComposerStore.getState().setDraft('')
    await sendForView(appHooks(get, set), { type: 'steer', text: trimmed })
    void get().refreshStatus()
  },

  async cancel() {
    try {
      await get().client().send({ type: 'cancel' })
    } catch {
      // ignore
    }
    useChatStore.getState().finalize()
    void get().refreshStatus()
  },

  async approve(requestId, decision) {
    try {
      await get().client().send({ type: 'approval', request_id: requestId, decision })
    } catch {
      // ignore
    }
    useApprovalStore.getState().pop(requestId)
    void get().refreshStatus()
  },

  async resolveAsk(requestId, answers) {
    try {
      await get().client().send({ type: 'ask', request_id: requestId, answers })
    } catch {
      // The card is dropped either way: the ask tool blocks the run, so a
      // request that never reached the server has no second chance.
    }
    useAskStore.getState().pop(requestId)
    void get().refreshStatus()
  },

  async runCommand(name, argument) {
    const frame = await sendForView(appHooks(get, set), { type: 'command', name, argument })
    if (frame === null) return
    // A refused command prints on its own card below; routing the same frame
    // through `handleResultFrame` would raise the banner too and show one
    // failure twice. The card is the notice.
    if (frame.type !== 'result' || !frame.ok) {
      const message =
        frame.type === 'error' ? String(frame.message ?? 'command failed') : String(frame.reason ?? 'command failed')
      useChatStore.getState().pushCommand(name, argument, message)
      void get().refreshStatus()
      return
    }
    handleResultFrame(frame, { set, get })
    const message = typeof frame.message === 'string' ? frame.message : null
    if (frame.screen === 'memory-manager') {
      useWorkPanelStore.getState().showTab('memory')
    }
    // A skill turn projects its own card from the streamed message.
    if (!name.startsWith('skill:') && frame.screen !== 'memory-manager') {
      useChatStore.getState().pushCommand(name, argument, message)
    }
    if (frame.appearance === 'dark' || frame.appearance === 'light' || frame.appearance === 'auto') {
      useSettingsStore.getState().setTheme(frame.appearance)
    }
    if (frame.language === 'zh' || frame.language === 'en') {
      useSettingsStore.getState().setLocale(frame.language)
    }
    if (typeof frame.model === 'string' && frame.model) {
      // The server is the authority on which model is live; remember it so the
      // next child starts there. Prefer the qualified ref: a bare id can exist
      // under more than one provider.
      savePref(
        'model',
        typeof frame.model_ref === 'string' && frame.model_ref
          ? frame.model_ref
          : frame.model,
      )
      void get().refreshStatus()
      void get().refreshCatalog()
    }
    if (frame.quit === true) {
      set({ busy: false })
    }
    // /compact, /new, /fork, /resume, /retry, /handoff and /import rebuild the
    // transcript or switch files; the chat store has no event journal for it.
    // The listing lands first: its answer names the (new) current session and
    // the client adopts it, so the transcript request is tagged for the file
    // the command produced — the frames carry no path of their own.
    if (frame.reset_transcript === true) {
      await get().refreshSessions({ adopt: true })
      await get().refreshTranscript()
    }
    void get().refreshStatus()
  },

  async setModel(modelId) {
    const frame = await sendForView(appHooks(get, set), { type: 'model', model_id: modelId })
    if (frame === null) return
    if (frame.type === 'result' && frame.ok === false) {
      // A refused switch (ambiguous bare id, missing key) must not close the
      // menu silently: say why, keep the old model.
      const reason = typeof frame.reason === 'string' ? frame.reason.trim() : ''
      if (reason !== '') useNoticeStore.getState().show({ kind: 'error', text: reason })
      return
    }
    if (frame.type === 'result' && frame.ok !== false) {
      savePref(
        'model',
        typeof frame.model_ref === 'string' && frame.model_ref
          ? frame.model_ref
          : modelId,
      )
    }
    void get().refreshStatus()
    void get().refreshCatalog()
  },

  async setMode(mode) {
    const frame = await sendForView(appHooks(get, set), { type: 'mode', mode })
    if (frame === null) return
    if (frame.type === 'result' && frame.ok !== false) savePref('mode', mode)
    void get().refreshStatus()
  },

  async setThinking(level) {
    savePref('thinking', level)
    await get().runCommand('thinking', level)
  },

  async newSession() {
    await runSessionOp(
      appHooks(get, set),
      { type: 'session', op: 'new' },
      async (frame) => {
        adoptSessionPath(frame)
        await refreshAfterSessionChange(get, { adopt: true })
      },
      // A new session names its own target; binding the viewed one first
      // would point the slot at the old conversation right before switching
      // it away.
      { bind: false },
    )
  },

  async forkSession() {
    await runSessionOp(appHooks(get, set), { type: 'session', op: 'fork' }, async (frame) => {
      adoptSessionPath(frame)
      await refreshAfterSessionChange(get, { adopt: true })
    })
  },

  async openSession(path) {
    const session = useSessionStore.getState().sessions.find((entry) => entry.path === path)
    const root = session?.project_path ?? ''
    // The runtime serves a project slot. A session recorded in another project
    // needs the host pointed there first (pi does the same through
    // selectSession → activateProject). openProject resumes it in one step,
    // so this is one switch, not a blank boot plus an RPC resume.
    if (root !== '' && (get().project ?? lastProjectCwd()) !== root) {
      await get().openProject(root, path)
      return
    }
    // Same project: look, don't bind. The click costs one transcript request;
    // the session joins a slot only when something writes to it.
    await viewSession(appHooks(get, set), path)
  },

  async deleteSession(path) {
    await runSessionOp(
      appHooks(get, set),
      { type: 'session', op: 'delete', path },
      // Deleting the viewed session hands the view to the slot's current
      // session; deleting another row must not move it. No bind: the delete
      // names its own target (the host guard keeps a busy run's session out).
      () =>
        refreshAfterSessionChange(get, { adopt: useSessionStore.getState().currentPath === path }),
      { bind: false },
    )
  },

  async archiveSession(path, archived) {
    await runSessionOp(
      appHooks(get, set),
      { type: 'session', op: 'archive', path, archived },
      async () => {
        // Archiving the on-screen session would leave it as the sidebar's
        // current-session placeholder: start a fresh conversation instead,
        // the same surface behavior deleting it has. Its own refresh already
        // observes the archive, so the only extra call is the settings view's.
        if (archived && useSessionStore.getState().currentPath === path) {
          await get().newSession()
          await get().refreshArchivedSessions()
          return
        }
        await Promise.all([
          refreshAfterSessionChange(get),
          get().refreshArchivedSessions(),
        ])
      },
      // The host serves the archive straight on the sidecar — no slot, so a
      // bind would only spawn a runtime to flip a metadata flag.
      { bind: false },
    )
  },

  async renameSession(title) {
    await runSessionCommand(appHooks(get, set), 'rename', title)
    await get().refreshSessions()
  },

  async togglePin(pinned) {
    await runSessionCommand(appHooks(get, set), 'pin', pinned ? 'off' : 'on')
    await get().refreshSessions()
  },

  async importSession(path) {
    let frame: Record<string, unknown>
    try {
      frame = await get().client().send({ type: 'session', op: 'import', path })
    } catch (error) {
      showActionError(error)
      return false
    }
    if (showFrameError(frame)) return false
    adoptSessionPath(frame)
    await refreshAfterSessionChange(get, { adopt: true })
    return true
  },


  async exportSession(format) {
    const source = useSessionStore.getState().currentPath
    if (source === null) {
      showActionError('no current session to export')
      return null
    }
    let frame: Record<string, unknown>
    try {
      frame = await get().client().send({ type: 'session', op: 'export', path: source, format })
    } catch (error) {
      showActionError(error)
      return null
    }
    if (showFrameError(frame)) return null
    return typeof frame.path === 'string' ? frame.path : null
  },

  async promotePending(id) {
    await statusOp(appHooks(get, set), { type: 'session', op: 'promote', pending_id: id })
  },

  async dequeuePending(pendingId?: number) {
    await runSessionOp(
      appHooks(get, set),
      {
        type: 'session',
        op: 'dequeue',
        ...(pendingId === undefined ? {} : { pending_id: pendingId }),
      },
      (frame) => {
        if (frame.dequeued === true && typeof frame.text === 'string') {
          const composer = useComposerStore.getState()
          composer.setDraft(nextDraft(composer.draft, frame.text))
        }
        return get().refreshStatus()
      },
    )
  },

  async interruptPending(pendingId: number) {
    await statusOp(appHooks(get, set), {
      type: 'session',
      op: 'interrupt_pending',
      pending_id: pendingId,
    })
  },

  async clearContinuations() {
    await statusOp(appHooks(get, set), { type: 'session', op: 'clear_continuations' })
  },

  async clearPending() {
    await statusOp(appHooks(get, set), { type: 'session', op: 'clear_pending' })
  },

  async clearTodos() {
    await statusOp(appHooks(get, set), { type: 'session', op: 'clear_todos' })
  },

  async compactNow() {
    await runSessionOp(appHooks(get, set), { type: 'session', op: 'compact' }, async () => {
      await get().refreshTranscript()
      await get().refreshStatus()
    })
  },

  async undoLast() {
    await runSessionOp(appHooks(get, set), { type: 'session', op: 'undo' }, () =>
      refreshAfterSessionChange(get, { adopt: true }),
    )
  },

}))

/** Run a session op whose only follow-up is a status refresh. */
function statusOp(hooks: SwitchHooks, payload: Record<string, unknown>) {
  return runSessionOp(hooks, payload, () => hooks.get().refreshStatus())
}

async function runSessionOp(
  hooks: SwitchHooks,
  payload: Record<string, unknown>,
  after: (frame: Record<string, unknown>) => Promise<void> | void,
  options?: { bind?: boolean },
): Promise<void> {
  const frame = await sendForView(hooks, payload, options)
  if (frame === null) return
  if (showFrameError(frame)) return
  await after(frame)
}

async function runSessionCommand(
  hooks: SwitchHooks,
  name: string,
  argument: string,
): Promise<void> {
  const frame = await sendForView(hooks, { type: 'command', name, argument })
  if (frame === null) return
  if (showFrameError(frame)) return
}

/** A session op's reply names the session its slot holds now (`new`, `fork`,
 * `import`); pinning it before the refreshes keeps every tagged request —
 * and the transcript it paints — on the session the switch produced. */
function adoptSessionPath(frame: Record<string, unknown>): void {
  const path = typeof frame.path === 'string' && frame.path !== '' ? frame.path : null
  if (path !== null) useSessionStore.getState().setCurrent(path)
}

async function refreshAfterSessionChange(
  get: () => AppState,
  options?: { adopt?: boolean },
): Promise<void> {
  // The session list names the slot's now-current session; it lands first so
  // the transcript/status refreshes (session-tagged by the client) address
  // the session the switch produced, not the one it left behind.
  await get().refreshSessions(options)
  await Promise.all([get().refreshTranscript(), get().refreshStatus()])
}

