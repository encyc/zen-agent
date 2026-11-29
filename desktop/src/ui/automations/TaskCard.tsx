/** One task card on the automations page: status word, the derived line,
 * and the quick actions — all state comes in through props. */

import { useState } from 'react'
import type { AutomationTaskView } from '../../rpc/types.ts'
import type { TaskStatus } from '../../state/automationsStore.ts'
import { cardLine, scheduleText, type CardLine } from '../../state/automationsView.ts'
import { useT } from '../../i18n/locale'
import css from './TaskCard.module.css'

const STATUS_KEYS: Record<TaskStatus, string> = {
  running: 'automations.running',
  queued: 'automations.queued',
  failed: 'automations.failed',
  paused: 'automations.paused',
  completed: 'automations.completed',
  expired: 'automations.expired',
  ok: 'automations.ok',
}

export function TaskCard(props: {
  task: AutomationTaskView
  status: TaskStatus
  now: number
  locale: 'zh' | 'en'
  schedulerActive: boolean
  onRun(taskId: string): void
  onToggle(taskId: string, enabled: boolean): void
  onDelete(taskId: string): void
  onView(task: AutomationTaskView): void
  onOpenDetail(taskId: string): void
}) {
  const t = useT()
  const task = props.task
  const line: CardLine = cardLine(task, props.status, props.now, props.locale)
  const [confirming, setConfirming] = useState(false)
  const enabled = props.schedulerActive
  return (
    <div
      className={css.card}
      data-task-card={task.id}
      onClick={() => props.onOpenDetail(task.id)}
    >
      <div className={css.head}>
        <span className={`${css.mark} ${css[line.mark]}`} aria-hidden>
          {line.mark === 'running' ? '●' : line.mark === 'failed' ? '!' : '◔'}
        </span>
        <span className={css.title}>{task.title}</span>
        <span className={css.status}>{t(STATUS_KEYS[props.status])}</span>
      </div>
      <div className={css.schedule}>
        {scheduleText(task.schedule, props.locale)}
        {' · '}
        {task.permission === 'read-only' ? t('automations.readOnly') : t('automations.auto')}
      </div>
      <div className={`${css.line} ${css[`mark-${line.mark}`]}`}>{line.text}</div>
      <div className={css.actions} onClick={(event) => event.stopPropagation()}>
        {line.view && (
          <button
            type="button"
            className={css.action}
            data-card-view
            onClick={() => props.onView(task)}
          >
            {t('automations.view')}
          </button>
        )}
        <button
          type="button"
          className={css.action}
          data-card-run
          disabled={!enabled}
          title={enabled ? undefined : t('automations.schedulerInactive')}
          onClick={() => props.onRun(task.id)}
        >
          {t('automations.run')}
        </button>
        <button
          type="button"
          className={css.action}
          data-card-toggle
          disabled={!enabled}
          onClick={() => props.onToggle(task.id, task.status === 'paused')}
        >
          {task.status === 'paused' ? t('automations.resume') : t('automations.pause')}
        </button>
        <button
          type="button"
          className={`${css.action} ${css.danger}`}
          data-card-delete
          onClick={() => {
            // Two clicks, three seconds apart maximum (spec §7.8).
            if (confirming) {
              props.onDelete(task.id)
              setConfirming(false)
            } else {
              setConfirming(true)
              setTimeout(() => setConfirming(false), 3000)
            }
          }}
        >
          {confirming ? t('automations.deleteConfirm') : t('automations.delete')}
        </button>
      </div>
    </div>
  )
}
