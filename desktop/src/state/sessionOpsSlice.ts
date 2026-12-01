/** Session lifecycle ops: new/fork/open/delete/archive/rename/pin, import and
 * export, and the pending/continuation/compact/undo lane.
 *
 * Extracted from `appStore.ts` (that file may only shrink under the
 * architecture budget). Every op rides `sendForView`, so a write first binds
 * the viewed session — the same contract `viewSwitch.ts` documents. */

import type { StateCreator } from 'zustand'
import type { AppState } from './appTypes.ts'
import { appHooks } from './appTypes.ts'
import { nextDraft } from './pending.ts'
import { lastProjectCwd } from './lastCwd.ts'
import { showFrameError } from './frameRouter.ts'
import {
  sendForView,
  showActionError,
  viewSession,
  type SwitchHooks,
} from './viewSwitch.ts'
import { useComposerStore, useSessionStore } from './stores.ts'

type SessionOpsSlice = Pick<
  AppState,
  | 'newSession'
  | 'forkSession'
  | 'openSession'
  | 'deleteSession'
  | 'archiveSession'
  | 'renameSession'
  | 'togglePin'
  | 'importSession'
  | 'exportSession'
  | 'promotePending'
  | 'dequeuePending'
  | 'interruptPending'
  | 'clearContinuations'
  | 'clearPending'
  | 'clearTodos'
  | 'compactNow'
  | 'undoLast'
>

export const sessionOpsSlice: StateCreator<AppState, [], [], SessionOpsSlice> = (
  _set,
  get,
) => ({
  async newSession() {
    await runSessionOp(
      appHooks(get, _set),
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
    await runSessionOp(appHooks(get, _set), { type: 'session', op: 'fork' }, async (frame) => {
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
    await viewSession(appHooks(get, _set), path)
  },

  async deleteSession(path) {
    await runSessionOp(
      appHooks(get, _set),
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
      appHooks(get, _set),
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
    await runSessionCommand(appHooks(get, _set), 'rename', title)
    await get().refreshSessions()
  },

  async togglePin(pinned) {
    await runSessionCommand(appHooks(get, _set), 'pin', pinned ? 'off' : 'on')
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
    await statusOp(appHooks(get, _set), { type: 'session', op: 'promote', pending_id: id })
  },

  async dequeuePending(pendingId?: number) {
    await runSessionOp(
      appHooks(get, _set),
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
    await statusOp(appHooks(get, _set), {
      type: 'session',
      op: 'interrupt_pending',
      pending_id: pendingId,
    })
  },

  async clearContinuations() {
    await statusOp(appHooks(get, _set), { type: 'session', op: 'clear_continuations' })
  },

  async clearPending() {
    await statusOp(appHooks(get, _set), { type: 'session', op: 'clear_pending' })
  },

  async clearTodos() {
    await statusOp(appHooks(get, _set), { type: 'session', op: 'clear_todos' })
  },

  async compactNow() {
    await runSessionOp(appHooks(get, _set), { type: 'session', op: 'compact' }, async () => {
      await get().refreshTranscript()
      await get().refreshStatus()
    })
  },

  async undoLast() {
    await runSessionOp(appHooks(get, _set), { type: 'session', op: 'undo' }, () =>
      refreshAfterSessionChange(get, { adopt: true }),
    )
  },
})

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
