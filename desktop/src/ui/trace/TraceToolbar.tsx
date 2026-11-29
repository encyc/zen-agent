/** Trace toolbar: the projection mode, the fold switches, and search.
 *
 * Three fold switches, independent: collapsing turns must not collapse the
 * calls inside them, or the person loses the axis they were using. */

import { useT } from '../../i18n/locale'
import type { TimelineMode } from '../../trace/timeline'
import css from './TraceToolbar.module.css'

const MODES: { mode: TimelineMode; label: 'trace.mode.sequence' | 'trace.mode.duration' | 'trace.mode.time' | 'trace.mode.actual' }[] = [
  { mode: 'sequence', label: 'trace.mode.sequence' },
  { mode: 'duration', label: 'trace.mode.duration' },
  { mode: 'time', label: 'trace.mode.time' },
  { mode: 'actual', label: 'trace.mode.actual' },
]

export interface TraceToolbarProps {
  mode: TimelineMode
  onModeChange(mode: TimelineMode): void
  allTurnsCollapsed: boolean
  onToggleAllTurns(): void
  query: string
  onQueryChange(query: string): void
}

export function TraceToolbar(props: TraceToolbarProps) {
  const t = useT()
  return (
    <div className={css.root} role="toolbar" aria-label={t('trace.toolbar.aria')}>
      <div className={css.modes}>
        {MODES.map(({ mode, label }) => (
          <button
            key={mode}
            type="button"
            className={css.mode}
            aria-pressed={mode === props.mode}
            data-active={mode === props.mode || undefined}
            onClick={() => props.onModeChange(mode)}
          >
            {t(label)}
          </button>
        ))}
      </div>
      <button
        type="button"
        className={css.fold}
        aria-pressed={props.allTurnsCollapsed}
        onClick={props.onToggleAllTurns}
      >
        {props.allTurnsCollapsed ? t('trace.fold.expandTurns') : t('trace.fold.collapseTurns')}
      </button>
      <input
        type="search"
        className={css.search}
        aria-label={t('trace.search.aria')}
        placeholder={t('trace.search.placeholder')}
        value={props.query}
        onChange={(event) => props.onQueryChange(event.currentTarget.value)}
      />
    </div>
  )
}
