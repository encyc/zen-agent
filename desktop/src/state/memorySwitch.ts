/** The memory switch, GUI side.
 *
 * The server resolves the switch from three layers (flag, local pref, the
 * project's committed `[memory] enabled`), so the panel must show WHICH layer
 * decided: a project that commits `enabled = true` while this machine
 * overrides it to `false` would otherwise look like a project that simply
 * never opted in. Pure helpers live here so they can be tested without a DOM.
 *
 * Run with `node --test tests/memorySwitch.test.ts`.
 */

import type { MessageKey } from '../i18n/messages'

export interface MemoryState {
  enabled: boolean
  /** "flag" | "pref" | "project" | "default" — the layer that decided. */
  source: string
  entries: number
}

export interface MemoryStateView {
  on: boolean
  sourceKey: MessageKey
  entries: number
  /** Non-null only when there is something the person needs to understand. */
  notice: MessageKey | null
}

const SOURCE_LABELS: Record<string, MessageKey> = {
  flag: 'settings.memorySource.flag',
  pref: 'settings.memorySource.pref',
  project: 'settings.memorySource.project',
  default: 'settings.memorySource.default',
}

/** Which notice key this surface shows when memory is off with notes on disk.
 * The panel and the settings page word it differently, so the caller picks. */
export type MemoryNoticeKey = 'settings.memoryOffWithEntries' | 'panel.memory.offNotice'

/** Map the server's state onto what the panel renders. */
export function describeMemoryState(
  state: MemoryState,
  notice: MemoryNoticeKey = 'settings.memoryOffWithEntries',
): MemoryStateView {
  const view: MemoryStateView = {
    on: state.enabled,
    sourceKey: SOURCE_LABELS[state.source] ?? SOURCE_LABELS.default,
    entries: state.entries,
    notice: null,
  }
  // Off with notes on disk is the state that reads as data loss: name it, and
  // say the notes are still there.
  if (!state.enabled && state.entries > 0) {
    view.notice = notice
  }
  return view
}

/** The nudge to show when the switch is ON: tools alone do not make the model
 * use memory, so the panel points at the one place that does — a line in the
 * project's AGENTS.md, which reaches the prompt through context_files. */
export function agentsMdNudge(state: MemoryState): MessageKey | null {
  return state.enabled ? 'settings.memoryAgentsMdHint' : null
}

/** Per-project switch rows, keyed by canonical root, for the project list.
 * A project the server has not answered for yet is simply absent: rendering a
 * guessed "off" would show a switch in the wrong position. */
export type MemoryByRoot = Record<string, MemoryState>

export function memoryForRoot(
  map: MemoryByRoot,
  root: string,
): MemoryState | null {
  return map[root] ?? null
}

/** Merge one `memory_state` reply in, keyed by the root the server echoes. */
export function withMemoryState(
  map: MemoryByRoot,
  state: MemoryState & { root: string },
): MemoryByRoot {
  return { ...map, [state.root]: { enabled: state.enabled, source: state.source, entries: state.entries } }
}
