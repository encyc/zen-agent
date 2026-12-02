/** Which sessions are running right now.
 *
 * One store for the whole window: the sidebar paints a running dot from it and
 * the notifier schedules its "finished" notice when a run leaves it. The store
 * is fed by every signal that knows about a run:
 *
 * - the agent stream (`agent_start` / `agent_end`), which carries the session
 *   tag and reaches every window of the shell — so a run in a closed pane, in
 *   another project, or detached into its own window still marks its row;
 * - the status snapshots for the current session and every live pane;
 * - the optimistic moment a prompt is sent, so the dot appears before the
 *   first poll answers.
 *
 * A prompt this window sent is special: its reply arrives only when the whole
 * lane is idle (queued follow-ups, goal continuations and auto-compaction
 * included), while `agent_end` closes each individual agent run inside it.
 * That session therefore stays lit, and its notice waits, until the reply —
 * a burst must not look finished halfway through. A stop signal only clears
 * an entry that a start had set, so a snapshot read at boot cannot announce a
 * finish nobody watched. */

import { create } from 'zustand'
import {
  appInForeground,
  cancelRunFinished,
  clearRunFinished,
  ensureRunNotificationPermission,
  scheduleRunFinished,
} from './runNotifier.ts'
import { useSettingsStore } from './stores.ts'

export interface SessionActivityState {
  /** Session path → when its current run started (epoch ms). */
  running: Record<string, number>
  markRunning(path: string): boolean
  markIdle(path: string): boolean
  clear(): void
}

export const useActivityStore = create<SessionActivityState>((set, get) => ({
  running: {},

  markRunning(path) {
    if (path === '' || get().running[path] !== undefined) return false
    set((state) => ({ running: { ...state.running, [path]: Date.now() } }))
    return true
  },

  markIdle(path) {
    if (path === '' || get().running[path] === undefined) return false
    set((state) => {
      const next = { ...state.running }
      delete next[path]
      return { running: next }
    })
    return true
  },

  clear() {
    if (Object.keys(get().running).length === 0) return
    set({ running: {} })
  },
}))

/** Prompts this window sent whose reply has not landed yet: each reply is the
 * true end of the lane, unlike the per-run `agent_end` stream events. */
const awaitingReply = new Set<string>()

/** A run started: light the row, and ask for notification permission on the
 * first one while the person is still in the app. */
export function noteRunStarted(session: string | null): void {
  if (session === null || session === '') return
  cancelRunFinished(session)
  const started = useActivityStore.getState().markRunning(session)
  if (started && useSettingsStore.getState().runNotifications && appInForeground()) {
    void ensureRunNotificationPermission()
  }
}

/** A prompt this window submitted. Its reply is authoritative: the sidebar
 * keeps the dot through auto-compaction and queued follow-ups, and the
 * notice waits for the same moment. */
export function noteRunSubmitted(session: string | null): void {
  if (session === null || session === '') return
  awaitingReply.add(session)
  noteRunStarted(session)
}

/** A run ended. A streamed `agent_end` closes one agent run inside a lane that
 * still has a reply on the way; only the reply (or a status snapshot) settles
 * such a session. */
export function noteRunSettled(
  session: string | null,
  termination: string | null = null,
  options: { reply?: boolean } = {},
): void {
  if (session === null || session === '') return
  if (awaitingReply.has(session) && options.reply !== true) return
  awaitingReply.delete(session)
  if (!useActivityStore.getState().markIdle(session)) return
  scheduleRunFinished(session, termination)
}

/** A run never began (a refused prompt, a dead slot): clear without a notice. */
export function noteRunAborted(session: string | null): void {
  if (session === null || session === '') return
  awaitingReply.delete(session)
  cancelRunFinished(session)
  useActivityStore.getState().markIdle(session)
}

/** A status snapshot names the slot's running flag. A `false` only clears —
 * and only once no reply is still on its way, because that reply is what
 * settles the lane. The notification has its own end-of-run signals, so a
 * snapshot fetched at boot cannot announce a finish nobody watched. */
export function noteStatusSnapshot(session: string | null, running: boolean): void {
  if (session === null || session === '') return
  if (running) {
    cancelRunFinished(session)
    useActivityStore.getState().markRunning(session)
    return
  }
  if (awaitingReply.has(session)) return
  useActivityStore.getState().markIdle(session)
}

/** One agent-stream event. `agent_end` closes a run; `turn_end` is only one
 * model turn inside it and must not darken the row. */
export function noteAgentEvent(
  session: string | null,
  event: { type: string; termination?: string },
): void {
  if (event.type === 'agent_start') noteRunStarted(session)
  else if (event.type === 'agent_end') noteRunSettled(session, event.termination ?? null)
}

/** The sidecar died: nothing is running anymore. */
export function clearActivity(): void {
  awaitingReply.clear()
  clearRunFinished()
  useActivityStore.getState().clear()
}
