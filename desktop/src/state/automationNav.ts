/** Automations navigation: the one way into a run's session, and the replay
 * contract around a live round (spec §7.6).
 *
 * A running round owns its slot: opening its session mid-run must not replay
 * mode/model/thinking (the round pinned those), and the replay lands exactly
 * once when the run finishes. Everything reaches the session through
 * `project switch {root, resume}` — never a list lookup, never `openSession`.
 *
 * appStore (and the view/session stores) are reached through dynamic imports:
 * appStore imports frameRouter, which imports this module — a static import
 * would close the cycle.
 */

import {
  inFlightSessions,
  useAutomationsStore,
  watchAutomationEvents,
  type InFlightRun,
} from './automationsStore.ts'

async function appStore() {
  const module = await import('./appStore.ts')
  return module.useAppStore
}

async function sessionStore(): Promise<{ currentPath: string | null }> {
  const module = await import('./stores.ts')
  return module.useSessionStore.getState()
}

async function setView(view: 'chat' | 'automations'): Promise<void> {
  const module = await import('./stores.ts')
  module.useSettingsStore.getState().setView(view)
}

export function goAutomations(): void {
  void setView('automations')
}

async function setViewChat(): Promise<void> {
  await setView('chat')
}

/** Open a run's session. While the run is live the switch skips the prefs
 * replay; on an idle session it rides as usual. */
export async function openAutomationRun(project: string, session: string): Promise<void> {
  const inFlight = inFlightSessions(useAutomationsStore.getState().tasks)
  const opts = inFlight[session] !== undefined ? { replayPrefs: false } : undefined
  const app = (await appStore()).getState()
  const frame = await app.openProject(project, session, opts)
  if (frame === null) {
    // openProject answers null for the same-project no-op — but that no-op
    // does not move the session. Ask the slot for ours explicitly, then land
    // in the conversation either way (spec §7.9: 查看 must respond).
    const current = (await sessionStore()).currentPath ?? ''
    if (current !== session) {
      const store = (await appStore()).getState()
      const answer = (await store.client().send({
        type: 'session',
        op: 'resume',
        path: session,
      })) as { type?: string; ok?: boolean }
      if (answer.type === 'result' && answer.ok === true) {
        const module = await import('./stores.ts')
        module.useSessionStore.getState().setCurrent(session)
      } else {
        useAutomationsStore.setState({
          error: 'opening this run failed',
        })
        return
      }
    }
    await setViewChat()
    return
  }
  if (frame.type === 'result') {
    // The point of 查看 is to WATCH: land in the conversation.
    await setViewChat()
    return
  }
  // Review Focus 4: the reason shows where the click happened, and the
  // view stays exactly where it was.
  useAutomationsStore.setState({
    error:
      typeof frame.message === 'string' && frame.message !== ''
        ? frame.message
        : 'opening this run failed',
  })
}

/** Replay the user's settings once, for a session whose round just ended. */
export async function replaySettingsOnceIdle(session: string): Promise<void> {
  const inFlight = inFlightSessions(useAutomationsStore.getState().tasks)
  if (inFlight[session] !== undefined) return
  const { restorePrefs } = await import('./prefsReplay.ts')
  const { useAppStore } = await import('./appStore.ts')
  await restorePrefs(() => useAppStore.getState())
}

/** Subscribe the automations push stream: refresh, notices, and the one
 * replay for a session the user is looking at. Installed next to the rest of
 * the frame wiring (once per client). */
export function wireAutomationEvents(rpc: {
  onFrame(handler: (frame: unknown) => void): () => void
}): () => void {
  return watchAutomationEvents(rpc, (events) => {
    void (async () => {
      try {
        // Snapshot the live sessions BEFORE applyEvents refreshes them away:
        // the replay's session must not depend on the detail page having
        // been opened (the card's 查看 path loads no history).
        const liveBefore: Record<string, InFlightRun> = inFlightSessions(
          useAutomationsStore.getState().tasks,
        )
        const store = useAutomationsStore.getState()
        await store.applyEvents(events)
        for (const event of events) {
          if (event.reason !== 'run_finished') continue
          // The snapshot is keyed BY session path; the loaded history is the
          // fallback for rounds the page never saw live.
          const liveSession = Object.values(liveBefore).find(
            (run) => run.runId === event.run_id,
          )?.sessionPath
          const session =
            liveSession ??
            store.runs[event.task_id]?.find((row) => row.runId === event.run_id)?.session ??
            ''
          await maybeReplay(session)
        }
      } catch (error) {
        console.error('automation wiring failed', error)
      }
    })()
  })
}

async function maybeReplay(session: string): Promise<void> {
  if (session === '') return
  const current = (await sessionStore()).currentPath ?? ''
  if (session !== current) return
  await replaySettingsOnceIdle(session)
}
