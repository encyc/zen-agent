/** Dual-mode right overview surface:
 *  - `compact`: floating inset card on the right side of the conversation canvas
 *    when the split work panel is closed (Screenshot 1).
 *  - `expanded`: full-height launcher and live session inspector inside the
 *    docked right panel (Screenshot 2). */

import { useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import { useAppStore } from '../../state/appStore'
import { useGitStore } from '../../state/gitStore'
import { useSettingsStore, useStatusStore, useWorkPanelStore } from '../../state/stores'
import { useT } from '../../i18n/locale'
import type { SubagentView } from '../../rpc/types'
import type { JobOutputResult, JobView } from '../../rpc/wire.gen'
import { formatDuration } from '../format'
import { summarizeGitChanges } from './gitChanges'
import { captureChatState } from '../pages/navigation'
import { flattenTodos } from '../composer/todos'
import {
  BotIcon,
  BranchIcon,
  CheckIcon,
  ChevronRightIcon,
  FolderIcon,
  ListTodoIcon,
  SearchIcon,
  SparkIcon,
  TerminalIcon,
  WarningIcon,
  XIcon,
} from '../icons'
import { StateDot } from '../primitives'
import {
  mergeExtensionItems,
  resolveText,
  useShellConfig,
} from '../../shell/index.ts'
import css from './OverviewSurface.module.css'

const NO_SUBAGENTS: SubagentView[] = []
const NO_JOBS: JobView[] = []
const NO_TODOS: Record<string, unknown>[] = []
const COLLAPSED_LIMIT = 4

export function OverviewSurface(props: { mode: 'compact' | 'expanded' }) {
  const t = useT()
  const connection = useAppStore((state) => state.connection)
  const changes = useGitStore((state) => state.changes)
  const status = useStatusStore((state) => state.status)
  const showTab = useWorkPanelStore((state) => state.showTab)
  const openHome = useWorkPanelStore((state) => state.openHome)
  const openSubagent = useWorkPanelStore((state) => state.openSubagent)
  const setOverviewOpen = useWorkPanelStore((state) => state.setOverviewOpen)
  const openSettings = useSettingsStore((state) => state.openSettings)

  const [query, setQuery] = useState('')
  const [showAllSubagents, setShowAllSubagents] = useState(false)
  const [showAllJobs, setShowAllJobs] = useState(false)

  // Seed git diff stats once when the surface mounts so Review shows live +N -M
  // even before the user opens the Git tab.
  useEffect(() => {
    if (connection !== 'ready' || changes !== null) return
    void useGitStore.getState().loadChanges()
  }, [connection, changes])

  const diff = useMemo(() => summarizeGitChanges(changes), [changes])
  const subagents = status?.subagents ?? NO_SUBAGENTS
  const jobs = status?.jobs ?? NO_JOBS
  const goal = status?.goal ?? null
  const todos = useMemo(() => flattenTodos(status?.todos ?? NO_TODOS), [status?.todos])
  const goalCount = goal !== null ? 1 : todos.length > 0 ? todos.length : 0

  const needle = query.trim().toLowerCase()
  const matches = (text: string) => needle === '' || text.toLowerCase().includes(needle)

  const openPlugins = () => {
    captureChatState()
    openSettings('plugins')
  }

  const shellConfig = useShellConfig()
  const allowedRightbar = shellConfig.features?.builtinRightbarTabs
  const allowRightbar = (kind: string) =>
    allowedRightbar === undefined || allowedRightbar.includes(kind)
  const allowPlugins =
    shellConfig.features?.pluginsNav !== false &&
    (shellConfig.features?.builtinSettingsTabs === undefined ||
      shellConfig.features.builtinSettingsTabs.includes('plugins'))

  const builtinTools = [
    ...(allowRightbar('git')
      ? [
          {
            id: 'git',
            label: t('panel.overview.review'),
            Icon: BranchIcon,
            onClick: () => showTab('git'),
            badge:
              diff.files > 0 ? (
                <span className={css.diffStat}>
                  <span className={css.diffPlus}>+{diff.plus}</span>
                  <span className={css.diffMinus}>-{diff.minus}</span>
                </span>
              ) : null,
            chevron: false,
          },
        ]
      : []),
    ...(allowRightbar('files')
      ? [
          {
            id: 'files',
            label: t('panel.files'),
            Icon: FolderIcon,
            onClick: () => showTab('files'),
            badge: null,
            chevron: false,
          },
        ]
      : []),
    ...(allowRightbar('terminal')
      ? [
          {
            id: 'terminal',
            label: t('panel.terminal'),
            Icon: TerminalIcon,
            onClick: () => showTab('terminal'),
            badge: null,
            chevron: false,
          },
        ]
      : []),
    ...(allowRightbar('memory')
      ? [
          {
            id: 'memory',
            label: t('panel.memory'),
            Icon: SparkIcon,
            onClick: () => showTab('memory'),
            badge: null,
            chevron: false,
          },
        ]
      : []),
    ...(allowPlugins
      ? [
          {
            id: 'plugins',
            label: t('panel.overview.plugins'),
            Icon: BotIcon,
            onClick: openPlugins,
            badge: null,
            chevron: true,
          },
        ]
      : []),
  ]
  const customToolEntries = (shellConfig.slots?.rightbarTabs ?? []).map((entry) => ({
    id: entry.id,
    label: resolveText(entry.label, entry.id),
    Icon: entry.icon,
    onClick: () => showTab(entry.id),
    badge: null,
    chevron: false,
  }))
  const tools = mergeExtensionItems<{
    id: string
    label: string
    Icon: React.ComponentType<{ size?: number }>
    onClick: () => void
    badge: React.ReactNode
    chevron: boolean
  }>(builtinTools, customToolEntries).filter(
    (tool) => props.mode === 'compact' || matches(tool.label),
  )

  const filteredSubagents =
    props.mode === 'compact'
      ? subagents
      : subagents.filter((entry) => matches(entry.name || entry.call_id))
  const visibleSubagents = showAllSubagents
    ? filteredSubagents
    : filteredSubagents.slice(0, COLLAPSED_LIMIT)

  const filteredJobs =
    props.mode === 'compact'
      ? jobs
      : jobs.filter((entry) => matches(entry.command || entry.id))
  // Running first: the list is an observation point, and what is still
  // moving is what the reader came to see. Finished work keeps its order.
  const orderedJobs = useMemo(
    () =>
      [...filteredJobs].sort(
        (a, b) =>
          Number(b.status === 'running') - Number(a.status === 'running') ||
          a.started_at - b.started_at,
      ),
    [filteredJobs],
  )
  const visibleJobs = showAllJobs
    ? orderedJobs
    : orderedJobs.slice(0, COLLAPSED_LIMIT)

  if (props.mode === 'compact') {
    return (
      <aside
        className={css.compactCard}
        aria-label={t('panel.overview')}
        data-overview-compact
      >
        <div className={css.compactHeader}>
          <span className={css.compactTitle}>{t('panel.overview')}</span>
          <button
            type="button"
            className={css.headerAction}
            aria-label={t('panel.overview.hide')}
            title={t('panel.overview.hide')}
            onClick={() => setOverviewOpen(false)}
          >
            <XIcon size={12} />
          </button>
        </div>

        <div className={css.toolList}>
          {tools.map(({ id, label, Icon, onClick, badge, chevron }) => (
            <button
              key={id}
              type="button"
              className={css.compactRow}
              data-overview-tool={id}
              onClick={onClick}
            >
              <Icon size={14} />
              <span className={css.rowLabel}>{label}</span>
              {badge}
              {chevron && <ChevronRightIcon size={12} className={css.chevron} />}
            </button>
          ))}
        </div>

        {(subagents.length > 0 || jobs.length > 0 || goalCount > 0) && (
          <div className={css.compactSections}>
            {subagents.length > 0 && (
              <button
                type="button"
                className={css.sectionRow}
                onClick={openHome}
              >
                <span className={css.sectionLabel}>{t('panel.overview.subagents')}</span>
                <span className={css.sectionCount}>{subagents.length}</span>
              </button>
            )}
            {jobs.length > 0 && (
              <button
                type="button"
                className={css.sectionRow}
                onClick={openHome}
              >
                <span className={css.sectionLabel}>{t('panel.overview.jobs')}</span>
                <span className={css.sectionCount}>{jobs.length}</span>
              </button>
            )}
            {goalCount > 0 && (
              <div className={css.compactGroup}>
                <button
                  type="button"
                  className={css.sectionRow}
                  onClick={openHome}
                >
                  <span className={css.sectionLabel}>{t('panel.overview.goals')}</span>
                  <span className={css.sectionCount}>{goalCount}</span>
                </button>
                {goal !== null && (
                  <button
                    type="button"
                    className={css.compactEntity}
                    title={goal.objective}
                    onClick={openHome}
                  >
                    <ListTodoIcon size={13} />
                    <span className={css.entityText}>{goal.objective}</span>
                  </button>
                )}
              </div>
            )}
          </div>
        )}
      </aside>
    )
  }

  return (
    <div className={css.expandedRoot} data-overview-expanded>
      <div className={css.searchWrap}>
        <SearchIcon size={14} className={css.searchIcon} />
        <input
          type="search"
          className={css.searchInput}
          value={query}
          placeholder={t('panel.overview.search')}
          aria-label={t('panel.overview.search')}
          onChange={(event) => setQuery(event.target.value)}
        />
      </div>

      <div className={css.expandedTools}>
        {tools.map(({ id, label, Icon, onClick, badge, chevron }) => (
          <button
            key={id}
            type="button"
            className={css.expandedRow}
            data-overview-tool={id}
            onClick={onClick}
          >
            <Icon size={15} />
            <span className={css.rowLabel}>{label}</span>
            {badge}
            {chevron && <ChevronRightIcon size={13} className={css.chevron} />}
          </button>
        ))}
      </div>

      {filteredSubagents.length > 0 && (
        <section className={css.expandedSection}>
          <div className={css.sectionHeading}>
            <span>{t('panel.overview.subagents')}</span>
            <span className={css.sectionCount}>{filteredSubagents.length}</span>
          </div>
          <div className={css.entityList}>
            {visibleSubagents.map((entry) => (
              <button
                key={entry.call_id}
                type="button"
                className={css.entityRow}
                onClick={() =>
                  openSubagent({
                    callId: entry.call_id,
                    name: entry.name || t('panel.subagent'),
                  })
                }
              >
                <StatusGlyph status={entry.status} />
                <span className={css.entityText}>{entry.name || entry.call_id}</span>
              </button>
            ))}
          </div>
          {filteredSubagents.length > COLLAPSED_LIMIT && (
            <button
              type="button"
              className={css.seeAll}
              onClick={() => setShowAllSubagents((value) => !value)}
            >
              {showAllSubagents ? t('panel.overview.showLess') : t('panel.overview.seeAll')}
            </button>
          )}
        </section>
      )}

      {filteredJobs.length > 0 && (
        <section className={css.expandedSection}>
          <div className={css.sectionHeading}>
            <span>{t('panel.overview.jobs')}</span>
            <span className={css.sectionCount}>
              {filteredJobs.length}
            </span>
          </div>
          <div className={css.entityList}>
            {visibleJobs.map((job) => (
              <JobRow key={job.id} job={job} />
            ))}
          </div>
          {filteredJobs.length > COLLAPSED_LIMIT && (
            <button
              type="button"
              className={css.seeAll}
              onClick={() => setShowAllJobs((value) => !value)}
            >
              {showAllJobs ? t('panel.overview.showLess') : t('panel.overview.seeAll')}
            </button>
          )}
        </section>
      )}

      {goalCount > 0 && (
        <section className={css.expandedSection}>
          <div className={css.sectionHeading}>
            <span>{t('panel.overview.goals')}</span>
            <span className={css.sectionCount}>{goalCount}</span>
          </div>
          <div className={css.entityList}>
            {goal !== null ? (
              <div className={clsx(css.entityRow, css.entityStatic)} title={goal.objective}>
                <StatusGlyph status={goal.status === 'running' ? 'running' : 'ok'} />
                <span className={css.entityText}>{goal.objective}</span>
              </div>
            ) : (
              todos.slice(0, COLLAPSED_LIMIT).map((task, idx) => (
                <div
                  key={`${idx}:${task.content}`}
                  className={clsx(css.entityRow, css.entityStatic)}
                  title={task.content}
                >
                  <StatusGlyph status={task.status === 'in_progress' ? 'running' : 'ok'} />
                  <span className={css.entityText}>{task.content}</span>
                </div>
              ))
            )}
          </div>
        </section>
      )}
    </div>
  )
}

function StatusGlyph({ status }: { status: string }) {
  if (status === 'running') {
    return (
      <span className={css.glyphRunning} aria-hidden>
        <StateDot state="running" size={7} />
      </span>
    )
  }
  if (status === 'error' || status === 'failed' || status === 'timed_out') {
    return <WarningIcon size={13} className={css.glyphError} />
  }
  return <CheckIcon size={13} className={css.glyphDone} />
}

/** One background job: what it is, whether it is still moving, and — on
 *  demand — what it printed. The status frame deliberately omits output (32
 *  retained jobs of 30 KB each would bloat every push), so opening a row is
 *  the moment the text is fetched, which is also when it has to be current. */
function JobRow({ job }: { job: JobView }) {
  const t = useT()
  const [open, setOpen] = useState(false)
  const [output, setOutput] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [failed, setFailed] = useState(false)
  const running = job.status === 'running'

  const elapsed = running
    ? Math.max(0, Date.now() / 1000 - job.started_at) * 1000
    : job.duration_ms
  const meta = [
    elapsed === null || elapsed === undefined ? null : formatDuration(elapsed),
    job.exit_code === null || job.exit_code === undefined || running
      ? null
      : `exit ${job.exit_code}`,
  ]
    .filter(Boolean)
    .join(' · ')

  const toggle = async () => {
    if (open) {
      setOpen(false)
      return
    }
    setOpen(true)
    setLoading(true)
    setFailed(false)
    try {
      const result = await useAppStore
        .getState()
        .client()
        .send<JobOutputResult>({ type: 'job_output', job_id: job.id }, 15000)
      if (result.ok === true) setOutput(result.output ?? '')
      else setFailed(true)
    } catch {
      setFailed(true)
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className={css.jobItem}>
      <button
        type="button"
        className={css.entityRow}
        data-job-status={job.status}
        title={job.command}
        aria-expanded={open}
        onClick={() => void toggle()}
      >
        <StatusGlyph status={job.status} />
        <span className={css.entityText}>{job.command}</span>
        {meta !== "" && <span className={css.jobMeta}>{meta}</span>}
        <ChevronRightIcon size={11} className={css.jobChevron} data-open={open || undefined} />
      </button>
      {open && (
        <pre className={css.jobOutput} data-empty={!loading && !failed && !output}>
          {loading
            ? '…'
            : failed
              ? t('tool.failed')
              : output === null || output === ''
                ? t('goal.panel.none')
                : output}
        </pre>
      )}
    </div>
  )
}
