/** The session pane registry: the coding-mode strip's state.
 *
 * One pane per open session, each with its own chat store (its own nodes,
 * paging cursor and usage rows), draft, and residency flag. A pane whose
 * session has a resident slot streams live off the broadcast frames (the
 * frame router routes by the frame's session tag through the sink below);
 * a pane whose slot is gone shows a static disk snapshot and offers to load
 * the session again. Prompts and commands are addressed to the pane's
 * session explicitly, so a background sibling keeps running untouched. */

import { create } from 'zustand'
import { createChatStore, useChatStore, type ChatStoreApi } from './chatStore.ts'
import {
  clearPaneDeltas,
  flushPaneDeltas,
  flushPrimaryDeltas,
  routeReply,
  setPaneSink,
} from './frameRouter.ts'

import { bindSession, type SwitchHooks } from './viewSwitch.ts'
import { useAppStore } from './appStore.ts'
import { useComposerStore, useNoticeStore, useSessionStore, useSettingsStore } from './stores.ts'
import {
  clearActivity,
  noteRunAborted,
  noteRunSubmitted,
  noteStatusSnapshot,
} from './sessionActivity.ts'
import { TRANSCRIPT_PAGE_SIZE, olderPageCursor } from './transcriptWindow.ts'
import { translate, type MessageKey } from '../i18n/messages.ts'
import type { AgentEventFrame, TranscriptResult, Usage } from '../rpc/types.ts'

/** Strip cap: the focused session plus up to two side panes — the host keeps
 * at most four resident slots, and another project may hold
 * one of them. */
export const PANE_CAP = 3

export interface SessionPane {
  path: string
  title: string
  chat: ChatStoreApi
  /** A run owns this pane's session. */
  busy: boolean
  /** A snapshot has been painted (live or static). */
  loaded: boolean
  /** A resident slot serves this session: frames stream, submits go direct. */
  live: boolean
  draft: string
}

interface PanesState {
  panes: SessionPane[]
  open(path: string): Promise<void>
  close(path: string): void
  /** Focus a pane: it becomes the current session (the resume the sidebar
   * click does today) and a static pane upgrades to live. */
  focus(path: string): Promise<void>
  submit(path: string): Promise<void>
  /** One slash command addressed to this pane's session (also the retry
   * route: runCommand(path, 'retry', '')). */
  runCommand(path: string, name: string, argument: string): Promise<void>
  cancel(path: string): Promise<void>
  loadOlder(path: string): Promise<boolean>
  setDraft(path: string, text: string): void
  finalizeAll(): void
}

const POLL_MS = 2500

let pollTimer: ReturnType<typeof setInterval> | null = null

/** The shell's frame handling, shaped to satisfy both the frame router and
 * the view-switch helpers (appStore owns all of the state they touch). */
function appHandling() {
  return {
    get: () => useAppStore.getState(),
    set: (partial: Parameters<SwitchHooks['set']>[0]) => useAppStore.setState(partial),
  }
}

/** The session's display title from the sidebar list, else the file name. */
function titleFor(path: string): string {
  const session = useSessionStore
    .getState()
    .sessions.find((entry) => entry.path === path)
  return session?.title || session?.name || path.split('/').pop() || path
}

function notice(key: MessageKey): void {
  useNoticeStore.getState().show({
    kind: 'error',
    text: translate(useSettingsStore.getState().locale, key),
  })
}

export const usePanesStore = create<PanesState>((set, get) => {
  const patchPane = (path: string, patch: Partial<SessionPane>) =>
    set((state) => ({
      panes: state.panes.map((pane) =>
        pane.path === path ? { ...pane, ...patch } : pane,
      ),
    }))
  const withChat = (path: string, fn: (chat: ChatStoreApi) => void) => {
    const pane = get().panes.find((entry) => entry.path === path)
    if (pane !== undefined) fn(pane.chat)
  }
  const setBusy = (path: string, busy: boolean) => patchPane(path, { busy })

  /** The session snapshot: the slot's own transcript when it is resident
   * (validated by its session tag — an older runtime that ignored the tag
   * counts as the refusal path), else the disk snapshot the host serves for
   * any session file. A static pane still shows full content; only streaming
   * and direct submits need the slot. */
  async function loadSnapshot(path: string): Promise<void> {
    const rpc = useAppStore.getState().client()
    try {
      const frame = await rpc.send<TranscriptResult & { session?: string }>({
        type: 'transcript',
        session: path,
        limit: TRANSCRIPT_PAGE_SIZE,
      })
      if (frame.type === 'result' && frame.ok && frame.session === path) {
        clearPaneDeltas(path)
        withChat(path, (chat) => chat.getState().loadSnapshot(frame))
        patchPane(path, { loaded: true, live: frame.resident !== false })
        return
      }
    } catch {
      // no snapshot available; the pane stays empty with a load affordance
    }
    patchPane(path, { loaded: false, live: false })
  }

  function startPoll(): void {
    if (pollTimer !== null || typeof window === 'undefined') return
    pollTimer = setInterval(() => {
      void pollPanes()
    }, POLL_MS)
  }

  function stopPoll(): void {
    if (pollTimer !== null) {
      clearInterval(pollTimer)
      pollTimer = null
    }
  }

  return {
    panes: [],

    async open(path) {
      if (get().panes.some((pane) => pane.path === path)) {
        await get().focus(path)
        return
      }
      const current = useSessionStore.getState().currentPath
      // The session on screen is already a full-width conversation; "open in
      // split" is only meaningful for a *second* session. The sidebar hides
      // the item for it — this notice only covers a stale menu race.
      if (get().panes.length === 0 && path === current) {
        notice('panes.currentOnScreen')
        return
      }
      // The strip always shows the session on screen next to the new pane:
      // seed it from the primary store (its pane, its busy state, the draft
      // the dock is about to stop carrying) so nothing repaints blank.
      if (get().panes.length === 0 && current !== null && current !== path) {
        flushPrimaryDeltas()
        const primary = useChatStore.getState()
        const chat = createChatStore()
        chat.getState().restorePane(primary.pane())
        set({
          panes: [
            {
              path: current,
              title: titleFor(current),
              chat,
              busy: useAppStore.getState().busy,
              loaded: primary.nodes.length > 0,
              live: true,
              draft: useComposerStore.getState().draft,
            },
          ],
        })
      }
      if (get().panes.length >= PANE_CAP) {
        notice('panes.capReached')
        return
      }
      set((state) => ({
        panes: [
          ...state.panes,
          { path, title: titleFor(path), chat: createChatStore(), busy: false, loaded: false, live: false, draft: '' },
        ],
      }))
      await loadSnapshot(path)
      startPoll()
    },

    close(path) {
      clearPaneDeltas(path)
      const remaining = get().panes.filter((pane) => pane.path !== path)
      // The strip renders at two or more panes; whatever this close leaves
      // below that must hand its content back to the primary store, or the
      // invisible pane would keep swallowing the conversation's live frames
      // while the shell paints a stale transcript.
      if (remaining.length <= 1) {
        const last = remaining[0]
        if (last !== undefined) {
          flushPaneDeltas(last.path)
          const primary = useChatStore.getState()
          if (useSessionStore.getState().currentPath !== last.path) {
            useSessionStore.getState().setCurrent(last.path)
          }
          primary.restorePane(last.chat.getState().pane())
          void useAppStore.getState().refreshTranscript()
        }
        set({ panes: [] })
        stopPoll()
        return
      }
      set({ panes: remaining })
    },

    async focus(path) {
      // Focusing is a look: the shell views the session (highlight + snapshot)
      // without binding it; submits bind their own way.
      await useAppStore.getState().openSession(path)
      if (get().panes.some((pane) => pane.path === path && !pane.live)) {
        await loadSnapshot(path)
      }
    },

    async submit(path) {
      const pane = get().panes.find((entry) => entry.path === path)
      if (pane === undefined) return
      const text = pane.draft.trim()
      if (text === '') return
      if (text.startsWith('/')) {
        const space = text.indexOf(' ')
        const name = space < 0 ? text.slice(1) : text.slice(1, space)
        const argument = space < 0 ? '' : text.slice(space + 1).trim()
        // Same contract as the prompt below: bind a static pane first (a
        // refusal keeps the command in the composer), then clear — a command
        // that lingers re-fires on the next Enter.
        if (!pane.live) {
          if (!(await bindSession(appHandling(), path))) return
          await loadSnapshot(path)
        }
        patchPane(path, { draft: '' })
        await submitCommand(path, name, argument)
        return
      }
      // A static pane's slot is gone: binding makes the session resident
      // (streaming frames, direct submits), then the tagged prompt reaches
      // its own slot. A refused bind hands the text back.
      if (!pane.live) {
        if (!(await bindSession(appHandling(), path))) {
          patchPane(path, { draft: text })
          return
        }
        await loadSnapshot(path)
      }
      patchPane(path, { draft: '' })
      setBusy(path, true)
      noteRunSubmitted(path)
      try {
        const frame = await useAppStore
          .getState()
          .client()
          .send({ type: 'prompt', text, session: path })
        routeReply(frame, appHandling())
        // An untagged refusal (an older runtime, the scripted host) shows the
        // banner; the pane still releases its optimistic busy flag.
        if (frame.type === 'error') {
          setBusy(path, false)
          noteRunAborted(path)
        }
      } catch {
        // transport-level failure: the exit listener already flagged it
        setBusy(path, false)
        noteRunAborted(path)
      }
    },

    async runCommand(path, name, argument) {
      await submitCommand(path, name, argument)
    },

    async cancel(path) {
      try {
        await useAppStore
          .getState()
          .client()
          .send({ type: 'cancel', session: path })
      } catch {
        // the pane's own poll and events settle it either way
      }
      withChat(path, (chat) => chat.getState().finalize())
      setBusy(path, false)
      // The person asked for this stop: no finish notice for it.
      noteRunAborted(path)
    },

    async loadOlder(path) {
      const pane = get().panes.find((entry) => entry.path === path)
      if (pane === undefined) return false
      const chatState = pane.chat.getState()
      const before = olderPageCursor(chatState.hasMoreBefore, chatState.firstLoadedIndex)
      if (before === null) return false
      const rpc = useAppStore.getState().client()
      try {
        const frame = await rpc.send<TranscriptResult & { session?: string }>({
          type: 'transcript',
          session: path,
          limit: TRANSCRIPT_PAGE_SIZE,
          before,
        })
        if (frame.type === 'result' && frame.ok && frame.session === path) {
          pane.chat.getState().prependOlder(frame)
          return true
        }
      } catch {
        // the pane keeps what it already shows
      }
      return false
    },

    setDraft(path, text) {
      patchPane(path, { draft: text })
    },

    finalizeAll() {
      for (const pane of get().panes) {
        pane.chat.getState().finalize()
      }
      set((state) => ({
        panes: state.panes.map((pane) => ({ ...pane, busy: false })),
      }))
    },
  }

  async function submitCommand(path: string, name: string, argument: string): Promise<void> {
    // A command writes the pane's session: bind a static pane first, like
    // submit does, so the request reaches its own slot.
    const pane = get().panes.find((entry) => entry.path === path)
    if (pane !== undefined && !pane.live) {
      if (!(await bindSession(appHandling(), path))) return
      await loadSnapshot(path)
    }
    // /compact spends tens of seconds inside the summarizer: acknowledge it
    // before the request so the pane is never silent.
    const pendingId =
      name === 'compact'
        ? (get().panes
            .find((entry) => entry.path === path)
            ?.chat.getState()
            .pushCommand(name, argument, null, true) ?? null)
        : null
    let frame: Record<string, unknown>
    try {
      frame = await useAppStore
        .getState()
        .client()
        .send({ type: 'command', name, argument, session: path })
    } catch {
      if (pendingId !== null) withChat(path, (chat) => chat.getState().dropCommand(pendingId))
      return
    }
    const ok = frame.type === 'result' && frame.ok !== false
    const text = ok ? (frame.message as string | null) ?? null : String(frame.reason ?? frame.message ?? 'command failed')
    // /new, /fork, /resume, /retry and friends rebuild the transcript; the
    // pane refetches its own snapshot instead of the shell's. Settle after
    // the refetch: it rebuilds the node stream and would wipe the card.
    if (ok && frame.reset_transcript === true) {
      await loadSnapshot(path)
    }
    withChat(path, (chat) => {
      if (pendingId !== null) chat.getState().settleCommand(pendingId, name, argument, text)
      else chat.getState().pushCommand(name, argument, text)
    })
  }
})

/** One status round for every live pane: the busy dot follows the slot, and
 * a reply that no longer names the pane's session means the slot is gone —
 * the pane goes static rather than showing someone else's run. */
export async function pollPanes(): Promise<void> {
  const panes = usePanesStore
    .getState()
    .panes.filter((pane) => pane.live && pane.loaded)
  if (panes.length === 0) return
  const rpc = useAppStore.getState().client()
  await Promise.all(
    panes.map(async (pane) => {
      try {
        const frame = await rpc.send<Record<string, unknown>>({
          type: 'status',
          session: pane.path,
        })
        if (
          frame.type === 'result' &&
          frame.ok === true &&
          frame.session === pane.path
        ) {
          usePanesStore.setState((state) => ({
            panes: state.panes.map((entry) =>
              entry.path === pane.path
                ? { ...entry, busy: frame.running === true }
                : entry,
            ),
          }))
          noteStatusSnapshot(pane.path, frame.running === true)
          return
        }
      } catch {
        // the slot is unreachable: go static below
      }
      usePanesStore.setState((state) => ({
        panes: state.panes.map((entry) =>
          entry.path === pane.path ? { ...entry, live: false, busy: false } : entry,
        ),
      }))
      noteRunAborted(pane.path)
    }),
  )
}

/** The registry is the frame router's pane sink, from module init: pane
 * events stream, usage rows settle, refusals become inline failure rows. */
setPaneSink({
  hasPane: (session) =>
    session !== null &&
    usePanesStore.getState().panes.some((pane) => pane.path === session),
  applyEvent: (session, event: AgentEventFrame) => {
    if (session === null) return
    const pane = usePanesStore.getState().panes.find((entry) => entry.path === session)
    if (pane === undefined) return
    pane.chat.getState().applyEvent(event)
    if (event.type === 'message_start' && event.message?.role === 'user') {
      usePanesStore.setState((state) => ({
        panes: state.panes.map((entry) =>
          entry.path === session ? { ...entry, busy: true } : entry,
        ),
      }))
    }
    if (event.type === 'agent_end' || event.type === 'turn_end') {
      usePanesStore.setState((state) => ({
        panes: state.panes.map((entry) =>
          entry.path === session ? { ...entry, busy: false } : entry,
        ),
      }))
    }
  },
  applyUsage: (session, usage: Usage | null, turnMs, termination, detail) => {
    if (session === null) return
    const pane = usePanesStore.getState().panes.find((entry) => entry.path === session)
    if (pane === undefined) return
    pane.chat.getState().pushUsage(usage, turnMs, termination, detail)
    pane.chat.getState().finalize()
    usePanesStore.setState((state) => ({
      panes: state.panes.map((entry) =>
        entry.path === session ? { ...entry, busy: false } : entry,
      ),
    }))
  },
  paneFailure: (session, text) => {
    if (session === null) return
    const pane = usePanesStore.getState().panes.find((entry) => entry.path === session)
    if (pane === undefined) return
    pane.chat.getState().pushFailure(text)
    noteRunAborted(session)
    usePanesStore.setState((state) => ({
      panes: state.panes.map((entry) =>
        entry.path === session ? { ...entry, busy: false } : entry,
      ),
    }))
  },
  sessionEnded: () => {
    usePanesStore.getState().finalizeAll()
    clearActivity()
  },
})

/** Test seam: clear the strip and its timer between test files. */
export function resetPanesForTests(): void {
  if (pollTimer !== null) {
    clearInterval(pollTimer)
    pollTimer = null
  }
  usePanesStore.setState({ panes: [] })
}
