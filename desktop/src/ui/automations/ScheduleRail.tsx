/** The 24-hour rail: the board's one piece of visual argument. A task's next
 * fire time is the most useful thing this page knows, so it is drawn on a
 * real time axis instead of buried in a card's third line. Markers are the
 * navigation (click one to open its profile); the legend under the axis
 * names the first few entries so the dots never need a decoder ring. */

import type { AutomationTaskView } from '../../rpc/types.ts'
import {
  clockLabel,
  dueLabel,
  railLegend,
  type RailEntry,
} from '../../state/automationsView.ts'
import { useT } from '../../i18n/locale'
import css from './ScheduleRail.module.css'

const TICKS = [0, 25, 50, 75, 100] as const

export function ScheduleRail(props: {
  entries: RailEntry[]
  next: AutomationTaskView | null
  now: number
  span: number
  locale: 'zh' | 'en'
  tz: string
  onOpen(taskId: string): void
}) {
  const t = useT()
  const legend = railLegend(props.entries, 4)
  const hidden = props.entries.length - legend.length
  return (
    <section className={css.rail} data-automations-rail>
      <header className={css.head}>
        <h2 className={css.title}>{t('automations.railTitle')}</h2>
        <span className={css.tz}>{props.tz}</span>
      </header>

      <div className={css.axis}>
        <span className={css.line} aria-hidden />
        {TICKS.map((tick) => (
          <span
            key={tick}
            className={css.tick}
            style={{ left: `${tick}%` }}
            aria-hidden
          />
        ))}
        {TICKS.map((tick) => (
          <span
            key={`label-${tick}`}
            className={css.tickLabel}
            data-edge={tick === 0 ? 'start' : tick === 100 ? 'end' : undefined}
            style={{ left: `${tick}%` }}
          >
            {clockLabel(props.now + (props.span * tick) / 100)}
          </span>
        ))}
        {props.entries.map((entry) => (
          <button
            key={`${entry.taskId}-${entry.live ? 'live' : entry.at}`}
            type="button"
            className={css.marker}
            data-rail-marker={entry.taskId}
            data-live={entry.live || undefined}
            style={{ left: `${entry.pct}%` }}
            title={`${entry.live ? t('automations.running') : clockLabel(entry.at)} ${entry.title}`}
            aria-label={`${entry.live ? t('automations.running') : clockLabel(entry.at)} ${entry.title}`}
            onClick={() => props.onOpen(entry.taskId)}
          />
        ))}
      </div>

      {legend.length > 0 ? (
        <div className={css.legend}>
          {legend.map((entry) => (
            <button
              key={`${entry.taskId}-chip`}
              type="button"
              className={css.chip}
              data-rail-chip={entry.taskId}
              onClick={() => props.onOpen(entry.taskId)}
            >
              <span className={css.chipTime} data-live={entry.live || undefined}>
                {entry.live ? t('automations.now') : dueLabel(entry.at, props.now, props.locale)}
              </span>
              <span className={css.chipTitle}>{entry.title}</span>
            </button>
          ))}
          {hidden > 0 && (
            <span className={css.more}>{t('automations.railMore', { n: hidden })}</span>
          )}
        </div>
      ) : (
        <p className={css.empty}>
          {props.next !== null
            ? `${t('automations.railEmpty')} ${t('automations.railNext')} ${dueLabel(props.next.nextDue ?? props.now, props.now, props.locale)} ${props.next.title}`
            : t('automations.railNone')}
        </p>
      )}
    </section>
  )
}
