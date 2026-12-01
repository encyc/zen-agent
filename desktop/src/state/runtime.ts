/** Mutable singletons shared by the store slices.
 *
 * These were module-level `let`s in `appStore.ts`. A module cannot assign to
 * an imported binding, so once the actions live in separate files the mutable
 * state has to travel with them: one object every slice imports, no logic. */

import type { RpcClient } from '../rpc/client.ts'
import { PaneCache } from './projectPanes.ts'

export const runtime = {
  client: null as RpcClient | null,
  pollTimer: null as ReturnType<typeof setInterval> | null,
  statusInFlight: false,
  /** One older-page fetch at a time: the scroll handler can fire repeatedly. */
  olderInFlight: false,
  /** Frame listeners register once per process: connect() may run again after
   * an exit, and stacked handlers would duplicate every node in the chat. */
  wired: false,
  /** Transcript panes kept across project switches (pi-desktop's retained
   * panes; three covers the usual back-and-forth). */
  paneCache: new PaneCache(),
}

/** Test seam: drop the client singleton so a new bridge (and fresh wiring)
 * is picked up by the next `client()` call. */
export function resetClientForTests(): void {
  runtime.client = null
}
