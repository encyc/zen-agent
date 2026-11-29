/** The trace projection: a session snapshot in, ledger rows out.
 *
 * A pure function on purpose. The view's whole value is that it cannot drift
 * from what the conversation actually contains: it owns no state, accumulates
 * nothing across snapshots, and re-derives everything from the same `views`
 * the chat tab renders. Thresholds and grouping come from the trace payload,
 * never from a second copy of the data. */

import { normalizeMs } from '../rpc/clock.ts'
import type { MessageView, ToolCallView, DividerView, TracePayload } from '../rpc/types.ts'

export type TrajectoryCellKind =
  | 'user'
  | 'assistant'
  | 'skill'
  | 'tool'
  | 'notice'
  | 'system'

export interface TrajectoryCell {
  /** Position in the snapshot; the ledger's identity and sort order. */
  index: number
  kind: TrajectoryCellKind
  /** The view's own row id, stable inside one append-only session. */
  id: string
  text: string
  /** Epoch milliseconds, or null when the record has no usable clock. */
  startedAt: number | null
  durationMs: number | null
  isError: boolean
  /** Milliseconds from the run's start to the first streamed delta. */
  ttftMs: number | null
  /** Milliseconds from the first delta to the record's end. */
  decodingMs: number | null
  /** 1-based run number this record belongs to; null without run records. */
  turn: number | null
  usage: MessageView['usage']
  /** Tool identity, for the inspector. */
  callId: string | null
  toolName: string | null
}

export interface TrajectoryGroup {
  turn: number | null
  cells: TrajectoryCell[]
}

export interface TrajectoryTurn {
  turn: number | null
  groups: TrajectoryGroup[]
}

export interface ProjectionInput {
  views: (MessageView | ToolCallView | DividerView)[]
  trace?: TracePayload
}

function isMessage(view: MessageView | ToolCallView | DividerView): view is MessageView {
  return view.kind === 'user' || view.kind === 'assistant' || view.kind === 'skill'
}

function isTool(view: MessageView | ToolCallView | DividerView): view is ToolCallView {
  return view.kind === 'tool'
}

/** The run a record belongs to: the last run that started at or before it. */
function runAt(runs: NonNullable<TracePayload['runs']>, at: number | null): number | null {
  if (at === null || runs.length === 0) return null
  let found: number | null = null
  for (let i = 0; i < runs.length; i += 1) {
    const start = normalizeMs(runs[i].started_at)
    if (start === null) continue
    if (start <= at) found = i + 1
    else break
  }
  return found
}

function runStartFor(
  runs: NonNullable<TracePayload['runs']>,
  turn: number | null,
): number | null {
  if (turn === null) return null
  const run = runs[turn - 1]
  return run === undefined ? null : normalizeMs(run.started_at)
}

function messageCell(view: MessageView, index: number): TrajectoryCell {
  const startedAt = normalizeMs(view.timestamp)
  return {
    index,
    kind: view.kind,
    id: view.id ?? '',
    text: view.text,
    startedAt,
    durationMs: view.duration_ms ?? null,
    isError: false,
    ttftMs: null,
    decodingMs: view.duration_ms ?? null,
    turn: null,
    usage: view.usage ?? null,
    callId: null,
    toolName: null,
  }
}

function toolCell(view: ToolCallView, index: number): TrajectoryCell {
  return {
    index,
    kind: 'tool',
    id: view.id ?? '',
    text: view.args_preview,
    startedAt: normalizeMs(view.started_at),
    durationMs: view.duration_ms ?? null,
    isError: view.is_error === true || view.status === 'error',
    ttftMs: null,
    decodingMs: null,
    turn: null,
    usage: null,
    callId: view.call_id,
    toolName: view.name,
  }
}

function dividerCell(view: DividerView, index: number): TrajectoryCell {
  return {
    index,
    kind: 'notice',
    id: view.id ?? '',
    text: view.reason ?? '',
    startedAt: null,
    durationMs: null,
    isError: false,
    ttftMs: null,
    decodingMs: null,
    turn: null,
    usage: null,
    callId: null,
    toolName: null,
  }
}

/**
 * Project a session snapshot into the ledger's turn → group → cell shape.
 *
 * Grouping is deliberately shallow: one group per run. zen has no nested
 * sub-call structure to mirror, and inventing one would be a second source of
 * truth about what happened.
 */
export function projectTrajectory(input: ProjectionInput): TrajectoryTurn[] {
  const runs = input.trace?.runs ?? []
  const cells: TrajectoryCell[] = []

  input.views.forEach((view, index) => {
    const cell = isMessage(view)
      ? messageCell(view, index)
      : isTool(view)
        ? toolCell(view, index)
        : dividerCell(view, index)
    cell.turn = runAt(runs, cell.startedAt)

    if (view.kind === 'assistant') {
      const firstToken = normalizeMs(view.first_token_at)
      const runStart = runStartFor(runs, cell.turn)
      if (firstToken !== null && runStart !== null && firstToken >= runStart) {
        cell.ttftMs = firstToken - runStart
        const total = cell.durationMs
        cell.decodingMs = total === null ? null : Math.max(0, total - cell.ttftMs)
      }
    }
    cells.push(cell)
  })

  if (cells.length === 0) return []

  // Bucket in order: a turn boundary never reorders rows, because the ledger
  // must read exactly like the conversation did.
  const turns: TrajectoryTurn[] = []
  for (const cell of cells) {
    let bucket = turns[turns.length - 1]
    if (bucket === undefined || bucket.turn !== cell.turn) {
      bucket = { turn: cell.turn, groups: [{ turn: cell.turn, cells: [] }] }
      turns.push(bucket)
    }
    bucket.groups[0].cells.push(cell)
  }
  return turns
}
