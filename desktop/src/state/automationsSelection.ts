/** What the Automations center is showing: one task's profile, or the create
 * form. The list that chooses it lives in the panel beside the rail and the
 * profile lives in the page, so the choice cannot be either one's own state.
 * It survives a fold (the panel keeps its rows mounted) and is cleared when
 * the destination is left, as the board's own choice used to be. */

import { create } from 'zustand'

export type AutomationsSelection =
  | { kind: 'task'; taskId: string }
  | { kind: 'new'; templateId: string | undefined }

interface AutomationsSelectionState {
  selection: AutomationsSelection | null
  openTask(taskId: string): void
  startCreate(templateId?: string): void
  close(): void
}

export const useAutomationsSelection = create<AutomationsSelectionState>((set) => ({
  selection: null,
  openTask: (taskId) => set({ selection: { kind: 'task', taskId } }),
  startCreate: (templateId) => set({ selection: { kind: 'new', templateId } }),
  close: () => set({ selection: null }),
}))
