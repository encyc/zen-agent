/** The trace view: a session's activity as a ledger plus its timing overview.
 *
 * A projection, not a second record. Everything painted here comes from the
 * same chat nodes and trace payload the conversation tab already holds, so the
 * two views cannot disagree about what happened. The only state this component
 * owns is what the person is looking at: the selected range, the fold set, the
 * open inspector. */

import { useCallback, useMemo, useState } from 'react'
import { useT } from '../../i18n/locale'
import { useChatStore } from '../../state/chatStore'
import { projectTrajectory, type TrajectoryCell } from '../../trace/project'
import { deriveTimeline, focusIndexes, type TimelineMode, type TimeRange } from '../../trace/timeline'
import { TraceToolbar } from './TraceToolbar'
import { TraceTimeline } from './TraceTimeline'
import { TraceLedger } from './TraceLedger'
import { TraceInspector } from './TraceInspector'
import css from './TraceView.module.css'

export interface TraceViewProps {
  /** Which chat store to read: the focused session's, or a pane's own. */
  store?: typeof useChatStore
}

export function TraceView({ store = useChatStore }: TraceViewProps = {}) {
  const t = useT()
  const views = store((state) => state.views)
  const trace = store((state) => state.trace)
  const [mode, setMode] = useState<TimelineMode>('sequence')
  const [range, setRange] = useState<TimeRange | null>(null)
  const [collapsedTurns, setCollapsedTurns] = useState<ReadonlySet<number | null>>(new Set())
  const [selectedIndex, setSelectedIndex] = useState<number | null>(null)
  const [query, setQuery] = useState('')

  const turns = useMemo(() => projectTrajectory({ views, trace: trace ?? undefined }), [views, trace])
  const model = useMemo(() => deriveTimeline(turns, mode), [turns, mode])

  const cells = useMemo(
    () => turns.flatMap((turn) => turn.groups.flatMap((group) => group.cells)),
    [turns],
  )

  const focus = useMemo(
    () => (range === null ? null : focusIndexes(turns, range, mode)),
    [range, turns, mode],
  )

  const matches = useMemo(() => {
    const needle = query.trim().toLowerCase()
    if (needle === '') return null
    const found = new Set<number>()
    for (const cell of cells) {
      const haystack = `${cell.toolName ?? ''} ${cell.text}`.toLowerCase()
      if (haystack.includes(needle)) found.add(cell.index)
    }
    return found
  }, [query, cells])

  const collapsibleTurns = useMemo(
    () => turns.filter((turn) => turn.groups.some((group) => group.cells.length > 1)).map((turn) => turn.turn),
    [turns],
  )
  const allTurnsCollapsed =
    collapsibleTurns.length > 0 && collapsibleTurns.every((turn) => collapsedTurns.has(turn))

  const toggleAllTurns = useCallback(() => {
    setCollapsedTurns((current) => {
      if (collapsibleTurns.length > 0 && collapsibleTurns.every((turn) => current.has(turn))) {
        return new Set()
      }
      return new Set(collapsibleTurns)
    })
  }, [collapsibleTurns])

  const toggleTurn = useCallback((turn: number | null) => {
    setCollapsedTurns((current) => {
      const next = new Set(current)
      if (next.has(turn)) next.delete(turn)
      else next.add(turn)
      return next
    })
  }, [])

  const selectedCell: TrajectoryCell | null =
    selectedIndex === null ? null : cells.find((cell) => cell.index === selectedIndex) ?? null

  if (cells.length === 0) {
    return (
      <div className={css.root} data-trace-view>
        <p className={css.empty}>{t('trace.empty')}</p>
      </div>
    )
  }

  return (
    <div className={css.root} data-trace-view>
      <TraceToolbar
        mode={mode}
        onModeChange={(next) => {
          setMode(next)
          setRange(null)
        }}
        allTurnsCollapsed={allTurnsCollapsed}
        onToggleAllTurns={toggleAllTurns}
        query={query}
        onQueryChange={setQuery}
      />
      <TraceTimeline
        model={model}
        mode={mode}
        range={range}
        searchMatches={matches}
        onRangeChange={setRange}
        onRecordSelect={setSelectedIndex}
        onRecordFocus={setSelectedIndex}
      />
      <div className={css.body}>
        <TraceLedger
          turns={turns}
          collapsedTurns={collapsedTurns}
          onToggleTurn={toggleTurn}
          focusIndexes={focus}
          searchMatches={matches}
          selectedIndex={selectedIndex}
          onSelect={setSelectedIndex}
        />
        <TraceInspector cell={selectedCell} onClose={() => setSelectedIndex(null)} />
      </div>
      {focus !== null && (
        <p className={css.focusNote} role="status">
          {t('trace.focus.active', { count: focus.size })}
        </p>
      )}
    </div>
  )
}
