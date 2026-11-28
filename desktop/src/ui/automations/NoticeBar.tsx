/** The dismissible run_finished notice, shared by the automations page and
 * the detail page (spec §7.8: 完成提示). */

import { useAutomationsStore } from '../../state/automationsStore.ts'
import { useT } from '../../i18n/locale'
import css from './AutomationsPage.module.css'

export function NoticeBar(props: {
  onOpenSession(taskId: string, session: string): void
}) {
  const t = useT()
  const notice = useAutomationsStore((state) => state.notice)
  const dismissNotice = useAutomationsStore((state) => state.dismissNotice)
  if (notice === null) return null
  return (
    <div className={css.warnBar} data-automation-notice>
      <span>
        {notice.status === 'done'
          ? `${notice.title} · ${t('automations.noticeDone')}`
          : t('automations.noticeFailed')}
      </span>
      <button
        type="button"
        className={css.ghost}
        data-automation-notice-view
        onClick={() => props.onOpenSession(notice.taskId, notice.session)}
      >
        {t('automations.view')}
      </button>
      <button type="button" className={css.ghost} onClick={dismissNotice}>
        ✕
      </button>
    </div>
  )
}
