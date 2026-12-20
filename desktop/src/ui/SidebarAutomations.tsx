/** The Automations destination's list: every task, grouped by how soon it
 * needs someone, one line each with its next round at the far end. The page
 * beside it is the day's timetable, and — once a row is picked — that task's
 * profile. */

import { useEffect, useMemo, useState } from 'react'
import {
  filterTasks,
  groupTasks,
  schedulerActionsEnabled,
  type TaskGroup,
} from '../state/automationsView.ts'
import { taskStatus, useAutomationsStore } from '../state/automationsStore.ts'
import { useAutomationsSelection } from '../state/automationsSelection.ts'
import { useSettingsStore } from '../state/stores'
import { useT } from '../i18n/locale'
import type { MessageKey } from '../i18n/messages'
import { Tooltip } from './primitives'
import { PlusIcon } from './icons'
import { TaskRow } from './automations/TaskRow'
import { openLiveRun } from './automations/openRun'
import { PanelFilter, PanelHead } from './PanelParts'
import css from './Sidebar.module.css'

/** One key per group, so the head cannot fall back to an empty string the
 * way a `.find()?.label ?? ''` can: the record is exhaustive by type. */
const GROUP_LABELS: Record<TaskGroup, MessageKey> = {
  live: 'automations.groupLive',
  attention: 'automations.groupAttention',
  upcoming: 'automations.groupUpcoming',
  paused: 'automations.groupPaused',
  finished: 'automations.groupFinished',
}

export function SidebarAutomations() {
  const t = useT()
  const locale = useSettingsStore((state) => state.locale)
  const tasks = useAutomationsStore((state) => state.tasks)
  const requested = useAutomationsStore((state) => state.requested)
  const schedulerActive = useAutomationsStore((state) => state.schedulerActive)
  const runNow = useAutomationsStore((state) => state.runNow)
  const setEnabled = useAutomationsStore((state) => state.setEnabled)
  const remove = useAutomationsStore((state) => state.remove)
  const stop = useAutomationsStore((state) => state.stop)
  const selection = useAutomationsSelection((state) => state.selection)
  const openTask = useAutomationsSelection((state) => state.openTask)
  const startCreate = useAutomationsSelection((state) => state.startCreate)
  const [query, setQuery] = useState('')
  // A 1s tick keeps the row's clock honest without push traffic.
  const [now, setNow] = useState(() => Date.now() / 1000)

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => clearInterval(timer)
  }, [])

  const statusOf = useMemo(
    () => (task: (typeof tasks)[number]) => taskStatus(task, requested[task.id]),
    [requested],
  )
  const visible = useMemo(
    () => filterTasks(tasks, 'all', query, requested),
    [tasks, query, requested],
  )
  const groups = useMemo(() => groupTasks(visible, statusOf), [visible, statusOf])
  const openId = selection?.kind === 'task' ? selection.taskId : null

  return (
    <>
      <PanelHead
        title={t('panel.automations.title')}
        action={
          <Tooltip label={t('automations.create')} side="bottom" align="end">
            <button
              type="button"
              className={css.create}
              data-automations-create
              aria-label={t('automations.create')}
              onClick={() => startCreate()}
            >
              <PlusIcon size={14} />
            </button>
          </Tooltip>
        }
      />
      <PanelFilter
        value={query}
        onChange={setQuery}
        label={t('automations.search')}
        clearLabel={t('sidebar.clearSearch')}
        inputData={{ 'data-automations-search': '' }}
        clearData={{ 'data-automations-clear-filters': '' }}
      />
      <div className={css.body} data-automations-list>
        {tasks.length === 0 ? (
          <div className={css.listEmpty} data-automations-list-empty>
            {t('automations.empty')}
          </div>
        ) : visible.length === 0 ? (
          <div className={css.listEmpty} data-automations-nomatch>
            {t('automations.noMatch')}
          </div>
        ) : (
          groups.map((group) => (
            <section
              key={group.group}
              data-task-group={group.group}
              aria-label={t(GROUP_LABELS[group.group])}
            >
              <div className={css.sectionHead} data-rule>
                <span className={css.sectionLabel}>{t(GROUP_LABELS[group.group])}</span>
                <span className={css.sectionCount}>{group.tasks.length}</span>
                <span className={css.sectionRule} aria-hidden />
              </div>
              {group.tasks.map((task) => (
                <TaskRow
                  key={task.id}
                  task={task}
                  status={statusOf(task)}
                  now={now}
                  locale={locale}
                  schedulerActive={schedulerActionsEnabled(schedulerActive)}
                  current={openId === task.id}
                  onOpen={openTask}
                  onRun={(taskId) => void runNow(taskId)}
                  onView={(taskId) => openLiveRun(tasks, taskId)}
                  onStop={(taskId) => void stop(taskId)}
                  onToggle={(taskId, enabled) => void setEnabled(taskId, enabled)}
                  onDelete={(taskId) => {
                    void remove(taskId).then(() => {
                      // A profile of a task that is gone has nothing left to
                      // show but its missing state; the overview is kinder.
                      if (openId === taskId) useAutomationsSelection.getState().close()
                    })
                  }}
                />
              ))}
            </section>
          ))
        )}
      </div>
    </>
  )
}
