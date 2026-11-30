/** One row on the dispatch board. The row answers what it is, when it fires
 * next and how the last round ended; the title is a stretched link into the
 * profile, and the right-hand controls carry the round's verbs. Destructive
 * work asks inline (a menu cannot hold a two-step confirmation open), so
 * deleting never happens on a single mistaken click. */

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
import { StopIcon, TrashIcon } from '../icons'
import { ActionMenu } from './ActionMenu'
import css from './TaskRow.module.css'

/** The last path segment, for the project column. */
function projectName(path: string): string {
  const parts = path.split(/[/\\]/).filter((part) => part !== '')
  return parts[parts.length - 1] ?? path
}

export function TaskRow(props: {
  task: AutomationTaskView
  status: TaskStatus
  now: number
  locale: 'zh' | 'en'
  schedulerActive: boolean
  onOpen(taskId: string): void
  onRun(taskId: string): void
  onView(task: AutomationTaskView): void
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

  return (
    <article
      className={css.row}
      data-task-card={task.id}
      data-state={time.tone}
      data-tone={tone}
      data-live={live !== null || undefined}
      data-paused={paused || undefined}
    >
      <span className={css.mark} data-state={time.tone} aria-hidden />

      <div className={css.body}>
        <div className={css.titleLine}>
          <button
            type="button"
            className={css.titleLink}
            data-card-open
            onClick={() => props.onOpen(task.id)}
          >
            {task.title}
          </button>
          {live !== null && (
            <span className={css.tag} data-tone={tone}>
              {t(statusKey(props.status))}
            </span>
          )}
        </div>
        <p className={css.prompt} title={task.prompt}>
          {task.prompt.replace(/\s+/g, ' ').trim()}
        </p>
        <div className={css.meta}>
          <span className={css.metaItem}>{scheduleText(task.schedule, props.locale)}</span>
          <span className={css.metaItem}>
            {task.permission === 'read-only' ? t('automations.readOnly') : t('automations.auto')}
          </span>
          <span className={`${css.metaItem} ${css.metaProject}`} title={task.project}>
            {projectName(task.project)}
          </span>
        </div>
        {failure !== '' && (
          <p className={css.failure} data-card-failure>
            {failure}
          </p>
        )}
      </div>

      <div className={css.when} data-tone={time.tone}>
        <span className={css.whenPrimary}>{time.primary}</span>
        {time.secondary !== '' && <span className={css.whenSecondary}>{time.secondary}</span>}
      </div>

      <div className={css.actions}>
        {confirming ? (
          <div
            className={css.confirm}
            data-card-confirm
            role="group"
            aria-label={t('automations.deletePrompt')}
            aria-live="polite"
          >
            <span className={css.confirmText}>{t('automations.deletePrompt')}</span>
            <button
              type="button"
              className={css.dangerButton}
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
              className={css.ghostButton}
              data-card-cancel-delete
              onClick={() => setConfirming(false)}
            >
              {t('automations.cancel')}
            </button>
          </div>
        ) : (
          <>
            {live !== null ? (
              <button
                type="button"
                className={css.quickPrimary}
                data-card-view
                onClick={() => props.onView(task)}
              >
                {t('automations.view')}
              </button>
            ) : (
              <button
                type="button"
                className={css.quick}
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
          </>
        )}
      </div>
    </article>
  )
}
