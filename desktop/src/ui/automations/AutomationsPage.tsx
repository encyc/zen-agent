/** The automations page. Status first: when a round is live, a strip above
 * the grid answers "what is happening right now" before anything else.
 * Management chrome (keep-awake, timezone) sinks to a quiet meta line at the
 * bottom; the template shelf shrinks to a quiet row once tasks exist and only
 * blooms as the empty state. Every visible state comes from the automations
 * store; every button answers at once. */

import { useEffect, useMemo, useState } from 'react'
import {
  inFlightSessions,
  taskStatus,
  useAutomationsStore,
  type InFlightRun,
} from '../../state/automationsStore.ts'
import {
  filterTasks,
  schedulerActionsEnabled,
  tzLabel,
  type Filter,
} from '../../state/automationsView.ts'
import { useSettingsStore } from '../../state/stores'
import { useAppStore } from '../../state/appStore.ts'
import { useT } from '../../i18n/locale'
import { TaskCard } from './TaskCard'
import { NoticeBar } from './NoticeBar'
import { TaskDetailPage } from './TaskDetailPage'
import css from './AutomationsPage.module.css'

const FILTERS: Array<{ key: Filter; label: string }> = [
  { key: 'all', label: 'automations.all' },
  { key: 'running', label: 'automations.filterRunning' },
  { key: 'done', label: 'automations.filterDone' },
  { key: 'failed', label: 'automations.filterFailed' },
]

/** Placeholder shelf (the templates module owns the real ones). */
const TEMPLATE_PLACEHOLDERS = ['standup', 'risk-scan', 'deps', 'uncommitted'] as const

const templateKey = (id: string): string =>
  `automations.template.${id.replace(/-(\w)/g, (_, c: string) => c.toUpperCase())}.title`

export function AutomationsPage() {
  const t = useT()
  const locale = useSettingsStore((state) => state.locale)
  const tasks = useAutomationsStore((state) => state.tasks)
  const schedulerActive = useAutomationsStore((state) => state.schedulerActive)
  const warnings = useAutomationsStore((state) => state.warnings)
  const error = useAutomationsStore((state) => state.error)
  const requested = useAutomationsStore((state) => state.requested)
  const refresh = useAutomationsStore((state) => state.refresh)
  const runNow = useAutomationsStore((state) => state.runNow)
  const setEnabled = useAutomationsStore((state) => state.setEnabled)
  const remove = useAutomationsStore((state) => state.remove)
  const clearError = useAutomationsStore((state) => state.clearError)
  const [filter, setFilter] = useState<Filter>('all')
  const [query, setQuery] = useState('')
  const [now, setNow] = useState(() => Date.now() / 1000)
  const [keepAwake, setKeepAwake] = useState<boolean | null>(null)
  const [detail, setDetail] = useState<string | 'new' | null>(null)
  const [templateId, setTemplateId] = useState<string | undefined>(undefined)

  // A 1s tick keeps the live strip's elapsed seconds honest without push traffic.
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => clearInterval(timer)
  }, [])

  // The push stream is wired globally (frameRouter); mounting the page warms
  // the store.
  useEffect(() => {
    void refresh()
  }, [refresh])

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
      .catch(() => setKeepAwake(!value)) // a lost write snaps back, visibly
  }

  const openRun = (task: {
    project: string
    current: { run: { session: string } | null } | null
  }) => {
    const session = task.current?.run?.session
    if (!session) return
    void import('../../state/automationNav.ts').then((module) =>
      module.openAutomationRun(task.project, session),
    )
  }

  const visible = useMemo(
    () => filterTasks(tasks, filter, query, now),
    [tasks, filter, query, now],
  )
  const statusOf = (task: (typeof tasks)[number]) => taskStatus(task, requested[task.id])
  const live: InFlightRun[] = Object.values(inFlightSessions(tasks)).sort(
    (a, b) => a.startedAt - b.startedAt,
  )
  const projectOf = (taskId: string) =>
    tasks.find((task) => task.id === taskId)?.project ?? ''

  if (detail !== null) {
    return (
      <TaskDetailPage
        taskId={detail === 'new' ? null : detail}
        templateId={templateId}
        onBack={() => {
          setDetail(null)
          setTemplateId(undefined)
          void refresh()
        }}
      />
    )
  }

  return (
    <div className={css.page} data-automations-page>
      <header className={css.header}>
        <div className={css.titleBlock}>
          <h1 className={css.title}>{t('automations.title')}</h1>
          <p className={css.subtitle}>{t('automations.subtitle')}</p>
        </div>
        <div className={css.headerActions}>
          <button
            type="button"
            className={css.ghost}
            data-automations-refresh
            onClick={() => void refresh()}
          >
            {t('automations.refresh')}
          </button>
          <button
            type="button"
            className={css.primary}
            data-automations-create
            onClick={() => {
              setTemplateId(undefined)
              setDetail('new')
            }}
          >
            {t('automations.create')}
          </button>
        </div>
      </header>

      {live.length > 0 && (
        <section className={css.liveStrip} data-automations-live>
          <span className={css.liveLabel}>{t('automations.liveLabel')}</span>
          {live.map((run) => (
            <button
              key={run.runId}
              type="button"
              className={css.liveItem}
              data-automation-live-item={run.taskId}
              onClick={() => {
                const session =
                  tasks.find((task) => task.id === run.taskId)?.current?.run?.session ?? ''
                if (session !== '') {
                  void import('../../state/automationNav.ts').then((module) =>
                    module.openAutomationRun(projectOf(run.taskId), session),
                  )
                }
              }}
            >
              <span className={css.liveDot} aria-hidden>●</span>
              <span className={css.liveTitle}>{run.title}</span>
              <span className={css.liveMeta}>
                {t('automations.liveRun', {
                  n: run.runNumber,
                  seconds: Math.max(0, Math.floor(now - run.startedAt)),
                })}
              </span>
            </button>
          ))}
        </section>
      )}

      {error !== null && (
        <div className={css.errorBar} data-automations-error role="alert">
          <span>{error}</span>
          <button type="button" className={css.ghost} onClick={clearError}>
            ✕
          </button>
        </div>
      )}

      {warnings.length > 0 && (
        <div className={css.warnBar}>
          {warnings.slice(0, 2).map((warning) => (
            <span key={warning}>{warning}</span>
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
            setDetail(taskId)
          }
        }}
      />

      {!schedulerActive && (
        <div className={css.warnBar} data-scheduler-inactive>
          {t('automations.schedulerInactive')}
        </div>
      )}

      {tasks.length === 0 ? (
        <div className={css.empty} data-automations-empty>
          <p className={css.emptyTitle}>{t('automations.empty')}</p>
          <p className={css.subtitle}>{t('automations.emptyHint')}</p>
          <div className={css.templateGrid} data-automations-templates>
            {TEMPLATE_PLACEHOLDERS.map((id) => (
              <button
                key={id}
                type="button"
                className={css.templateCard}
                data-automation-template={id}
                onClick={() => {
                  setTemplateId(id)
                  setDetail('new')
                }}
              >
                {t(templateKey(id))}
              </button>
            ))}
          </div>
        </div>
      ) : (
        <>
          <div className={css.toolbar}>
            <div className={css.filters} role="tablist">
              {FILTERS.map((entry) => (
                <button
                  key={entry.key}
                  type="button"
                  role="tab"
                  aria-selected={filter === entry.key}
                  className={filter === entry.key ? css.filterActive : css.filter}
                  data-automation-filter={entry.key}
                  onClick={() => setFilter(entry.key)}
                >
                  {t(entry.label)}
                </button>
              ))}
            </div>
            <input
              className={css.search}
              data-automations-search
              type="search"
              placeholder={t('automations.search')}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </div>

          {visible.length === 0 && (
            <div className={css.nomatch} data-automations-nomatch>
              {t('automations.noMatch')}
            </div>
          )}

          <div className={css.grid}>
            {visible.map((task) => (
              <TaskCard
                key={task.id}
                task={task}
                status={statusOf(task)}
                now={now}
                locale={locale}
                schedulerActive={schedulerActionsEnabled(schedulerActive)}
                onRun={(id) => void runNow(id)}
                onToggle={(id, enabled) => void setEnabled(id, enabled)}
                onDelete={(id) => void remove(id)}
                onView={(task) => openRun(task)}
                onOpenDetail={(id) => setDetail(id)}
              />
            ))}
          </div>

          <section className={css.templates} data-automations-templates>
            <span className={css.templatesLabel}>{t('automations.templates')}</span>
            <div className={css.templateRow}>
              {TEMPLATE_PLACEHOLDERS.map((id) => (
                <button
                  key={id}
                  type="button"
                  className={css.templateChip}
                  data-automation-template={id}
                  onClick={() => {
                    setTemplateId(id)
                    setDetail('new')
                  }}
                >
                  {t(templateKey(id))}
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
          {tzLabel(-new Date().getTimezoneOffset())}
        </span>
      </footer>
    </div>
  )
}
