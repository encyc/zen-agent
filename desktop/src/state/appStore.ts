/** Orchestrator: composes the app store from its slices and re-exports the
 * entry points other modules already import.
 *
 * The slices own the state and actions; this file is assembly only, and stays
 * far under the line budget. Wiring follows the same no-cycle rule as
 * `frameRouter.ts` and `viewSwitch.ts`: no slice imports this module. */

import { create } from 'zustand'
import type { AppState } from './appTypes.ts'
import { connectionSlice } from './connectionSlice.ts'
import { catalogSlice } from './catalogSlice.ts'
import { transcriptSlice } from './transcriptSlice.ts'
import { turnSlice } from './turnSlice.ts'
import { sessionOpsSlice } from './sessionOpsSlice.ts'
import { projectOpsSlice } from './projectOpsSlice.ts'

export type {
  ConnectionState,
  ExportFormat,
  FetchProviderModelsInput,
  McpLayer,
  McpServerInput,
  ProviderSaveInput,
} from './appTypes.ts'
export { resetClientForTests as _resetClientForTests } from './runtime.ts'

export const useAppStore = create<AppState>()((...a) => ({
  ...connectionSlice(...a),
  ...catalogSlice(...a),
  ...transcriptSlice(...a),
  ...turnSlice(...a),
  ...sessionOpsSlice(...a),
  ...projectOpsSlice(...a),
}))
