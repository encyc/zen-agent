/** The Automations overview: the day's timetable, what the last rounds left
 * behind, and the way into a new task. The list of tasks lives in the panel
 * beside the rail — it is what picks the profile that replaces this page — so
 * the center answers "when" (the 24-hour rail), names the tasks that need
 * someone and why, carries a round's notices and refusals, and invites a
 * template when nothing is scheduled yet. */

import { useEffect, useMemo, useState } from 'react'
import type { AutomationTaskView } from '../../rpc/types.ts'
import {
  failureNote,
  groupTasks,
  nextDueTask,
  rowTime,
  scheduleRail,
  tzLabel,
} from '../../state/automationsView.ts'
import {
  taskStatus,
  useAutomationsStore,
} from '../../state/automationsStore.ts'
import type { TaskStatus } from '../../state/automationsStore.ts'
import { useAutomationsSelection } from '../../state/automationsSelection.ts'
import { useSettingsStore } from '../../state/stores'
import { useAppStore } from '../../state/appStore.ts'
import { useT } from '../../i18n/locale'
import { findKey, type MessageKey, type T } from '../../i18n/messages'
import { WarningIcon } from '../icons'
import { ScheduleRail } from './ScheduleRail'
import { NoticeBar } from './NoticeBar'
import { TaskDetailPage } from './TaskDetailPage'
import { AUTOMATION_TEMPLATES } from './templates'
import css from './AutomationsPage.module.css'
import rowCss from './TaskRow.module.css'

/** A template names its copy by convention (`automations.template.<id>.<part>`
 * with the id camel-cased). The ids are data, so the key is assembled at
 * runtime and then checked against the catalog; a template the catalog has not
 * caught up with shows its own authored title instead of a raw key. */
const templateKey = (id: string, part: 'title' | 'hint'): MessageKey | undefined =>
  findKey(
    `automations.template.${id.replace(/-(\w)/g, (_, c: string) => c.toUpperCase())}.${part}`,
  )

/** Catalog copy when the catalog has the key, else the data's own text. */
const renderCopy = (key: MessageKey | undefined, t: T, fallback: string): string =>
  key === undefined ? fallback : t(key)

const RAIL_SPAN = 86_400

/** The list's「需要关注」group, said aloud: the panel's row is one line and
 * keeps the reason for its tooltip, so the overview is where a failed round
 * explains itself. Newest failure first, as the panel orders them; a row
 * opens the profile, where the round can be run again. */
function AttentionCard(props: {
  tasks: AutomationTaskView[]
  statusOf: (task: AutomationTaskView) => TaskStatus
  now: number
  locale: 'zh' | 'en'
  onOpen(taskId: string): void
}) {
  const t = useT()
  if (props.tasks.length === 0) return null
  return (
    <section className={css.attention} data-automations-attention>
      <div className={css.attentionHead}>
        <h2 className={css.attentionTitle}>{t('automations.groupAttention')}</h2>
        <span className={css.attentionCount}>{props.tasks.length}</span>
      </div>
      {props.tasks.map((task) => {
        const status = props.statusOf(task)
        const time = rowTime(task, status, props.now, props.locale)
        const failure = failureNote(task, status)
        return (
          <button
            key={task.id}
            type="button"
            className={css.attentionRow}
            data-attention-task={task.id}
            onClick={() => props.onOpen(task.id)}
          >
            <span className={rowCss.mark} data-state={time.tone} aria-hidden />
            <span className={css.attentionText}>
              <span className={css.attentionName}>{task.title}</span>
              {failure !== '' && <span className={css.attentionNote}>{failure}</span>}
            </span>
            <span className={css.attentionTime} data-tone={time.tone}>
              {time.primary}
              {time.secondary !== '' && ` · ${time.secondary}`}
            </span>
          </button>
        )
      })}
    </section>
  )
}

export function AutomationsPage() {
  const t = useT()
  const locale = useSettingsStore((state) => state.locale)
  const tasks = useAutomationsStore((state) => state.tasks)
  const schedulerActive = useAutomationsStore((state) => state.schedulerActive)
  const requested = useAutomationsStore((state) => state.requested)
  const warnings = useAutomationsStore((state) => state.warnings)
  const error = useAutomationsStore((state) => state.error)
  const refresh = useAutomationsStore((state) => state.refresh)
  const clearError = useAutomationsStore((state) => state.clearError)
  const selection = useAutomationsSelection((state) => state.selection)
  const openTask = useAutomationsSelection((state) => state.openTask)
  const close = useAutomationsSelection((state) => state.close)
  const [now, setNow] = useState(() => Date.now() / 1000)
  const [keepAwake, setKeepAwake] = useState<boolean | null>(null)

  // A 1s tick keeps the rail's live marker and "next" honest without push
  // traffic.
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => clearInterval(timer)
  }, [])

  // The push stream is wired globally (frameRouter); mounting the page warms
  // the store.
  useEffect(() => {
    void refresh()
  }, [refresh])

  // Leaving the destination closes what it had open, as the board's own
  // choice closed when it unmounted.
  useEffect(() => () => close(), [close])

  // The keep-awake preference lives server-side (`prefs` op), read once.
  useEffect(() => {
    let cancelled = false
    useAppStore
      .getState()
      .client()
      .send({ type: 'prefs' })
      .then((frame) => {
        if (cancelled) return
        const prefs = (frame as { prefs?: Record<string, unknown> }).prefs
        setKeepAwake(prefs?.keep_awake !== false)
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [])

  const changeKeepAwake = (value: boolean) => {
    setKeepAwake(value) // answers at once; the server is the source of truth
    useAppStore
      .getState()
      .client()
      .send({ type: 'set_pref', name: 'keep_awake', value })
      .then((frame) => {
        if (frame.type === 'error' || ('ok' in frame && frame.ok === false)) {
          setKeepAwake(!value)
        }
      })
      .catch(() => setKeepAwake(!value)) // a lost write snaps back, visibly
  }

  const railEntries = useMemo(() => scheduleRail(tasks, now, RAIL_SPAN), [tasks, now])
  const next = useMemo(() => nextDueTask(tasks, now), [tasks, now])
  // The same derivation and order the panel's list uses, so a task is never
  // "needs attention" in one place and "upcoming" in the other.
  const attention = useMemo(() => {
    const statusOf = (task: AutomationTaskView) => taskStatus(task, requested[task.id])
    return groupTasks(tasks, statusOf).find((group) => group.group === 'attention')?.tasks ?? []
  }, [tasks, requested])
  const tz = tzLabel(-new Date().getTimezoneOffset())

  if (selection !== null) {
    return (
      <TaskDetailPage
        taskId={selection.kind === 'task' ? selection.taskId : null}
        templateId={selection.kind === 'new' ? selection.templateId : undefined}
        onBack={() => {
          close()
          void refresh()
        }}
      />
    )
  }

  return (
    <div className={css.page} data-automations-page>
      <div className={css.frame}>
        <p className={css.lede}>{t('automations.subtitle')}</p>

        {error !== null && (
          <div className={css.errorBar} data-automations-error role="alert">
            <WarningIcon size={13} />
            <span className={css.errorText}>{error}</span>
            <button type="button" className={css.dismiss} onClick={clearError} aria-label={t('automations.dismiss')}>
              ✕
            </button>
          </div>
        )}

        {warnings.length > 0 && (
          <div className={css.warnBar} data-automations-warnings>
            {warnings.slice(0, 2).map((warning) => (
              <span key={warning} className={css.warnRow}>
                <WarningIcon size={12} />
                {warning}
              </span>
            ))}
          </div>
        )}

        <NoticeBar
          onOpenSession={(taskId, session) => {
            const task = tasks.find((candidate) => candidate.id === taskId)
            if (task !== undefined && session !== '') {
              void import('../../state/automationNav.ts').then((module) =>
                module.openAutomationRun(task.project, session),
              )
            } else {
              openTask(taskId)
            }
          }}
        />

        {!schedulerActive && (
          <div className={css.inactive} data-scheduler-inactive>
            <WarningIcon size={13} />
            <span>{t('automations.schedulerInactive')}</span>
          </div>
        )}

        {tasks.length === 0 ? (
          <section className={css.empty} data-automations-empty>
            <h2 className={css.emptyTitle}>{t('automations.empty')}</h2>
            <p className={css.emptyBody}>{t('automations.emptyHint')}</p>
            <div className={css.templateGrid} data-automations-templates>
              {AUTOMATION_TEMPLATES.map((template) => (
                <button
                  key={template.id}
                  type="button"
                  className={css.templateCard}
                  data-automation-template={template.id}
                  onClick={() =>
                    useAutomationsSelection.getState().startCreate(template.id)
                  }
                >
                  <span className={css.templateTitle}>
                    {renderCopy(templateKey(template.id, 'title'), t, template.title[locale])}
                  </span>
                  <span className={css.templateHint}>
                    {renderCopy(templateKey(template.id, 'hint'), t, '')}
                  </span>
                </button>
              ))}
            </div>
            <button
              type="button"
              className={css.blankLink}
              data-automations-blank
              onClick={() => useAutomationsSelection.getState().startCreate()}
            >
              {t('automations.blankTask')}
            </button>
          </section>
        ) : (
          <>
            <div className={css.timetable}>
              <ScheduleRail
                entries={railEntries}
                next={next}
                now={now}
                span={RAIL_SPAN}
                locale={locale}
                tz={tz}
                onOpen={openTask}
              />
            </div>

            <AttentionCard
              tasks={attention}
              statusOf={(task) => taskStatus(task, requested[task.id])}
              now={now}
              locale={locale}
              onOpen={openTask}
            />

            <section className={css.templates} data-automations-templates>
              <span className={css.templatesLabel}>{t('automations.templates')}</span>
              <div className={css.templateRow}>
                {AUTOMATION_TEMPLATES.map((template) => (
                  <button
                    key={template.id}
                    type="button"
                    className={css.templateChip}
                    data-automation-template={template.id}
                    onClick={() =>
                      useAutomationsSelection.getState().startCreate(template.id)
                    }
                  >
                    {renderCopy(templateKey(template.id, 'title'), t, template.title[locale])}
                  </button>
                ))}
              </div>
            </section>
          </>
        )}

        <footer className={css.meta}>
          <label className={css.keepAwake} data-keep-awake>
            <input
              type="checkbox"
              checked={keepAwake !== false}
              onChange={(event) => changeKeepAwake(event.target.checked)}
            />
            <span>{t('automations.keepAwake')}</span>
          </label>
          <span className={css.tz} data-automations-tz>
            {tz}
          </span>
        </footer>
      </div>
    </div>
  )
}
