/** One task on the panel's list. The row answers what it is, when its next
 * round is and how the last one ended; the title opens the profile, and the
 * pointer brings out the round's one verb plus a menu. Destructive work asks
 * inline — in the row itself, where a menu cannot hold a two-step
 * confirmation open — so deleting never happens on a single mistaken click. */

import { useEffect, useState } from 'react'
import type { AutomationTaskView } from '../../rpc/types.ts'
import type { TaskStatus } from '../../state/automationsStore.ts'
import {
  failureNote,
  rowTime,
  scheduleText,
  statusKey,
  statusTone,
} from '../../state/automationsView.ts'
import { useT } from '../../i18n/locale'
import { StopIcon, TrashIcon, WarningIcon } from '../icons'
import { ActionMenu } from './ActionMenu'
import css from '../Sidebar.module.css'
import rowCss from './TaskRow.module.css'

export function TaskRow(props: {
  task: AutomationTaskView
  status: TaskStatus
  now: number
  locale: 'zh' | 'en'
  schedulerActive: boolean
  /** The profile beside the list is this task's. */
  current?: boolean
  onOpen(taskId: string): void
  onRun(taskId: string): void
  onView(taskId: string): void
  onStop(taskId: string): void
  onToggle(taskId: string, enabled: boolean): void
  onDelete(taskId: string): void
}) {
  const t = useT()
  const task = props.task
  const time = rowTime(task, props.status, props.now, props.locale)
  const tone = statusTone(props.status)
  const failure = failureNote(task, props.status)
  const live = task.current?.run ?? null
  const paused = task.status === 'paused'
  const enabled = props.schedulerActive
  const [confirming, setConfirming] = useState(false)

  useEffect(() => {
    if (!confirming) return
    const timer = setTimeout(() => setConfirming(false), 5000)
    return () => clearTimeout(timer)
  }, [confirming])

  // The row is one line; the instruction, the schedule and the last failure
  // it left out are its tooltip.
  const hint = [
    task.prompt.replace(/\s+/g, ' ').trim(),
    scheduleText(task.schedule, props.locale),
    failure,
  ]
    .filter((part) => part !== '')
    .join('\n')

  return (
    <article
      className={css.row}
      data-verbs
      data-task-card={task.id}
      data-state={time.tone}
      data-tone={tone}
      data-live={live !== null || undefined}
      data-paused={paused || undefined}
      data-current={props.current || undefined}
      title={hint}
    >
      {confirming ? (
        <div
          className={rowCss.confirm}
          data-card-confirm
          role="group"
          aria-label={t('automations.deletePrompt')}
          aria-live="polite"
        >
          <span className={rowCss.confirmIcon}>
            <WarningIcon size={13} />
          </span>
          <span className={rowCss.confirmText}>{t('automations.deletePrompt')}</span>
          <button
            type="button"
            className={rowCss.danger}
            data-card-delete
            onClick={() => {
              setConfirming(false)
              props.onDelete(task.id)
            }}
          >
            {t('automations.delete')}
          </button>
          <button
            type="button"
            className={rowCss.ghost}
            data-card-cancel-delete
            onClick={() => setConfirming(false)}
          >
            {t('automations.cancel')}
          </button>
        </div>
      ) : (
        <>
          <button
            type="button"
            className={rowCss.open}
            data-card-open
            onClick={() => props.onOpen(task.id)}
          >
            <span className={rowCss.mark} data-state={time.tone} aria-hidden />
            <span className={css.rowTitle}>{task.title}</span>
            {live !== null && (
              <span className={rowCss.tag} data-tone={tone}>
                {t(statusKey(props.status))}
              </span>
            )}
          </button>
          <span className={css.rowTime} data-tone={time.tone}>
            {time.primary}
          </span>
          <div className={css.rowActions}>
            {live !== null ? (
              <button
                type="button"
                className={css.rowVerb}
                data-live
                data-card-view
                onClick={() => props.onView(task.id)}
              >
                {t('automations.view')}
              </button>
            ) : (
              <button
                type="button"
                className={css.rowVerb}
                data-card-run
                disabled={!enabled}
                title={enabled ? undefined : t('automations.schedulerInactive')}
                onClick={() => props.onRun(task.id)}
              >
                {t('automations.run')}
              </button>
            )}
            <ActionMenu
              label={t('automations.more')}
              buttonClassName={css.rowMenuTrigger}
              triggerData={{ 'data-card-menu': task.id }}
              items={[
                {
                  key: 'open',
                  label: t('automations.openDetail'),
                  onSelect: () => props.onOpen(task.id),
                },
                ...(live !== null
                  ? [
                      {
                        key: 'stop',
                        label: t('automations.stop'),
                        icon: <StopIcon size={13} />,
                        disabled: !enabled,
                        onSelect: () => props.onStop(task.id),
                      },
                    ]
                  : []),
                {
                  key: 'pause',
                  label: paused ? t('automations.resume') : t('automations.pause'),
                  disabled: !enabled,
                  onSelect: () => props.onToggle(task.id, paused),
                },
                {
                  key: 'delete',
                  label: t('automations.delete'),
                  icon: <TrashIcon size={13} />,
                  danger: true,
                  separated: true,
                  onSelect: () => setConfirming(true),
                },
              ]}
            />
          </div>
        </>
      )}
    </article>
  )
}
