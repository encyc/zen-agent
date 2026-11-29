/** The task's run history: the live round pinned first, the finished ones
 * newest first, every row opens its session. */

import type { AutomationRunView } from '../../rpc/types.ts'
import { useSettingsStore } from '../../state/stores'
import { useT } from '../../i18n/locale'
import css from './RunHistory.module.css'

import { historyRows } from '../../state/automationHistory.ts'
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
      {rows.map((row) => (
        <div key={row.runId} className={css.row} data-history-row={row.runId}>
          <span className={css.number}>#{row.runNumber}</span>
          <span className={`${css.status} ${row.live ? css.live : ''}`}>{row.status}</span>
          <span className={css.trigger}>{row.trigger}</span>
          <span className={css.cost}>${row.cost.toFixed(4)}</span>
          {row.live ? (
            <button
              type="button"
              className={css.action}
              data-run-stop
              onClick={() => props.onStop(props.taskId)}
            >
              {t('automations.stop')}
            </button>
          ) : (
            <span className={css.spacer} />
          )}
          <button
            type="button"
            className={css.action}
            data-run-view
            onClick={() => props.onView(props.project, row.session)}
          >
            {t('automations.view')}
          </button>
        </div>
      ))}
    </div>
  )
}

function useSettingsLocale(): 'zh' | 'en' {
  return useSettingsStore((state) => state.locale)
}
