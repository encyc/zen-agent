/** The live rows of one subagent panel, keyed by the `task` call id.
 *
 * A panel opens an entry when it mounts and takes one snapshot (the backfill).
 * From then on it paints *pushed* patches — one per visible change the child
 * makes — so the child's prose streams instead of arriving once per poll.
 *
 * Two rules keep the stream and the snapshot from stepping on each other:
 *
 * - patches that land while a snapshot is in flight are buffered and replayed
 *   on top of it, so the snapshot can never roll a delta back;
 * - each patch carries a per-call `seq`, and the snapshot names the last seq
 *   it already folded in, so a buffered patch the snapshot also contains is
 *   dropped instead of applied twice.
 *
 * The slow reconcile poll stays as the safety net (a stalled stream, an
 * evicted watch, a full buffer): it merges by row id, which is idempotent.
 */

import { useCallback, useSyncExternalStore } from 'react'
import type {
  MessageView,
  SubagentEventFrame,
  SubagentPatch,
  ToolCallView,
} from '../rpc/types.ts'
import type { SubagentPage } from './subagentPage.ts'

export type SubagentRow = MessageView | ToolCallView

/** Patches buffered while one snapshot is in flight; beyond this the replay
 *  itself would cost more than the reconcile poll it replaces. */
const MAX_BUFFERED = 2000

/** Children whose rows are kept after their panel closes (tab switches reuse
 *  them; an unfocused entry is dropped, a mounted one never is). */
const MAX_ENTRIES = 8

interface Entry {
  /** Render-ready rows, replaced (never mutated) on every visible change. */
  views: SubagentRow[]
  /** False until a snapshot or a patch landed: the panel says "loading". */
  loaded: boolean
  index: Map<string, number>
  /** Non-null while a snapshot is in flight: patches queue instead of apply. */
  pending: { seq: number; patch: SubagentPatch }[] | null
  /** Settled: the panel takes one last snapshot and then stops listening. */
  ended: boolean
  /** Applied-patch counter: a merge that raced a patch is skipped by the
   *  caller, because the live rows are already ahead of it. */
  revision: number
  listeners: Set<() => void>
}

const entries = new Map<string, Entry>()
const empty: SubagentRow[] = []

function entryOf(callId: string): Entry {
  let entry = entries.get(callId)
  if (entry === undefined) {
    entry = {
      views: empty,
      loaded: false,
      index: new Map(),
      pending: null,
      ended: false,
      revision: 0,
      listeners: new Set(),
    }
    entries.set(callId, entry)
    evict(entry)
  }
  return entry
}

/** Drop the oldest entries nobody is painting any more. */
function evict(keep: Entry): void {
  for (const [key, entry] of entries) {
    if (entries.size <= MAX_ENTRIES) return
    if (entry === keep || entry.listeners.size > 0) continue
    entries.delete(key)
  }
}

function keyOf(row: SubagentRow): string | null {
  return typeof row.id === 'string' && row.id !== '' ? row.id : null
}

function reindex(entry: Entry): void {
  entry.index = new Map()
  entry.views.forEach((row, at) => {
    const key = keyOf(row)
    if (key !== null) entry.index.set(key, at)
  })
}

function notify(entry: Entry): void {
  for (const listener of entry.listeners) listener()
}

function applyOne(entry: Entry, patch: SubagentPatch): void {
  entry.loaded = true
  switch (patch.op) {
    case 'reset': {
      entry.views = empty
      entry.index = new Map()
      return
    }
    case 'append': {
      const key = keyOf(patch.view)
      if (key !== null && entry.index.has(key)) {
        // Replayed after a snapshot that already carries the row: patch it in
        // place rather than stacking a duplicate.
        entry.views = entry.views.map((row) =>
          keyOf(row) === key ? patch.view : row,
        )
        return
      }
      entry.views = [...entry.views, patch.view]
      if (key !== null) entry.index.set(key, entry.views.length - 1)
      return
    }
    case 'replace': {
      const key = keyOf(patch.view)
      const at = key === null ? undefined : entry.index.get(key)
      if (at === undefined) {
        entry.views = [...entry.views, patch.view]
        if (key !== null) entry.index.set(key, entry.views.length - 1)
        return
      }
      const views = [...entry.views]
      views[at] = patch.view
      entry.views = views
      return
    }
    case 'delta': {
      const at = entry.index.get(patch.id)
      if (at === undefined) return
      const row = entry.views[at]
      if (row.kind !== 'assistant') return
      const views = [...entry.views]
      views[at] =
        patch.field === 'thinking'
          ? { ...row, thinking: (row.thinking ?? '') + patch.delta }
          : { ...row, text: row.text + patch.delta }
      entry.views = views
      return
    }
    case 'drop': {
      const at = entry.index.get(patch.id)
      if (at === undefined) return
      entry.views = entry.views.filter((_, index) => index !== at)
      reindex(entry)
      return
    }
    case 'end': {
      entry.ended = true
    }
  }
}

/** Apply one pushed patch (ignored for a call id no panel has opened). */
export function applySubagentFrame(frame: SubagentEventFrame): void {
  const entry = entries.get(frame.call_id)
  if (entry === undefined) return
  if (entry.pending !== null) {
    if (entry.pending.length < MAX_BUFFERED) {
      entry.pending.push({ seq: frame.seq, patch: frame.patch })
    }
    return
  }
  entry.revision += 1
  applyOne(entry, frame.patch)
  notify(entry)
}

/** A panel is mounting (or re-mounting): buffer patches until its snapshot
 *  lands, and clear the previous run's settled flag. */
export function openSubagent(callId: string): void {
  const entry = entryOf(callId)
  // Re-opening is the freshest use: move it to the back of the eviction queue.
  entries.delete(callId)
  entries.set(callId, entry)
  entry.pending = []
  entry.ended = false
}

/** Land a snapshot: its rows win, then the patches it does not contain are
 *  replayed on top (the ones buffered while it was in flight). */
export function commitSubagentSnapshot(
  callId: string,
  page: SubagentPage<SubagentRow>,
  patchSeq = 0,
): void {
  const entry = entryOf(callId)
  const buffered = entry.pending ?? []
  entry.pending = null
  entry.views = [...(page.transcript ?? [])]
  entry.loaded = true
  reindex(entry)
  for (const item of buffered) {
    if (item.seq <= patchSeq) continue
    applyOne(entry, item.patch)
  }
  notify(entry)
}

/** The snapshot never arrived: keep what the patches already built. */
export function abandonSubagentSnapshot(callId: string): void {
  const entry = entries.get(callId)
  if (entry === undefined) return
  const buffered = entry.pending ?? []
  entry.pending = null
  for (const item of buffered) applyOne(entry, item.patch)
  notify(entry)
}

/** Land a reconcile page (already merged by the caller, who also proved no
 *  patch raced it). Ignored while a snapshot is in flight: that snapshot is
 *  the authoritative one. */
export function setSubagentRows(callId: string, views: SubagentRow[]): void {
  const entry = entryOf(callId)
  if (entry.pending !== null || entry.views === views) return
  entry.views = views
  entry.loaded = true
  reindex(entry)
  notify(entry)
}

/** Applied patches so far: a merge captured before a request is stale once
 *  this moves, and the live rows must win. */
export function subagentRevision(callId: string): number {
  return entries.get(callId)?.revision ?? 0
}

export function subagentEnded(callId: string): boolean {
  return entries.get(callId)?.ended === true
}

function subscribeSubagent(callId: string, listener: () => void): () => void {
  const entry = entryOf(callId)
  entry.listeners.add(listener)
  return () => {
    entry.listeners.delete(listener)
  }
}

/** The rows a panel would paint right now; `null` until the first snapshot
 *  or patch lands (the panel shows its loading state). */
export function subagentRows(callId: string): SubagentRow[] | null {
  const entry = entries.get(callId)
  return entry === undefined || !entry.loaded ? null : entry.views
}

function endedOf(callId: string): boolean {
  return entries.get(callId)?.ended === true
}

/** The panel's rows; `null` until its first snapshot lands. */
export function useSubagentRows(callId: string): SubagentRow[] | null {
  const subscribe = useCallback(
    (listener: () => void) => subscribeSubagent(callId, listener),
    [callId],
  )
  const snapshot = useCallback(() => subagentRows(callId), [callId])
  return useSyncExternalStore(subscribe, snapshot)
}

/** True once the child settled: the panel takes one final snapshot. */
export function useSubagentEnded(callId: string): boolean {
  const subscribe = useCallback(
    (listener: () => void) => subscribeSubagent(callId, listener),
    [callId],
  )
  const snapshot = useCallback(() => endedOf(callId), [callId])
  return useSyncExternalStore(subscribe, snapshot)
}

/** Forget every entry (tests, and a hard session reset). */
export function resetSubagentLive(): void {
  entries.clear()
}
