/** The timing overview's projection: ledger rows in, three-lane spans out.
 *
 * Four modes, matching dsh's Trajectory overview. `sequence` is the default
 * because it answers "how much happened" without needing any clock, which is
 * the one thing an older whole-second session can still tell you honestly. */

import type { TrajectoryCell, TrajectoryTurn } from './project.ts'

export type TimelineMode = 'sequence' | 'duration' | 'time' | 'actual'

export interface TimelineSpan {
  /** The ledger cell this span stands for (its index in the snapshot). */
  index: number
  start: number
  end: number
  /** 0 = input/context, 1 = model, 2 = tools. */
  lane: 0 | 1 | 2
  kind: TrajectoryCell['kind']
  isError: boolean
}

export interface TimelineModel {
  start: number
  end: number
  spans: TimelineSpan[]
}

export interface TimeRange {
  start: number
  end: number
}

function laneFor(kind: TrajectoryCell['kind']): 0 | 1 | 2 {
  if (kind === 'tool') return 2
  if (kind === 'assistant') return 1
  return 0
}

function orderedCells(turns: readonly TrajectoryTurn[]): TrajectoryCell[] {
  return turns.flatMap((turn) => turn.groups.flatMap((group) => group.cells))
}

function sequenceSpan(cell: TrajectoryCell, position: number): TimelineSpan {
  return {
    index: cell.index,
    start: position,
    end: position + 1,
    lane: laneFor(cell.kind),
    kind: cell.kind,
    isError: cell.isError,
  }
}

/** Recorded-duration mode: zero-width start marks unless a duration exists. */
function durationSpan(cell: TrajectoryCell, start: number): TimelineSpan {
  return {
    index: cell.index,
    start,
    end: start + Math.max(0, cell.durationMs ?? 0),
    lane: laneFor(cell.kind),
    kind: cell.kind,
    isError: cell.isError,
  }
}

/**
 * Project the ledger into the overview.
 *
 * `actual` keeps the real idle gaps between records; `time` closes them, so a
 * long pause does not flatten everything else into a sliver. A cell with no
 * clock simply has no span in either timed mode — the ledger still shows its
 * row and its duration, which is the honest half of what is known.
 */
export function deriveTimeline(
  turns: readonly TrajectoryTurn[],
  mode: TimelineMode = 'sequence',
): TimelineModel | null {
  const cells = orderedCells(turns)
  if (cells.length === 0) return null

  if (mode === 'sequence') {
    const spans = cells.map((cell, position) => sequenceSpan(cell, position))
    return { start: 0, end: spans.length, spans }
  }

  if (mode === 'duration') {
    let cursor = 0
    const spans: TimelineSpan[] = []
    for (const cell of cells) {
      const span = durationSpan(cell, cursor)
      // Equal widths for the starts so the eye reads order, not elapsed time.
      cursor += 1 + Math.max(0, cell.durationMs ?? 0)
      spans.push(span)
    }
    return { start: 0, end: Math.max(1, cursor), spans }
  }

  const timed = cells.filter((cell) => cell.startedAt !== null)
  if (timed.length === 0) return null

  const spans: TimelineSpan[] = []
  let removedIdle = 0
  let coveredUntil: number | null = null
  const sorted = [...timed].sort(
    (left, right) => (left.startedAt ?? 0) - (right.startedAt ?? 0),
  )
  const shiftByIndex = new Map<number, number>()
  for (const cell of sorted) {
    const start = cell.startedAt as number
    if (mode === 'time' && coveredUntil !== null && start > coveredUntil) {
      removedIdle += start - coveredUntil
    }
    shiftByIndex.set(cell.index, removedIdle)
    const end = start + Math.max(0, cell.durationMs ?? 0)
    coveredUntil = coveredUntil === null ? end : Math.max(coveredUntil, end)
  }

  for (const cell of cells) {
    const start = cell.startedAt
    if (start === null) continue
    const shift = shiftByIndex.get(cell.index) ?? 0
    spans.push({
      ...durationSpan(cell, start - shift),
    })
  }

  if (spans.length === 0) return null
  return {
    start: Math.min(...spans.map((span) => span.start)),
    end: Math.max(...spans.map((span) => span.end)),
    spans,
  }
}

/** Every record active at any point inside the inclusive range. */
export function focusIndexes(
  turns: readonly TrajectoryTurn[],
  range: TimeRange,
  mode: TimelineMode = 'sequence',
): ReadonlySet<number> {
  const model = deriveTimeline(turns, mode)
  if (model === null) return new Set()
  const picked = new Set<number>()
  for (const span of model.spans) {
    if (span.start <= range.end && span.end >= range.start) picked.add(span.index)
  }
  return picked
}
