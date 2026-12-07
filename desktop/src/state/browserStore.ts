/** Built-in browser panel state & per-run auto-open coordination.
 *
 * Frame payloads (`kind === 'frame'`) NEVER enter this store — they flow
 * directly from `client.onFrame` into `BrowserPanel`'s canvas. Only tiny
 * `state` snapshots and the `prefs.builtin_browser` switch live here. */

import { create } from 'zustand'
import type { RpcClient } from '../rpc/client.ts'
import { useWorkPanelStore } from './stores.ts'

export type BrowserPhase = 'off' | 'starting' | 'live' | 'unavailable'

export interface BrowserDialogState {
  kind: string
  message: string
}

export interface BrowserViewState {
  phase: BrowserPhase
  reason: string | null
  url: string | null
  title: string | null
  takeover: boolean
  waitingCalls: number
  dialog: BrowserDialogState | null
  viewport: { width: number; height: number }
  tempProfile: boolean
}

export const INITIAL_BROWSER_VIEW: BrowserViewState = {
  phase: 'off',
  reason: null,
  url: null,
  title: null,
  takeover: false,
  waitingCalls: 0,
  dialog: null,
  viewport: { width: 1280, height: 800 },
  tempProfile: false,
}

export function parseBrowserViewState(raw: Record<string, unknown>): BrowserViewState {
  const phaseRaw = raw.phase
  const phase: BrowserPhase =
    phaseRaw === 'starting' || phaseRaw === 'live' || phaseRaw === 'unavailable'
      ? phaseRaw
      : 'off'
  const rawVp = raw.viewport as { width?: unknown; height?: unknown } | undefined
  const width = typeof rawVp?.width === 'number' && rawVp.width > 0 ? rawVp.width : 1280
  const height = typeof rawVp?.height === 'number' && rawVp.height > 0 ? rawVp.height : 800
  const rawDialog = raw.dialog as { kind?: unknown; message?: unknown } | null | undefined
  const dialog =
    rawDialog !== null && rawDialog !== undefined && typeof rawDialog === 'object'
      ? {
          kind: typeof rawDialog.kind === 'string' ? rawDialog.kind : 'alert',
          message: typeof rawDialog.message === 'string' ? rawDialog.message : '',
        }
      : null
  return {
    phase,
    reason: typeof raw.reason === 'string' && raw.reason !== '' ? raw.reason : null,
    url: typeof raw.url === 'string' && raw.url !== '' ? raw.url : null,
    title: typeof raw.title === 'string' && raw.title !== '' ? raw.title : null,
    takeover: raw.takeover === true,
    waitingCalls:
      typeof raw.waiting_calls === 'number' && raw.waiting_calls > 0 ? raw.waiting_calls : 0,
    dialog,
    viewport: { width, height },
    tempProfile: raw.temp_profile === true,
  }
}

interface BrowserStoreState {
  view: BrowserViewState
  builtinEnabled: boolean
  applyPending: boolean
  autoOpenedInRun: boolean
  closedByUserInRun: boolean
  applyStateEvent(raw: Record<string, unknown>, opts?: { allowAutoOpen?: boolean }): void
  markUserClosedTab(): void
  resetRunAutoOpen(): void
  resetView(): void
  setPrefState(enabled: boolean, applyPending?: boolean): void
}

export const useBrowserStore = create<BrowserStoreState>((set, get) => ({
  view: INITIAL_BROWSER_VIEW,
  builtinEnabled: true,
  applyPending: false,
  autoOpenedInRun: false,
  closedByUserInRun: false,

  applyStateEvent(raw, opts) {
    const next = parseBrowserViewState(raw)
    const allowAutoOpen = opts?.allowAutoOpen === true
    const { autoOpenedInRun, closedByUserInRun } = get()
    const shouldAutoOpen =
      allowAutoOpen &&
      (next.phase === 'starting' || next.phase === 'live') &&
      !autoOpenedInRun &&
      !closedByUserInRun

    set({
      view: next,
      ...(shouldAutoOpen ? { autoOpenedInRun: true } : {}),
    })

    if (shouldAutoOpen) {
      const panel = useWorkPanelStore.getState()
      const alreadyVisible =
        panel.open && !panel.homeOpen && panel.activeId === 'browser'
      if (!alreadyVisible) {
        panel.showTab('browser')
      }
    }
  },

  markUserClosedTab() {
    set({ closedByUserInRun: true })
  },

  resetRunAutoOpen() {
    set({ autoOpenedInRun: false, closedByUserInRun: false, applyPending: false })
  },

  resetView() {
    set({ view: INITIAL_BROWSER_VIEW })
  },

  setPrefState(enabled, applyPending = false) {
    set({ builtinEnabled: enabled, applyPending })
  },
}))

export async function loadBuiltinBrowserPref(client: RpcClient): Promise<boolean> {
  const frame = await client.send<{ type?: string; ok?: boolean; prefs?: Record<string, unknown> }>({
    type: 'prefs',
  })
  if (frame.type === 'result' && frame.ok && frame.prefs && typeof frame.prefs.builtin_browser === 'boolean') {
    useBrowserStore.getState().setPrefState(frame.prefs.builtin_browser, false)
    return frame.prefs.builtin_browser
  }
  return useBrowserStore.getState().builtinEnabled
}

export async function setBuiltinBrowserPref(
  client: RpcClient,
  enabled: boolean,
): Promise<{ enabled: boolean; applyPending: boolean }> {
  const frame = await client.send<{
    type?: string
    ok?: boolean
    prefs?: Record<string, unknown>
    apply_pending?: boolean
  }>({
    type: 'set_pref',
    name: 'builtin_browser',
    value: enabled,
  })
  const appliedVal =
    frame.type === 'result' && frame.ok && typeof frame.prefs?.builtin_browser === 'boolean'
      ? frame.prefs.builtin_browser
      : enabled
  const pending = frame.apply_pending === true
  useBrowserStore.getState().setPrefState(appliedVal, pending)
  return { enabled: appliedVal, applyPending: pending }
}
