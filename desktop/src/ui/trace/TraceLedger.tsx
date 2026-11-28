/** The trace ledger: a windowed list of rows, newest at the tail.
 *
 * Windowing follows the chat transcript's own rule (a trailing mount window
 * that grows upward), because the same reason applies: a long session must not
 * keep thousands of rows mounted while a run streams. */

import { useCallback, useEffect, useRef, useState } from 'react'
import { useT } from '../../i18n/locale'
import { flattenTurns, type TrajectoryRow } from '../../trace/flatten'
import type { TrajectoryTurn } from '../../trace/project'
import { TraceGroupHeader, TraceRow } from './TraceRow'
import css from './TraceLedger.module.css'

/** Rows mounted before the first paint. */
const LEDGER_INITIAL_MOUNT = 40
/** Rows added each time the top of the window is reached. */
const LEDGER_WINDOW_STEP = 60

export interface TraceLedgerProps {
  turns: readonly TrajectoryTurn[]
  collapsedTurns: ReadonlySet<number | null>
  onToggleTurn(turn: number | null): void
  focusIndexes: ReadonlySet<number> | null
  searchMatches: ReadonlySet<number> | null
  selectedIndex: number | null
  onSelect(index: number): void
}

export function TraceLedger(props: TraceLedgerProps) {
  const t = useT()
  const rootRef = useRef<HTMLDivElement | null>(null)
  const [mounted, setMounted] = useState(LEDGER_INITIAL_MOUNT)

  const rows: TrajectoryRow[] = flattenTurns(props.turns, {
    collapsedTurns: props.collapsedTurns,
    collapsedCalls: new Set(),
  })

  const start = Math.max(0, rows.length - mounted)
  const visible = rows.slice(start)

  const grow = useCallback(() => {
    setMounted((current) => current + LEDGER_WINDOW_STEP)
  }, [])

  // Reaching the top of the mounted window reveals one earlier page.
  const onScroll = useCallback(() => {
    const root = rootRef.current
    if (root === null || root.scrollTop > 24) return
    if (start === 0) return
    grow()
  }, [grow, start])

  // A selection made elsewhere (the timeline) must scroll into view.
  useEffect(() => {
    if (props.selectedIndex === null || rootRef.current === null) return
    const root = rootRef.current
    const row = root.querySelector<HTMLElement>(
      `[data-trace-row="${props.selectedIndex}"]`,
    )
    row?.scrollIntoView({ block: 'nearest' })
  }, [props.selectedIndex])

  if (rows.length === 0) {
    return (
      <div className={css.root} data-trace-ledger data-empty>
        <p className={css.empty}>{t('trace.empty')}</p>
      </div>
    )
  }

  return (
    <div className={css.root} data-trace-ledger ref={rootRef} onScroll={onScroll}>
      {start > 0 && (
        <button type="button" className={css.more} onClick={grow}>
          {t('trace.loadEarlier', { count: start })}
        </button>
      )}
      <div role="rowgroup">
        {visible.map((row) =>
          row.kind === 'header' ? (
            <TraceGroupHeader key={`h-${row.turn ?? 'flat'}`} row={row} onToggle={props.onToggleTurn} />
          ) : (
            <TraceRow
              key={`c-${row.cell.index}`}
              cell={row.cell}
              selected={row.cell.index === props.selectedIndex}
              matched={props.searchMatches?.has(row.cell.index) === true}
              onSelect={props.onSelect}
            />
          ),
        )}
      </div>
      {props.focusIndexes !== null && (
        <p className={css.focusNote} role="status">
          {t('trace.focus.active', { count: props.focusIndexes.size })}
        </p>
      )}
    </div>
  )
}
