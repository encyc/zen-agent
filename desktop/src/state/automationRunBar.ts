/** The composer run bar's pure lookup: null unless the open session carries a
 * live automation round (Review Focus 3). */

import type { AutomationTaskView } from '../rpc/types.ts'
import { inFlightSessions, type InFlightRun } from './automationsStore.ts'

export interface RunBarState {
  title: string
  runNumber: number
  elapsedS: number
  taskId: string
  runId: string
}

/** Null unless the open session has a live run (Review Focus 3). */
export function runBarState(
  tasks: AutomationTaskView[],
  currentPath: string,
  now: number,
): RunBarState | null {
  const map: Record<string, InFlightRun> = inFlightSessions(tasks)
  const live = map[currentPath]
  if (live === undefined) return null
  return {
    title: live.title,
    runNumber: live.runNumber,
    elapsedS: Math.max(0, Math.floor(now - live.startedAt)),
    taskId: live.taskId,
    runId: live.runId,
  }
}

