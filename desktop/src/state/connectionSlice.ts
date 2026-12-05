/** Connection: the RpcClient singleton, the boot sequence and the status poll.
 *
 * Extracted from `appStore.ts` (that file may only shrink under the
 * architecture budget). The mutable singletons live in `runtime.ts` because a
 * module cannot assign to an imported binding and several slices share them. */

import type { StateCreator } from 'zustand'
import { RpcClient } from '../rpc/client.ts'
import type { StatusResult } from '../rpc/types.ts'
import type { AppState } from './appTypes.ts'
import { runtime } from './runtime.ts'
import { forgetLastProjectCwd, rememberProjectCwd } from './lastCwd.ts'
import { startFailureOf } from './startFailure.ts'
import { spawnArgs } from './prefs.ts'
import { restorePrefs } from './prefsReplay.ts'
import {
  clearAllDeltas,
  ensureFrameWiring,
  flushAllDeltas,
  getPaneSink,
  recordUsageBaseline,
  type FrameHandling,
} from './frameRouter.ts'
import { reportRefreshFailure } from './refresh.ts'
import { applyStatus } from './statusSnapshot.ts'
import { clearActivity, noteStatusSnapshot } from './sessionActivity.ts'
import { useChatStore } from './chatStore.ts'
import {
  useApprovalStore,
  useAskStore,
  useProjectStore,
  useSessionStore,
  useStatusStore,
} from './stores.ts'

type ConnectionSlice = Pick<
  AppState,
  | 'connection'
  | 'project'
  | 'switching'
  | 'exitCode'
  | 'stderrTail'
  | 'startFailure'
  | 'pid'
  | 'busy'
  | 'client'
  | 'connect'
  | 'disconnect'
  | 'refreshStatus'
>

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
  if (root !== '') rememberProjectCwd(root)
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

export const connectionSlice: StateCreator<AppState, [], [], ConnectionSlice> = (
  set,
  get,
) => ({
  connection: 'idle',
  project: null,
  switching: null,
  exitCode: null,
  stderrTail: [],
  startFailure: null,
  pid: null,
  busy: false,

  client() {
    if (runtime.client === null) runtime.client = new RpcClient()
    return runtime.client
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
    clearAllDeltas()
    useChatStore.getState().reset()
    useApprovalStore.getState().clear()
    useAskStore.getState().clear()

    ensureFrameWiring(rpc, { set, get } as FrameHandling)
    if (!runtime.wired) {
      runtime.wired = true
      rpc.onStderr((line) => {
        set((state) => ({ stderrTail: [...state.stderrTail.slice(-49), line] }))
      })
      rpc.onExit((code, pid) => {
        // Restarting at another project stops the old child, whose delayed
        // exit event must not end the replacement process the store tracks.
        const current = get().pid
        if (pid !== undefined && current !== null && pid !== current) return
        if (runtime.pollTimer !== null) {
          clearInterval(runtime.pollTimer)
          runtime.pollTimer = null
        }
        flushAllDeltas()
        useChatStore.getState().finalize()
        getPaneSink()?.sessionEnded()
        clearActivity()
        set({ connection: 'exited', exitCode: code, busy: false, switching: null })
      })
    }

    try {
      await bootChild(set, get, { bin, cwd, args: args ?? spawnArgs(), fromSwitch: false })
      set({ connection: 'ready' })
      await get().refreshCatalog()
      runtime.pollTimer = setInterval(() => {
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
    if (runtime.pollTimer !== null) {
      clearInterval(runtime.pollTimer)
      runtime.pollTimer = null
    }
    await get().client().stop()
    clearActivity()
    set({ connection: 'exited', busy: false })
  },

  refreshStatus() {
    if (runtime.statusInFlight) return Promise.resolve()
    // A view no slot holds is a static disk snapshot: a status request would
    // answer the project's active slot (someone else's run), so it never
    // leaves. The next transcript refresh re-reads `resident`.
    if (!useSessionStore.getState().resident) return Promise.resolve()
    runtime.statusInFlight = true
    return get()
      .client()
      .send<StatusResult>({ type: 'status' })
      .then((status) => {
        if (status.type === 'result' && status.ok) {
          // A stale answer from before a session switch must not land.
          if (!applyStatus(status)) return
          set({ busy: Boolean(status.running) })
          // The snapshot names the slot's own session; a v2 server's answer
          // carries none, and the on-screen session is then the only one it
          // can describe.
          noteStatusSnapshot(
            status.session ?? useSessionStore.getState().currentPath,
            Boolean(status.running),
          )
          recordUsageBaseline(status.session ?? '', status.usage)
        }
      })
      .catch((error) => reportRefreshFailure('status', error))
      .finally(() => {
        runtime.statusInFlight = false
      })
  },
})
