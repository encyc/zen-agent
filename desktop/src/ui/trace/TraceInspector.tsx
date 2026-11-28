/** The record inspector: token usage, timing, and the raw arguments.
 *
 * Everything here is read from the cell the projection produced. Nothing is
 * fetched and nothing is recomputed differently from the ledger row, so the
 * inspector can never disagree with the row you opened. */

import { useState } from 'react'
import { useT } from '../../i18n/locale'
import type { TrajectoryCell } from '../../trace/project'
import css from './TraceInspector.module.css'

type Tab = 'summary' | 'timing' | 'input'

function formatMs(ms: number | null): string {
  if (ms === null) return '—'
  if (ms < 1000) return `${Math.round(ms)}ms`
  return `${(ms / 1000).toFixed(2)}s`
}

function formatTokens(value: number | undefined): string {
  return value === undefined ? '—' : value.toLocaleString()
}

export interface TraceInspectorProps {
  cell: TrajectoryCell | null
  onClose(): void
}

export function TraceInspector({ cell, onClose }: TraceInspectorProps) {
  const t = useT()
  const [tab, setTab] = useState<Tab>('summary')
  if (cell === null) return null

  const usage = cell.usage
  return (
    <aside className={css.root} aria-label={t('trace.inspector.aria')} data-trace-inspector>
      <header className={css.header}>
        <span className={css.title}>{t('trace.inspector.title', { index: cell.index })}</span>
        <button type="button" className={css.close} aria-label={t('trace.inspector.close')} onClick={onClose}>
          ×
        </button>
      </header>
      <div className={css.tabs} role="tablist">
        {(['summary', 'timing', 'input'] as const).map((value) => (
          <button
            key={value}
            type="button"
            role="tab"
            aria-selected={value === tab}
            className={css.tab}
            data-active={value === tab || undefined}
            onClick={() => setTab(value)}
          >
            {value === 'input'
              ? t('trace.inspector.inputTab')
              : t(`trace.inspector.${value}` as 'trace.inspector.summary')}
          </button>
        ))}
      </div>
      <div className={css.body}>
        {tab === 'summary' && (
          <dl className={css.facts}>
            <dt>{t('trace.inspector.kind')}</dt>
            <dd>{cell.kind}</dd>
            {cell.toolName !== null && (
              <>
                <dt>{t('trace.inspector.tool')}</dt>
                <dd className={css.mono}>{cell.toolName}</dd>
              </>
            )}
            <dt>{t('trace.inspector.duration')}</dt>
            <dd className={css.mono}>{formatMs(cell.durationMs)}</dd>
            {usage !== null && (
              <>
                <dt>{t('trace.inspector.input')}</dt>
                <dd className={css.mono}>{formatTokens(usage?.input)}</dd>
                <dt>{t('trace.inspector.output')}</dt>
                <dd className={css.mono}>{formatTokens(usage?.output)}</dd>
                <dt>{t('trace.inspector.cacheRead')}</dt>
                <dd className={css.mono}>{formatTokens(usage?.cache_read)}</dd>
                <dt>{t('trace.inspector.cacheWrite')}</dt>
                <dd className={css.mono}>{formatTokens(usage?.cache_write)}</dd>
              </>
            )}
          </dl>
        )}
        {tab === 'timing' && (
          <dl className={css.facts}>
            <dt>{t('trace.inspector.startedAt')}</dt>
            <dd className={css.mono}>
              {cell.startedAt === null ? '—' : new Date(cell.startedAt).toISOString()}
            </dd>
            <dt>{t('trace.inspector.ttft')}</dt>
            <dd className={css.mono}>{formatMs(cell.ttftMs)}</dd>
            <dt>{t('trace.inspector.decoding')}</dt>
            <dd className={css.mono}>{formatMs(cell.decodingMs)}</dd>
          </dl>
        )}
        {tab === 'input' && (
          <pre className={css.input} data-trace-inspector-input>
            {cell.text === '' ? t('trace.inspector.noInput') : cell.text}
          </pre>
        )}
      </div>
    </aside>
  )
}
