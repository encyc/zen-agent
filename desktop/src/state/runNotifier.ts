/** The OS-level "run finished" notification.
 *
 * A run's end is announced by the agent's own stream (`agent_end`) and by the
 * prompt reply; both can land within a few seconds of each other, and a queued
 * follow-up or a goal continuation starts the next run immediately after the
 * previous one settles. The notice is therefore *scheduled*: a short settle
 * window absorbs the gap, a new start cancels it, and only a quiet run end
 * reaches the system. Nothing is shown while the person is already looking at
 * the app.
 *
 * This module is deliberately Node-loadable: the Tauri plugin is imported
 * lazily inside the sender, and tests install their own sender/probe through
 * the seams below. */

import { translate, type Locale, type MessageKey } from '../i18n/messages.ts'
import { useSessionStore, useSettingsStore } from './stores.ts'

/** How long a settled run waits for a possible successor before it counts as
 * the end of the burst. */
export const RUN_SETTLE_MS = 1200

export interface RunNote {
  title: string
  body: string
}

type Sender = (note: RunNote) => Promise<unknown>
type FocusProbe = () => boolean

interface PendingNotice {
  timer: ReturnType<typeof setTimeout>
  termination: string | null
}

const pending = new Map<string, PendingNotice>()
let sender: Sender | null = null
let focusProbe: FocusProbe | null = null
let permissionAsked = false

/** Granted copy for the endings worth naming; an unknown termination keeps
 * its wire token so the reason is never silently dropped. */
const REASON_KEYS: Record<string, MessageKey> = {
  error: 'notify.reason.error',
  aborted: 'notify.reason.aborted',
  interrupted: 'notify.reason.interrupted',
  loop_detected: 'usage.termination.loop_detected',
}

/** True while the person is in the app: a visible, focused window. A hidden
 * window (close to the tray) or another app in front counts as away. */
export function appInForeground(): boolean {
  if (focusProbe !== null) return focusProbe()
  if (typeof document === 'undefined') return true
  if (document.visibilityState === 'hidden') return false
  return typeof document.hasFocus === 'function' ? document.hasFocus() : true
}

/** A detached session window shares the sidecar but is not the notification
 * owner: the main window sees the same run's events and is the one place a
 * per-run notice is issued from. */
function isDetachedWindow(): boolean {
  if (typeof window === 'undefined') return false
  try {
    return new URLSearchParams(window.location.search).get('boot') === 'session'
  } catch {
    return false
  }
}

function displayTitle(session: string): string {
  const row = useSessionStore.getState().sessions.find((entry) => entry.path === session)
  const title = row?.title || row?.name || ''
  return title !== '' ? title : session.split('/').pop() || session
}

/** The note for one settled run; pure so the copy is testable without a
 * webview. `termination` is `null` when the end carried no verdict (an older
 * runtime) — treated as a normal finish. */
export function runFinishedNote(
  session: string,
  termination: string | null,
  locale: Locale,
): RunNote {
  const title = translate(locale, 'notify.runDoneTitle')
  const name = displayTitle(session)
  if (termination === null || termination === 'stop') {
    return { title, body: translate(locale, 'notify.runDoneBody', { title: name }) }
  }
  const reasonKey = REASON_KEYS[termination]
  const reason = reasonKey === undefined ? termination : translate(locale, reasonKey)
  return {
    title,
    body: translate(locale, 'notify.runStoppedBody', { title: name, reason }),
  }
}

/** Schedule the notice for a run that just settled. Replacing an existing
 * timer keeps one notice per session per quiet period; a run that starts
 * before the timer fires cancels it (`cancelRunFinished`). */
export function scheduleRunFinished(session: string, termination: string | null): void {
  if (session === '' || isDetachedWindow()) return
  if (!useSettingsStore.getState().runNotifications) return
  const existing = pending.get(session)
  if (existing !== undefined) clearTimeout(existing.timer)
  const timer = setTimeout(() => {
    pending.delete(session)
    void deliver(session, termination)
  }, RUN_SETTLE_MS)
  pending.set(session, { timer, termination })
}

/** A run started again: the settled burst continues, so no notice. */
export function cancelRunFinished(session: string): void {
  const existing = pending.get(session)
  if (existing === undefined) return
  clearTimeout(existing.timer)
  pending.delete(session)
}

/** Drop every scheduled notice (the sidecar died, the window went away). */
export function clearRunFinished(): void {
  for (const entry of pending.values()) clearTimeout(entry.timer)
  pending.clear()
}

async function deliver(session: string, termination: string | null): Promise<void> {
  const settings = useSettingsStore.getState()
  if (!settings.runNotifications) return
  if (appInForeground()) return
  const note = runFinishedNote(session, termination, settings.locale)
  try {
    await (sender ?? sendViaPlugin)(note)
  } catch {
    // A notification is a courtesy: a denied permission or a shell without
    // the plugin must not surface as an app error.
  }
}

async function sendViaPlugin(note: RunNote): Promise<boolean> {
  if (typeof window === 'undefined' || !('__TAURI_INTERNALS__' in window)) return false
  const [{ isTauri }, plugin] = await Promise.all([
    import('@tauri-apps/api/core'),
    import('@tauri-apps/plugin-notification'),
  ])
  if (!isTauri()) return false
  // Never raise the permission prompt from the background: the grant happens
  // on a foreground run start or from the settings toggle. A notice that finds
  // no permission is simply dropped.
  if (!(await plugin.isPermissionGranted())) return false
  plugin.sendNotification({ title: note.title, body: note.body })
  return true
}

/** Ask for the OS permission once, while the person is in the app (first run
 * start, or the settings toggle). Later notices never raise a prompt from the
 * background. Returns whether notifications can be sent. */
export async function ensureRunNotificationPermission(): Promise<boolean> {
  if (permissionAsked) return false
  if (typeof window === 'undefined' || !('__TAURI_INTERNALS__' in window)) return false
  permissionAsked = true
  try {
    const [{ isTauri }, plugin] = await Promise.all([
      import('@tauri-apps/api/core'),
      import('@tauri-apps/plugin-notification'),
    ])
    if (!isTauri()) return false
    if (await plugin.isPermissionGranted()) return true
    return (await plugin.requestPermission()) === 'granted'
  } catch {
    return false
  }
}

// ---- test seams ------------------------------------------------------------

/** Install a scripted sender (node tests, no webview). */
export function _setRunNotificationSender(next: Sender | null): void {
  sender = next
}

/** Install a focus probe (node tests, no document). */
export function _setForegroundProbe(next: FocusProbe | null): void {
  focusProbe = next
}

/** Deliver every scheduled notice now, ignoring the settle window. Node tests
 * use this instead of sleeping; focus and the setting still apply. */
export async function _flushRunFinishedForTests(): Promise<void> {
  const entries = [...pending.entries()]
  pending.clear()
  await Promise.all(
    entries.map(([session, entry]) => {
      clearTimeout(entry.timer)
      return deliver(session, entry.termination)
    }),
  )
}

/** Reset module state between test files. */
export function _resetRunNotifierForTests(): void {
  clearRunFinished()
  sender = null
  focusProbe = null
  permissionAsked = false
}
