/** The task's run history. A round is a row in a timetable: number, ending,
 * trigger, when, how long and what it cost — the live round pinned first and
 * its stop within reach. Every finished row opens the session it wrote. */

import type { AutomationRunView } from '../../rpc/types.ts'
import { useSettingsStore } from '../../state/stores'
import { useT } from '../../i18n/locale'
import { durationText, relativePast } from '../../state/automationsView.ts'
import css from './RunHistory.module.css'

import { historyRows } from '../../state/automationHistory.ts'

function statusTone(status: string): 'live' | 'failed' | 'idle' | 'ok' {
  if (status === 'running') return 'live'
  if (status === 'failed' || status === 'timeout') return 'failed'
  if (status === 'stopped' || status === 'interrupted') return 'idle'
  return 'ok'
}

export function RunHistory(props: {
  runs: AutomationRunView[]
  live: AutomationRunView | null
  onStop(taskId: string): void
  onView(project: string, session: string): void
  taskId: string
  project: string
  now: number
}) {
  const t = useT()
  const locale = useSettingsLocale()
  const rows = historyRows(props.runs, props.live, locale, props.now)
  if (rows.length === 0) {
    return (
      <div className={css.empty} data-history-empty>
        {t('automations.historyEmpty')}
      </div>
    )
  }
  return (
    <div className={css.table} data-automations-history>
      <div className={css.head} aria-hidden>
        <span className={css.number}>#</span>
        <span>{t('automations.statusRow')}</span>
        <span className={css.colTrigger}>{t('automations.triggerLabel')}</span>
        <span>{t('automations.when')}</span>
        <span className={css.colDuration}>{t('automations.duration')}</span>
        <span className={css.colCost}>{t('automations.cost')}</span>
        <span />
      </div>
      {rows.map((row) => (
        <div
          key={row.runId}
          className={css.row}
          data-history-row={row.runId}
          data-tone={statusTone(row.rawStatus)}
          data-live={row.live || undefined}
        >
          <span className={css.number}>#{row.runNumber}</span>
          <span className={css.status}>
            <span className={css.dot} data-tone={statusTone(row.rawStatus)} aria-hidden />
            {row.status}
          </span>
          <span className={css.colTrigger}>{row.trigger}</span>
          <span className={css.when}>{relativePast(row.startedAt, props.now, locale)}</span>
          <span className={css.colDuration}>{durationText(row.durationMs, locale)}</span>
          <span className={css.colCost}>${row.cost.toFixed(4)}</span>
          <span className={css.actions}>
            {row.live && (
              <button
                type="button"
                className={css.stop}
                data-run-stop
                onClick={() => props.onStop(props.taskId)}
              >
                {t('automations.stop')}
              </button>
            )}
            <button
              type="button"
              className={css.action}
              data-run-view
              onClick={() => props.onView(props.project, row.session)}
            >
              {t('automations.view')}
            </button>
          </span>
          {row.error !== null && row.error !== '' && (
            <p className={css.error} data-run-error>
              {row.error}
            </p>
          )}
        </div>
      ))}
    </div>
  )
}

function useSettingsLocale(): 'zh' | 'en' {
  return useSettingsStore((state) => state.locale)
}
