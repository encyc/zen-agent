/** The turn lane: prompt, steer, follow-up, cancel, approvals and the command
 * surface. The prompt/steer split mirrors the TUI composer: Enter while busy
 * steers, and Esc cancels.
 *
 * Extracted from `appStore.ts` (that file may only shrink under the
 * architecture budget); the refusal branch below is what
 * `tests/errorWiring.test.ts` pins. */

import type { StateCreator } from 'zustand'
import type { AppState } from './appTypes.ts'
import { appHooks } from './appTypes.ts'
import { savePref } from './prefs.ts'
import { bindSession, resumeInto, sendForView } from './viewSwitch.ts'
import { flushPrimaryDeltas, handleResultFrame } from './frameRouter.ts'
import { frameBelongsTo, frameSessionBelongsTo } from '../rpc/frames.ts'
import { useChatStore } from './chatStore.ts'
import { noteRunAborted, noteRunSettled, noteRunSubmitted } from './sessionActivity.ts'
import {
  useApprovalStore,
  useAskStore,
  useComposerStore,
  useNoticeStore,
  useSessionStore,
  useSettingsStore,
  useWorkPanelStore,
} from './stores.ts'

type TurnSlice = Pick<
  AppState,
  | 'submit'
  | 'followUp'
  | 'steer'
  | 'cancel'
  | 'approve'
  | 'resolveAsk'
  | 'runCommand'
  | 'setModel'
  | 'setMode'
  | 'setThinking'
>

/** A refused bind puts the composer back exactly as it was: text ahead of
 * anything typed since, image paths reattached. */
function putDraftBack(text: string, imagePaths: string[]): void {
  const composer = useComposerStore.getState()
  composer.setDraft(composer.draft === '' ? text : `${text}\n${composer.draft}`)
  composer.addImages(imagePaths)
}

export const turnSlice: StateCreator<AppState, [], [], TurnSlice> = (set, get) => ({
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
    // The dot follows the submit, not the first status poll; a refusal below
    // takes it back without announcing a finish. The reply — not the streamed
    // agent_end — is what keeps it lit through queued follow-ups and
    // auto-compaction and then settles the row.
    const target = path ?? useSessionStore.getState().currentPath
    noteRunSubmitted(target)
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
      if (frame.type === 'error') noteRunAborted(target)
      if (frame.type === 'result' && 'termination' in frame && 'usage' in frame) {
        noteRunSettled(target, (frame.termination as string | null) ?? null, { reply: true })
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
      noteRunAborted(target)
    }
  },

  async followUp(text) {
    const trimmed = text.trim()
    if (!trimmed) return
    const composer = useComposerStore.getState()
    const images = composer.images
    composer.setDraft('')
    composer.clearImages()
    const payload: Record<string, unknown> = { type: 'follow_up', text: trimmed }
    // Attached images ride the follow-up; the server parks an image-bearing
    // message in the queue lane (the continuation channel is text-only), so
    // dropping them here would lose a pasted screenshot sent mid-run.
    if (images.length > 0) payload.images = images.map((image) => image.path)
    const frame = await sendForView(appHooks(get, set), payload)
    if (frame === null || frame.type === 'error') {
      // Nothing landed: hand the line back to the composer exactly as it was.
      putDraftBack(trimmed, images.map((image) => image.path))
    }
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
    flushPrimaryDeltas()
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
    // A long command (/compact streams a summary for tens of seconds) can
    // outlive the view: only the conversation it was sent to may adopt the
    // answer. Otherwise a completed compaction would yank the person back
    // from the session they switched to while it ran.
    const viewAtSend = useSessionStore.getState().currentPath
    // /compact spends tens of seconds inside the summarizer. The card lands
    // before the request so the command is never silent, then settles with
    // the answer in place.
    const pendingId = name === 'compact'
      ? useChatStore.getState().pushCommand(name, argument, null, true)
      : null
    const frame = await sendForView(appHooks(get, set), { type: 'command', name, argument })
    if (frame === null) {
      if (pendingId !== null) useChatStore.getState().dropCommand(pendingId)
      return
    }
    // A refused command prints on its own card below; routing the same frame
    // through `handleResultFrame` would raise the banner too and show one
    // failure twice. The card is the notice.
    if (frame.type !== 'result' || !frame.ok) {
      const message =
        frame.type === 'error' ? String(frame.message ?? 'command failed') : String(frame.reason ?? 'command failed')
      if (pendingId !== null) useChatStore.getState().settleCommand(pendingId, name, argument, message)
      else useChatStore.getState().pushCommand(name, argument, message)
      void get().refreshStatus()
      return
    }
    handleResultFrame(frame, { set, get })
    const message = typeof frame.message === 'string' ? frame.message : null
    // Whether the person is still on the conversation this command was sent
    // to. A long command (/compact streams a summary for tens of seconds)
    // can outlive the view, and its card must not land in whatever pane is
    // on screen when it finally answers.
    const stayed = useSessionStore.getState().currentPath === viewAtSend
    if (frame.screen === 'memory-manager') {
      useWorkPanelStore.getState().showTab('memory')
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
      await get().refreshSessions(stayed ? { adopt: true } : {})
      if (stayed) await get().refreshTranscript()
    }
    // The card lands after the refresh: `loadSnapshot` rebuilds the node
    // stream from the server transcript, so a card pushed before it is wiped
    // in the same tick. A skill turn projects its own card from the streamed
    // message.
    if (stayed && !name.startsWith('skill:') && frame.screen !== 'memory-manager') {
      if (pendingId !== null) useChatStore.getState().settleCommand(pendingId, name, argument, message)
      else useChatStore.getState().pushCommand(name, argument, message)
    } else if (pendingId !== null) {
      useChatStore.getState().dropCommand(pendingId)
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
})
