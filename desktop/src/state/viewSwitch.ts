/** The view/bind split for sessions: looking costs nothing, writing binds.
 *
 * `viewSession` (Task 7) paints another session without touching the runtime;
 * the write path here is what makes that safe:
 *
 * - `bindSession` brings the viewed session into a resident slot exactly once
 *   (`session resume` + the person's saved model/mode/thinking replay), with
 *   the same progress strip a project switch uses.
 * - `resumeInto` is the unconditional form (the click path until Task 7, and
 *   the `session_invalid` retry afterwards).
 * - `sendForView` tags a request with the on-screen session and refuses to
 *   send it before the bind — host `session` ops are routed to the project's
 *   active slot, so an untagged compact/undo on an unheld view would act on
 *   someone else's conversation.
 *
 * Extracted from `appStore.ts` (that file may only shrink under the
 * architecture budget); appStore supplies the hooks, this module owns the
 * sequencing. */

import { clearPrimaryDeltas, flushPrimaryDeltas, showFrameError } from './frameRouter.ts'
import { restorePrefs } from './prefsReplay.ts'
import { useChatStore } from './chatStore.ts'
import { PaneCache } from './projectPanes.ts'
import type { RpcClient } from '../rpc/client.ts'
import { useNoticeStore, useSessionStore, useStatusStore } from './stores.ts'
import { showConversation } from './viewNav.ts'

/** The last few viewed sessions' painted panes, keyed by session path — the
 * same retained-pane trick cross-project switches use, so back-and-forth
 * between two sessions paints instantly and the snapshot revalidates. */
export const SESSION_SNAPSHOT_LIMIT = 8
export const sessionSnapshots = new PaneCache(SESSION_SNAPSHOT_LIMIT)

/** What the progress strip shows while a switch runs; `kind: 'session'` is a
 * bind (the strip says "preparing session"), absence is a project switch. */
export type Switching = { path: string; kind?: 'session' }

/** The slice of the app store the switch helpers need. */
export interface SwitchHooks {
  get(): {
    switching: Switching | null
    client(): RpcClient
    refreshTranscript(): Promise<boolean>
    refreshSessions(): Promise<void>
    refreshStatus(): Promise<void>
    refreshCatalog?(): Promise<void>
  }
  set(partial: { busy?: boolean; switching?: Switching | null }): void
}

export function showActionError(value: unknown): void {
  useNoticeStore.getState().show({
    kind: 'error',
    text: value instanceof Error ? value.message : String(value),
  })
}

/** Bring `path` into a resident slot, unconditionally. Resolves false when
 * the resume was refused (the banner says why); the switching strip is only
 * down while the request is in flight. A reply for a session the person has
 * already left is adopted for the slot, never for the view. */
export async function resumeInto(hooks: SwitchHooks, path: string): Promise<boolean> {
  const viewAtCall = useSessionStore.getState().currentPath
  hooks.set({ switching: { path, kind: 'session' } })
  try {
    let frame: Record<string, unknown>
    try {
      frame = await hooks.get().client().send({ type: 'session', op: 'resume', path })
    } catch (error) {
      showActionError(error)
      return false
    }
    if (showFrameError(frame)) return false
    const store = useSessionStore.getState()
    if (store.currentPath === viewAtCall || store.currentPath === null) {
      // The host may answer with the canonical path of the session it holds.
      const effective = typeof frame.path === 'string' && frame.path !== '' ? frame.path : path
      useSessionStore.getState().setCurrent(effective)
      useSessionStore.getState().setResident(true)
    }
    // A fresh slot runs on the runtime defaults: replay the person's saved
    // choices (an in-place switch replays onto the same values — a no-op).
    await restorePrefs(() => hooks.get())
    return true
  } finally {
    hooks.set({ switching: null })
  }
}

/** Bind before a write, only when needed: nothing to do for an untagged
 * request, a session that is already the held view, or — silently — while
 * another switch owns the strip (the action waits this one out). */
export async function bindSession(hooks: SwitchHooks, path: string | null): Promise<boolean> {
  if (path === null) return true
  const store = useSessionStore.getState()
  if (path === store.currentPath && store.resident) return true
  if (hooks.get().switching !== null) return false
  return resumeInto(hooks, path)
}

/** Send one request addressed to the on-screen session, binding first.
 * Resolves null when the bind (or the transport) refused — callers return
 * without acting. A `session_invalid` answer (the residency went stale
 * between the check and the send) rebinds and sends once more. */
export async function sendForView(
  hooks: SwitchHooks,
  payload: Record<string, unknown>,
  options: { bind?: boolean } = {},
): Promise<Record<string, unknown> | null> {
  const path = useSessionStore.getState().currentPath
  if (options.bind !== false && path !== null && !(await bindSession(hooks, path))) return null
  const tagged =
    path !== null && !('session' in payload) ? { ...payload, session: path } : payload
  try {
    let frame = await hooks.get().client().send(tagged)
    if (
      frame.type === 'error' &&
      frame.code === 'session_invalid' &&
      path !== null &&
      options.bind !== false
    ) {
      if (!(await resumeInto(hooks, path))) return null
      frame = await hooks.get().client().send(tagged)
    }
    return frame
  } catch (error) {
    showActionError(error)
    return null
  }
}

/** Paint another session without touching the runtime: the highlight and the
 * title move at once, the transcript is the one request the click costs, and
 * the old conversation stays on screen until the snapshot lands (or the view
 * is cleared when the session has neither slot nor file). A held session also
 * gets a status round; an unheld one is idle by definition.
 *
 * This is the "look" half of view ≠ run — nothing here sends `session resume`;
 * the write path (`bindSession`/`sendForView` above) is what makes that safe.
 * A snapshot that answers after the person moved on is dropped by
 * `refreshTranscript`'s session guard. */
export async function viewSession(hooks: SwitchHooks, path: string): Promise<void> {
  // Looking at a session is also asking to see the conversation: when a page
  // (the automations board, a task profile) owns the center column, the click
  // must hand it back, including when the target is already selected.
  showConversation()
  if (useSessionStore.getState().currentPath === path) return
  const leaving = useSessionStore.getState().currentPath
  flushPrimaryDeltas()
  const chat = useChatStore.getState()
  if (leaving !== null) {
    sessionSnapshots.set(leaving, { session: leaving, pane: chat.pane() })
  }
  useSessionStore.getState().setCurrent(path)
  clearPrimaryDeltas()
  // The old session's status (model, running) must not show for this one.
  useStatusStore.getState().set(null)
  hooks.set({ busy: false })
  const cached = sessionSnapshots.get(path)
  if (cached !== undefined) useChatStore.getState().restorePane(cached.pane)
  const loaded = await hooks.get().refreshTranscript()
  if (useSessionStore.getState().currentPath !== path) return
  if (!loaded) {
    useChatStore.getState().reset()
    return
  }
  if (useSessionStore.getState().resident) await hooks.get().refreshStatus()
}
