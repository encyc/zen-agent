/** Transcript and project switching: boot/paint a conversation, page older
 * rows, and swap the resident host between projects.
 *
 * Extracted from `appStore.ts` (that file may only shrink under the
 * architecture budget); the retained-pane cache travels with it in
 * `runtime.ts`. */

import type { StateCreator } from 'zustand'
import type { CompactionRecord } from '../rpc/types.ts'
import type { AppState } from './appTypes.ts'
import { runtime } from './runtime.ts'
import { lastProjectCwd, rememberProjectCwd } from './lastCwd.ts'
import { latestSessionForProject } from './latestSession.ts'
import { spawnArgs } from './prefs.ts'
import { restorePrefs } from './prefsReplay.ts'
import { clearPrimaryDeltas, showFrameError } from './frameRouter.ts'
import { startFailureOf } from './startFailure.ts'
import { TRANSCRIPT_PAGE_SIZE, olderPageCursor } from './transcriptWindow.ts'
import { useChatStore } from './chatStore.ts'
import { useProjectStore, useSessionStore } from './stores.ts'

type TranscriptSlice = Pick<
  AppState,
  'openProject' | 'refreshTranscript' | 'loadOlderTranscript'
>

export const transcriptSlice: StateCreator<AppState, [], [], TranscriptSlice> = (
  set,
  get,
) => ({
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
      runtime.paneCache.set(previous, {
        session: useSessionStore.getState().currentPath,
        pane: chat.pane(),
      })
    }
    const cached = runtime.paneCache.get(path)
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
          const old = runtime.paneCache.get(previous)
          if (old !== undefined) useChatStore.getState().restorePane(old.pane)
        }
        set({ switching: null })
        showFrameError(frame)
        return frame as Record<string, unknown>
      }
      const root = typeof frame.root === 'string' && frame.root !== '' ? frame.root : path
      rpc.setProject(root)
      set({ project: root, switching: null, exitCode: null, startFailure: null })
      rememberProjectCwd(root)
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
      runtime.paneCache.set(root, {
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
      clearPrimaryDeltas()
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
    if (runtime.olderInFlight) return false
    const chat = useChatStore.getState()
    const before = olderPageCursor(chat.hasMoreBefore, chat.firstLoadedIndex)
    if (before === null) return false
    runtime.olderInFlight = true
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
      runtime.olderInFlight = false
    }
  },
})
