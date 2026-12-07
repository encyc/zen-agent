/** The automations board. It is a timetable before it is a list: the 24-hour
 * rail answers "when", the groups answer "what needs me" in that order, and
 * every row carries one verb plus a menu. The page replaces the conversation,
 * so it brings its own way back and its own invitation when it is empty. */

import { useEffect, useMemo, useState } from 'react'
import {
  filterCounts,
  filterTasks,
  groupTasks,
  nextDueTask,
  scheduleRail,
  schedulerActionsEnabled,
  tzLabel,
  type Filter,
  type TaskGroup,
} from '../../state/automationsView.ts'
import {
  taskStatus,
  useAutomationsStore,
} from '../../state/automationsStore.ts'
import { useSettingsStore } from '../../state/stores'
import { useAppStore } from '../../state/appStore.ts'
import { showConversation } from '../../state/viewNav.ts'
import { useT } from '../../i18n/locale'
import { findKey, type MessageKey, type T } from '../../i18n/messages'
import { ArrowLeftIcon, PlusIcon, RefreshIcon, SearchIcon, WarningIcon } from '../icons'
import { TaskRow } from './TaskRow'
import { ScheduleRail } from './ScheduleRail'
import { NoticeBar } from './NoticeBar'
import { TaskDetailPage } from './TaskDetailPage'
import { AUTOMATION_TEMPLATES } from './templates'
import { useStuckHead } from './useStuckHead'
import css from './AutomationsPage.module.css'

const FILTERS: Array<{ key: Filter; label: MessageKey }> = [
  { key: 'all', label: 'automations.all' },
  { key: 'running', label: 'automations.filterRunning' },
  { key: 'done', label: 'automations.filterDone' },
  { key: 'failed', label: 'automations.filterFailed' },
]

/** One key per group, so the header cannot fall back to an empty string the
 * way a `.find()?.label ?? ''` can: the record is exhaustive by type. */
const GROUP_LABELS: Record<TaskGroup, MessageKey> = {
  live: 'automations.groupLive',
  attention: 'automations.groupAttention',
  upcoming: 'automations.groupUpcoming',
  paused: 'automations.groupPaused',
  finished: 'automations.groupFinished',
}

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
  const stop = useAutomationsStore((state) => state.stop)
  const clearError = useAutomationsStore((state) => state.clearError)
  const [filter, setFilter] = useState<Filter>('all')
  const [query, setQuery] = useState('')
  const [now, setNow] = useState(() => Date.now() / 1000)
  const [keepAwake, setKeepAwake] = useState<boolean | null>(null)
  const [detail, setDetail] = useState<string | 'new' | null>(null)
  const [templateId, setTemplateId] = useState<string | undefined>(undefined)
  const { stuck, onScroll } = useStuckHead()

  // A 1s tick keeps the live row's clock honest without push traffic.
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
      .then((frame) => {
        if (frame.type === 'error' || ('ok' in frame && frame.ok === false)) {
          setKeepAwake(!value)
        }
      })
      .catch(() => setKeepAwake(!value)) // a lost write snaps back, visibly
  }

  const backToChat = showConversation

  const openRun = (taskId: string) => {
    const task = tasks.find((candidate) => candidate.id === taskId)
    const session = task?.current?.run?.session
    if (task === undefined || session === undefined || session === '') return
    void import('../../state/automationNav.ts').then((module) =>
      module.openAutomationRun(task.project, session),
    )
  }

  const openNew = (template?: string) => {
    setTemplateId(template)
    setDetail('new')
  }

  const counts = filterCounts(tasks, requested)
  const statusOf = (task: (typeof tasks)[number]) => taskStatus(task, requested[task.id])
  const visible = useMemo(
    () => filterTasks(tasks, filter, query, requested),
    [tasks, filter, query, requested],
  )
  const groups = useMemo(() => {
    const statusOf = (task: (typeof tasks)[number]) => taskStatus(task, requested[task.id])
    return groupTasks(visible, statusOf)
  }, [visible, requested])
  const railEntries = useMemo(() => scheduleRail(tasks, now, RAIL_SPAN), [tasks, now])
  const next = useMemo(() => nextDueTask(tasks, now), [tasks, now])
  const tz = tzLabel(-new Date().getTimezoneOffset())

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
    <div className={css.page} data-automations-page onScroll={onScroll}>
      <div className={css.frame}>
        <div className={css.stickyHead} data-stuck={stuck || undefined}>
          <button type="button" className={css.backLink} data-back-to-chat onClick={backToChat}>
            <ArrowLeftIcon size={13} />
            {t('automations.backToChat')}
          </button>

          <header className={css.header}>
            <div className={css.titleBlock}>
              <h1 className={css.title}>{t('automations.title')}</h1>
            </div>
            <div className={css.headerActions}>
              <button
                type="button"
                className={css.ghost}
                data-automations-refresh
                onClick={() => void refresh()}
              >
                <RefreshIcon size={13} />
                {t('automations.refresh')}
              </button>
              <button
                type="button"
                className={css.primary}
                data-automations-create
                onClick={() => openNew()}
              >
                <PlusIcon size={13} />
                {t('automations.create')}
              </button>
            </div>
          </header>
        </div>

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
              setDetail(taskId)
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
                  onClick={() => openNew(template.id)}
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
              onClick={() => openNew()}
            >
              {t('automations.blankTask')}
            </button>
          </section>
        ) : (
          <>
            <ScheduleRail
              entries={railEntries}
              next={next}
              now={now}
              span={RAIL_SPAN}
              locale={locale}
              tz={tz}
              onOpen={(taskId) => setDetail(taskId)}
            />

            <div className={css.toolbar}>
              <div className={css.filters} role="group" aria-label={t('automations.filters')}>
                {FILTERS.map((entry) => (
                  <button
                    key={entry.key}
                    type="button"
                    aria-pressed={filter === entry.key}
                    className={filter === entry.key ? css.filterActive : css.filter}
                    data-automation-filter={entry.key}
                    onClick={() => setFilter(entry.key)}
                  >
                    {t(entry.label)}
                    <span className={css.filterCount}>{counts[entry.key]}</span>
                  </button>
                ))}
              </div>
              <label className={css.search}>
                <SearchIcon size={13} />
                <input
                  className={css.searchInput}
                  data-automations-search
                  type="search"
                  aria-label={t('automations.search')}
                  placeholder={t('automations.search')}
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                />
              </label>
            </div>

            {visible.length === 0 ? (
              <div className={css.nomatch} data-automations-nomatch>
                <span>{t('automations.noMatch')}</span>
                <button
                  type="button"
                  className={css.textButton}
                  data-automations-clear-filters
                  onClick={() => {
                    setFilter('all')
                    setQuery('')
                  }}
                >
                  {t('automations.clearFilters')}
                </button>
              </div>
            ) : (
              <div className={filter === 'all' ? css.list : `${css.list} ${css.listFlat}`}>
                {groups.map((group) => (
                  <section
                    key={group.group}
                    className={css.group}
                    data-task-group={group.group}
                    aria-label={t(GROUP_LABELS[group.group])}
                  >
                    {filter === 'all' && (
                      <header className={css.groupHead}>
                        <span className={css.groupLabel}>
                          {t(GROUP_LABELS[group.group])}
                        </span>
                        <span className={css.groupCount}>{group.tasks.length}</span>
                        <span className={css.groupRule} aria-hidden />
                      </header>
                    )}
                    {group.tasks.map((task) => (
                      <TaskRow
                        key={task.id}
                        task={task}
                        status={statusOf(task)}
                        now={now}
                        locale={locale}
                        schedulerActive={schedulerActionsEnabled(schedulerActive)}
                        onOpen={(taskId) => setDetail(taskId)}
                        onRun={(taskId) => void runNow(taskId)}
                        onView={(task) => openRun(task.id)}
                        onStop={(taskId) => void stop(taskId)}
                        onToggle={(taskId, enabled) => void setEnabled(taskId, enabled)}
                        onDelete={(taskId) => void remove(taskId)}
                      />
                    ))}
                  </section>
                ))}
              </div>
            )}

            <section className={css.templates} data-automations-templates>
              <span className={css.templatesLabel}>{t('automations.templates')}</span>
              <div className={css.templateRow}>
                {AUTOMATION_TEMPLATES.map((template) => (
                  <button
                    key={template.id}
                    type="button"
                    className={css.templateChip}
                    data-automation-template={template.id}
                    onClick={() => openNew(template.id)}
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
