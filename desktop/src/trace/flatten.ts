/** Ledger rows, flattened for a virtualized list.
 *
 * A pure function so the fold state is the only thing that decides what is
 * visible: the virtualizer consumes plain rows, and the same input always
 * produces the same window. Kept out of the component file so it can be
 * tested without React. */

import type { TrajectoryCell, TrajectoryTurn } from './project.ts'

export interface TrajectoryHeaderRow {
  kind: 'header'
  /** Turn number, or null for the flat prefix of a rewritten session. */
  turn: number | null
  /** Cells the header stands for, so "3 records" survives collapsing. */
  count: number
  collapsed: boolean
}

export interface TrajectoryCellRow {
  kind: 'cell'
  cell: TrajectoryCell
}

export type TrajectoryRow = TrajectoryHeaderRow | TrajectoryCellRow

export interface FlattenOptions {
  /** Turns whose cells are hidden. */
  collapsedTurns: ReadonlySet<number | null>
  /** Tool calls whose nested detail is hidden (reserved; zen has no subtools). */
  collapsedCalls: ReadonlySet<string>
}

/**
 * Flatten the projection into the rows the ledger paints.
 *
 * A collapsed turn keeps its header: the ledger is a record of what happened,
 * so hiding a group must still show that the group existed.
 */
export function flattenTurns(
  turns: readonly TrajectoryTurn[],
  options: FlattenOptions,
): TrajectoryRow[] {
  const rows: TrajectoryRow[] = []
  for (const turn of turns) {
    const cells = turn.groups.flatMap((group) => group.cells)
    if (cells.length === 0) continue
    const collapsed = options.collapsedTurns.has(turn.turn)
    rows.push({ kind: 'header', turn: turn.turn, count: cells.length, collapsed })
    if (collapsed) continue
    for (const cell of cells) rows.push({ kind: 'cell', cell })
  }
  return rows
}
