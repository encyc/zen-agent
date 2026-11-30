/** The dismissible run_finished notice, shared by the board and the task
 * profile. A finished round is a result first: one line naming the task and
 * its ending, one action to open the session, one to dismiss. */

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
  const done = notice.status === 'done'
  return (
    <div className={css.notice} data-automation-notice data-tone={done ? 'done' : 'error'}>
      <span className={css.noticeText}>
        <span className={css.noticeTitle}>{notice.title}</span>
        <span className={css.noticeStatus}>
          {done ? t('automations.noticeDoneShort') : t('automations.noticeFailedShort')}
        </span>
      </span>
      <button
        type="button"
        className={css.noticeAction}
        data-automation-notice-view
        onClick={() => props.onOpenSession(notice.taskId, notice.session)}
      >
        {t('automations.view')}
      </button>
      <button
        type="button"
        className={css.noticeDismiss}
        aria-label={t('automations.dismiss')}
        onClick={dismissNotice}
      >
        ✕
      </button>
    </div>
  )
}
