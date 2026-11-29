/** Which view a session is showing: the conversation or its trace.
 *
 * Keyed by session path rather than held globally, because the pane strip can
 * show several sessions at once and each one keeps its own view: reading a
 * trace in one pane must not flip the conversation in another. Nothing is
 * persisted — a fresh launch should open on the conversation. */

import { create } from 'zustand'

export type ViewMode = 'chat' | 'trace'

interface ViewModeState {
  /** session path → its chosen view; absent means chat. */
  modes: Record<string, ViewMode>
  mode(path: string | null | undefined): ViewMode
  /** True while this session is on the chat tab. The trace tab is read-only,
   * so the composer hides there: an input that cannot send anything must not
   * sit under it pretending to. */
  composable(path: string | null | undefined): boolean
  setMode(path: string, mode: ViewMode): void
}

export const useViewModeStore = create<ViewModeState>((set, get) => ({
  modes: {},
  mode(path) {
    if (path === null || path === undefined || path === '') return 'chat'
    return get().modes[path] ?? 'chat'
  },
  composable(path) {
    return get().mode(path) === 'chat'
  },
  setMode(path, mode) {
    set((state) => ({ modes: { ...state.modes, [path]: mode } }))
  },
}))
