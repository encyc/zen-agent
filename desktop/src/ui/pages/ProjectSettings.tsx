/** Project registry, as a master/detail page.
 *
 * The list answers "which projects do I have and how alive are they"; the
 * detail pane answers "what is true about this one". Everything that belongs
 * to a single project — the memory switch and its AGENTS.md nudge, archived
 * sessions, relocate, delete — lives on the right, so the list stays a scannable
 * index instead of a wall of controls.
 *
 * Changing a directory moves the project's state to the renamed folder's key;
 * removing a project only forgets the registration — files are never touched. */

import { useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import { useAppStore } from '../../state/appStore'
import { lastProjectCwd } from '../../state/lastCwd'
import { projectRows, type ProjectRowData } from '../../state/projectRows'
import { resolveBrowse, type Browse } from '../../state/projectSelection'
import {
  withMemoryState,
  type MemoryByRoot,
  type MemoryState,
} from '../../state/memorySwitch'
import {
  useArchivedStore,
  useProjectStore,
  useSessionStore,
  useSettingsStore,
} from '../../state/stores'
import type { SessionSummary } from '../../rpc/types'
import { useT } from '../../i18n/locale'
import { frameErrorNotice } from '../../rpc/frames'
import { formatAge } from '../format'
import { pickProjectFolder } from '../sessions/fileDialog'
import { ArrowLeftIcon, ChatIcon, FolderIcon, PlusIcon, XIcon } from '../icons'
import css from './ProjectSettings.module.css'

interface MemoryFrame {
  type: 'result'
  ok: boolean
  root?: string
  enabled?: boolean
  source?: string
  entries?: number
}

/** One row of the index: identity, one stat line, and whether it is open. */
function ProjectRow({
  row,
  active,
  selected,
  onSelect,
}: {
  row: ProjectRowData
  active: boolean
  selected: boolean
  onSelect: () => void
}) {
  const t = useT()
  return (
    <button
      type="button"
      className={clsx(css.indexRow, selected && css.indexRowSelected)}
      data-project-row={row.path}
      data-selected={selected || undefined}
      aria-current={selected ? 'true' : undefined}
      onClick={onSelect}
    >
      <span className={css.indexIcon} aria-hidden>
        <FolderIcon size={14} />
      </span>
      <span className={css.indexCopy}>
        <span className={css.indexName}>
          {row.name}
          {active ? <span className={css.currentTag}>{t('settings.projectCurrent')}</span> : null}
        </span>
        <span className={css.indexPath}>{row.path}</span>
        <span className={css.indexStat}>
          {t('settings.projectSessions', { count: row.stat.sessions })}
          {row.archived > 0 ? ` · ${t('settings.projectArchived', { count: row.archived })}` : ''}
        </span>
      </span>
    </button>
  )
}

/** The detail pane: everything that belongs to the selected project. */
function ProjectDetail({
  row,
  active,
  memory,
  onToggleMemory,
  archived,
  onBack,
}: {
  row: ProjectRowData
  active: boolean
  memory: MemoryState | null
  onToggleMemory: (root: string, enabled: boolean) => Promise<void>
  archived: SessionSummary[]
  onBack: () => void
}) {
  const t = useT()
  const locale = useSettingsStore((state) => state.locale)
  const updateProject = useProjectStore((state) => state.updateProject)
  const openProject = useAppStore((state) => state.openProject)
  const deleteProject = useAppStore((state) => state.deleteProject)
  const relocateProject = useAppStore((state) => state.relocateProject)
  const newSession = useAppStore((state) => state.newSession)
  const archiveSession = useAppStore((state) => state.archiveSession)
  const setView = useSettingsStore((state) => state.setView)

  const { path, root, name, registered, stat } = row
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [armed, setArmed] = useState(false)
  const [target, setTarget] = useState<string | null>(null)
  const [archivesOpen, setArchivesOpen] = useState(false)
  const [memoryBusy, setMemoryBusy] = useState(false)
  const [memoryError, setMemoryError] = useState(false)

  // The confirmation dialogs belong to the project that opened them.
  useEffect(() => {
    setArmed(false)
    setTarget(null)
    setArchivesOpen(false)
    setError(null)
  }, [path])

  async function open() {
    if (busy) return
    setBusy(true)
    try {
      await openProject(path)
      setView('chat')
    } finally {
      setBusy(false)
    }
  }

  async function startSession() {
    if (busy) return
    setBusy(true)
    try {
      await openProject(path)
      await newSession()
      setView('chat')
    } finally {
      setBusy(false)
    }
  }

  async function remove() {
    if (busy) return
    setBusy(true)
    setError(null)
    try {
      const ok = await deleteProject(path, root)
      if (!ok) setError(t('settings.projectDeleteFailed'))
      else setArmed(false)
    } finally {
      setBusy(false)
    }
  }

  async function chooseTarget() {
    if (busy || active) return
    const picked = await pickProjectFolder()
    if (picked === null || picked === path) return
    setError(null)
    setTarget(picked)
  }

  async function relocate() {
    if (busy || target === null) return
    setBusy(true)
    setError(null)
    try {
      const frame = await relocateProject(root, target)
      if (frame.type === 'error') {
        // A sanitized code picks the copy; the short server message is the
        // fallback when it carries no safe detail.
        const detail = frameErrorNotice(frame, locale) ?? String(frame.message ?? '')
        setError(t('settings.projectRelocateFailed', { message: detail }))
        return
      }
      if (registered) updateProject(path, target)
      setTarget(null)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className={css.detail} data-project-detail={path}>
      <button type="button" className={css.backLink} onClick={onBack}>
        <ArrowLeftIcon size={13} />
        <span>{t('settings.projectsBack')}</span>
      </button>

      <header className={css.detailHead}>
        <h3 className={css.detailName}>
          {name}
          {active ? <span className={css.currentTag}>{t('settings.projectCurrent')}</span> : null}
        </h3>
        <p className={css.detailPath}>{path}</p>
        {registered ? null : (
          <p className={css.detailNote}>{t('settings.projectFromSessions')}</p>
        )}
      </header>

      <div className={css.detailActions}>
        <button type="button" className={css.primary} disabled={busy} onClick={() => void open()}>
          {active ? t('settings.projectOpenCurrent') : t('settings.projectOpen')}
        </button>
        <button type="button" className={css.action} disabled={busy} onClick={() => void startSession()}>
          <ChatIcon size={11} />
          <span>{t('settings.projectNewSession')}</span>
        </button>
      </div>

      <dl className={css.stats}>
        <div className={css.stat}>
          <dt>{t('settings.projectSessionsLabel')}</dt>
          <dd>{stat.sessions}</dd>
        </div>
        <div className={css.stat}>
          <dt>{t('settings.projectArchivedLabel')}</dt>
          <dd>{archived.length}</dd>
        </div>
        <div className={css.stat}>
          <dt>{t('settings.projectLastUsedLabel')}</dt>
          <dd>{stat.last > 0 ? formatAge(stat.last, locale) : t('settings.projectNever')}</dd>
        </div>
      </dl>

      <div className={css.section}>
        <div className={css.sectionHead}>
          <h4 className={css.sectionTitle}>{t('settings.projectMemory')}</h4>
          <button
            type="button"
            role="switch"
            aria-checked={memory?.enabled === true}
            aria-label={`${t('settings.projectMemory')} — ${name}`}
            className={css.memorySwitch}
            disabled={memory === null || memoryBusy}
            onClick={() => {
              if (memory === null) return
              setMemoryError(false)
              setMemoryBusy(true)
              void onToggleMemory(root, !memory.enabled)
                .catch(() => setMemoryError(true))
                .finally(() => setMemoryBusy(false))
            }}
          >
            <span className={css.memoryThumb} />
          </button>
        </div>
        {memory === null ? (
          <p className={css.sectionValue}>{t('settings.projectMemoryReading')}</p>
        ) : (
          <p className={css.sectionValue} data-memory-source={memory.source}>
            {memory.enabled ? t('settings.memoryOn') : t('settings.memoryOff')}
            {memory.entries > 0
              ? ` · ${t('settings.projectMemoryCount', { count: memory.entries })}`
              : ''}
          </p>
        )}
        {memory?.enabled === true ? (
          <p className={css.sectionNote} data-project-memory-hint>
            {t('settings.projectMemoryHint')}
          </p>
        ) : null}
        {memoryError && <p className={css.error}>{t('settings.memoryToggleFailed')}</p>}
      </div>

      {archived.length > 0 ? (
        <div className={css.section}>
          <button
            type="button"
            className={css.archiveToggle}
            data-archived-toggle
            onClick={() => setArchivesOpen((open) => !open)}
          >
            {archivesOpen ? '▾' : '▸'} {t('settings.projectArchived', { count: archived.length })}
          </button>
          {archivesOpen ? (
            <div className={css.archiveList} data-archived-list>
              {archived.map((session) => (
                <div key={session.path} className={css.archiveRow} data-archived-path={session.path}>
                  <span className={css.archiveTitle}>{session.title || session.name}</span>
                  <span className={css.archiveWhen}>
                    {t('settings.projectArchivedAt', {
                      when: formatAge(session.archived_at, locale),
                    })}
                  </span>
                  <button
                    type="button"
                    className={css.action}
                    onClick={() => void archiveSession(session.path, false)}
                  >
                    {t('session.restore')}
                  </button>
                </div>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}

      <div className={css.dangerZone}>
        <button
          type="button"
          className={css.action}
          disabled={busy || active}
          title={active ? t('settings.projectRelocateActive') : undefined}
          onClick={() => void chooseTarget()}
        >
          <FolderIcon size={11} />
          <span>{t('settings.projectRelocate')}</span>
        </button>
        <button
          type="button"
          className={clsx(css.action, css.actionDanger)}
          data-project-delete
          disabled={busy}
          onClick={() => setArmed(true)}
        >
          <XIcon size={11} />
          <span>{t('project.delete')}</span>
        </button>
      </div>

      {active ? <p className={css.hint}>{t('settings.projectRelocateActive')}</p> : null}
      {armed ? (
        <div className={css.confirm} data-project-delete-confirm>
          <span className={css.confirmText}>
            {t('settings.projectDeleteConfirm', {
              name,
              count: stat.sessions + archived.length,
              path,
            })}
          </span>
          <button type="button" className={css.action} disabled={busy} onClick={() => setArmed(false)}>
            {t('settings.projectRelocateCancel')}
          </button>
          <button
            type="button"
            className={clsx(css.action, css.confirmAction)}
            disabled={busy}
            onClick={() => void remove()}
          >
            {t('settings.projectDeleteAction')}
          </button>
        </div>
      ) : null}
      {target !== null ? (
        <div className={css.confirm} data-project-confirm>
          <span className={css.confirmText}>
            {t('settings.projectRelocateConfirm', { count: stat.sessions, path: target })}
          </span>
          <button
            type="button"
            className={css.action}
            disabled={busy}
            onClick={() => setTarget(null)}
          >
            {t('settings.projectRelocateCancel')}
          </button>
          <button
            type="button"
            className={clsx(css.action, css.confirmAction)}
            disabled={busy}
            onClick={() => void relocate()}
          >
            {t('settings.projectRelocateAction')}
          </button>
        </div>
      ) : null}
      {error !== null ? <div className={css.error}>{error}</div> : null}
    </section>
  )
}

export function ProjectSettings() {
  const t = useT()
  const projects = useProjectStore((state) => state.projects)
  const addProject = useProjectStore((state) => state.addProject)
  const sessions = useSessionStore((state) => state.sessions)
  const archived = useArchivedStore((state) => state.archived)
  const refreshSessions = useAppStore((state) => state.refreshSessions)
  const refreshArchivedSessions = useAppStore((state) => state.refreshArchivedSessions)
  const current = useAppStore(() => lastProjectCwd())

  // Narrow layout: the index and the detail share one column, so a back-out
  // has to be explicit state rather than a derived fallback.
  const [browse, setBrowse] = useState<Browse>({ kind: 'index' })

  useEffect(() => {
    void refreshSessions()
    void refreshArchivedSessions()
  }, [refreshSessions, refreshArchivedSessions])

  const rows = useMemo(
    () => projectRows(sessions, projects, archived),
    [sessions, projects, archived],
  )

  const { selected: selectedPath, showIndex } = resolveBrowse(rows, browse, current)
  const selectedRow = rows.find((row) => row.path === selectedPath) ?? null

  // One memory switch per project: the server answers per root, so the list
  // asks for the projects it shows instead of reusing the open one's state.
  const [memoryByRoot, setMemoryByRoot] = useState<MemoryByRoot>({})
  // Registered folders that hold no session yet still get a row (and a switch),
  // so their state has to be asked for by their own resolved root: the server
  // is what turns a registered path into a canonical project root.
  const roots = useMemo(
    () =>
      Array.from(
        new Set([...rows.map((row) => row.root), ...projects.map((entry) => entry.path)]),
      )
        .sort()
        .join('\n'),
    [rows, projects],
  )

  useEffect(() => {
    let cancelled = false
    for (const root of roots.split('\n').filter(Boolean)) {
      void useAppStore
        .getState()
        .client()
        .send<MemoryFrame>({ type: 'memory_state', project: root })
        .then((frame) => {
          if (cancelled || frame.type !== 'result' || frame.ok !== true) return
          const answered = frame.root
          if (typeof answered !== 'string') return
          setMemoryByRoot((map) =>
            withMemoryState(map, {
              root: answered,
              enabled: frame.enabled === true,
              source: String(frame.source ?? 'default'),
              entries: Number(frame.entries ?? 0),
            }),
          )
        })
        .catch(() => {
          // A project whose state cannot be read simply shows no switch.
        })
    }
    return () => {
      cancelled = true
    }
  }, [roots])

  const toggleMemory = async (root: string, enabled: boolean) => {
    const frame = await useAppStore
      .getState()
      .client()
      .send<MemoryFrame>({ type: 'memory_set', project: root, enabled })
    if (frame.type !== 'result' || frame.ok !== true) {
      throw new Error('memory_set failed')
    }
    const answered = frame.root
    if (typeof answered !== 'string') return
    setMemoryByRoot((map) =>
      withMemoryState(map, {
        root: answered,
        enabled: frame.enabled === true,
        source: String(frame.source ?? 'default'),
        entries: Number(frame.entries ?? 0),
      }),
    )
  }

  const add = async () => {
    const path = await pickProjectFolder()
    if (path === null) return
    addProject(path)
  }

  const archivedFor = (root: string) =>
    archived.filter(
      (session) =>
        (session.project_path ?? '') === root ||
        (session.project_path ?? '').startsWith(`${root}/`),
    )

  return (
    <div className={css.page}>
      <section className={css.cardBlock}>
        <div className={css.cardHeadline}>
          <div className={css.headCopy}>
            <h2 className={css.cardHeading}>{t('settings.projectsList')}</h2>
            <p className={css.cardCaption}>{t('settings.projectsListCaption')}</p>
          </div>
          <button type="button" className={css.addButton} onClick={() => void add()}>
            <PlusIcon size={12} />
            <span>{t('settings.projectAdd')}</span>
          </button>
        </div>

        {rows.length === 0 ? (
          <div className={css.empty}>{t('settings.projectsEmpty')}</div>
        ) : (
          <div className={css.split} data-show-index={showIndex || undefined}>
            <nav className={css.index} aria-label={t('settings.projectsList')}>
              {rows.map((row) => (
                <ProjectRow
                  key={row.path}
                  row={row}
                  active={current === row.path || current === row.root}
                  selected={row.path === selectedPath}
                  onSelect={() => setBrowse({ kind: 'row', path: row.path })}
                />
              ))}
            </nav>
            {selectedRow !== null ? (
              <ProjectDetail
                key={selectedRow.path}
                row={selectedRow}
                active={current === selectedRow.path || current === selectedRow.root}
                memory={memoryByRoot[selectedRow.root] ?? null}
                onToggleMemory={toggleMemory}
                archived={archivedFor(selectedRow.root)}
                onBack={() => setBrowse({ kind: 'index' })}
              />
            ) : null}
          </div>
        )}
      </section>
    </div>
  )
}
