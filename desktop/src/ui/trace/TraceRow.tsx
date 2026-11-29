/** One ledger row: #index, a kind tag, the body, and its duration.
 *
 * The row never invents a number. A record still running shows its start
 * marker and no elapsed time, because a growing figure would claim a
 * measurement the session has not produced yet. */

import { useT } from '../../i18n/locale'
import type { TrajectoryCell } from '../../trace/project'
import type { TrajectoryHeaderRow } from '../../trace/flatten'
import css from './TraceRow.module.css'

const KIND_LABEL = {
  user: 'trace.kind.user',
  assistant: 'trace.kind.assistant',
  skill: 'trace.kind.skill',
  tool: 'trace.kind.tool',
  notice: 'trace.kind.notice',
  system: 'trace.kind.system',
} as const

const PREVIEW_LIMIT = 160

function preview(text: string): string {
  const one = text.replace(/\s+/g, ' ').trim()
  return one.length > PREVIEW_LIMIT ? `${one.slice(0, PREVIEW_LIMIT)}…` : one
}

function duration(ms: number | null): string | null {
  if (ms === null) return null
  if (ms < 1000) return `${Math.round(ms)}ms`
  return `${(ms / 1000).toFixed(2)}s`
}

export interface TraceRowProps {
  cell: TrajectoryCell
  selected: boolean
  matched: boolean
  onSelect(index: number): void
}

export function TraceRow({ cell, selected, matched, onSelect }: TraceRowProps) {
  const t = useT()
  const elapsed = duration(cell.durationMs)
  return (
    <div
      className={css.row}
      role="row"
      tabIndex={0}
      data-kind={cell.kind}
      data-selected={selected || undefined}
      data-matched={matched || undefined}
      data-error={cell.isError || undefined}
      data-trace-row={cell.index}
      onClick={() => onSelect(cell.index)}
      onKeyDown={(event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault()
          onSelect(cell.index)
        }
      }}
    >
      <span className={css.index}>#{cell.index}</span>
      <span className={css.tag} data-kind={cell.kind}>
        {t(KIND_LABEL[cell.kind])}
      </span>
      <span className={css.body} title={cell.text.length > PREVIEW_LIMIT ? cell.text : undefined}>
        {cell.toolName !== null && <span className={css.tool}>{cell.toolName}</span>}
        {preview(cell.text)}
      </span>
      <span className={css.trailing}>
        {cell.ttftMs !== null && (
          <span className={css.metric} title={t('trace.metric.ttft')}>
            {duration(cell.ttftMs)}
          </span>
        )}
        {elapsed !== null && <span className={css.time}>{elapsed}</span>}
      </span>
    </div>
  )
}

export interface TraceGroupHeaderProps {
  row: TrajectoryHeaderRow
  onToggle(turn: number | null): void
}

export function TraceGroupHeader({ row, onToggle }: TraceGroupHeaderProps) {
  const t = useT()
  // With run records the header names the turn; without them (a rewritten
  // session) it says so, so "Records" never silently poses as "Turn 1".
  const label =
    row.turn === null
      ? t('trace.group.flat')
      : t('trace.group.turn', { turn: row.turn })
  return (
    <button
      type="button"
      className={css.header}
      aria-expanded={!row.collapsed}
      onClick={() => onToggle(row.turn)}
      data-trace-header={row.turn ?? 'flat'}
    >
      <span className={css.headerCaret} aria-hidden="true">
        {row.collapsed ? '▸' : '▾'}
      </span>
      <span className={css.headerLabel}>{label}</span>
      <span className={css.headerCount}>{t('trace.group.count', { count: row.count })}</span>
    </button>
  )
}
