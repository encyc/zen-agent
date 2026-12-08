/** The `prefs.desktop_charts` switch and its RPC round-trip.
 *
 * Same shape as `browserStore`'s builtin-browser pref: the store holds only
 * the tiny switch state, the module functions own the wire frames, and the
 * backend's `_BOOL_PREFS` default (`true`) is mirrored here so the switch
 * reads sensibly before the first `prefs` answer lands. A failed save leaves
 * the store untouched — the Settings switch falls back visually on its own,
 * which is the rollback. */

import { create } from 'zustand'
import type { RpcClient } from '../rpc/client.ts'

interface DesktopChartsState {
  enabled: boolean
  /** True while a slot is mid-turn and the flip applies when it ends. */
  applyPending: boolean
  setPrefState(enabled: boolean, applyPending: boolean): void
}

export const useDesktopChartsStore = create<DesktopChartsState>((set) => ({
  enabled: true,
  applyPending: false,
  setPrefState: (enabled, applyPending) => set({ enabled, applyPending }),
}))

export async function loadDesktopChartsPref(client: RpcClient): Promise<boolean> {
  const frame = await client.send<{
    type?: string
    ok?: boolean
    prefs?: Record<string, unknown>
  }>({ type: 'prefs' })
  if (
    frame.type === 'result' &&
    frame.ok &&
    frame.prefs &&
    typeof frame.prefs.desktop_charts === 'boolean'
  ) {
    useDesktopChartsStore.getState().setPrefState(frame.prefs.desktop_charts, false)
    return frame.prefs.desktop_charts
  }
  return useDesktopChartsStore.getState().enabled
}

export async function setDesktopChartsPref(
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
    name: 'desktop_charts',
    value: enabled,
  })
  const prefs = frame.type === 'result' && frame.ok ? frame.prefs : undefined
  const applied =
    prefs && typeof prefs.desktop_charts === 'boolean'
      ? prefs.desktop_charts
      : useDesktopChartsStore.getState().enabled
  const pending = frame.type === 'result' && frame.ok === true && frame.apply_pending === true
  useDesktopChartsStore.getState().setPrefState(applied, pending)
  return { enabled: applied, applyPending: pending }
}
