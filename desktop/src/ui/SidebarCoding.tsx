/** The coding sidebar body: pinned sessions and the project groups (zen-agent
 * sessions always belong to a project; there is no project-less section) —
 * with search and file actions, and collapsible project groups paginated ten
 * rows at a time. Session rows keep the dsh pattern: hover-revealed menu
 * trigger, inline rename, two-step delete. Rendered inside the sidebar shell,
 * which owns the brand header, the mode switcher and the footer. */

import { useEffect, useMemo, useRef, useState, type MouseEvent } from 'react'
import { createPortal } from 'react-dom'
import { useAppStore } from '../state/appStore'
import { PANE_CAP, usePanesStore } from '../state/sessionPanes'
import { isBlockedSession } from '../state/sessionSelectors'
import {
  currentPending,
  useNoticeStore,
  useProjectStore,
  useSessionStore,
  useSettingsStore,
  useStatusStore,
} from '../state/stores'
import {
  mergeProjects,
  projectRowCount,
  sessionSections,
  type SidebarProjectGroup,
} from '../state/sessionGroups'
import { armDelete, deleteArmed } from '../state/armedDelete'
import { showConversation } from '../state/viewNav'
import { useT } from '../i18n/locale'
import type { SessionSummary } from '../rpc/types'
import { Tooltip } from './primitives'
import {
  ChatIcon,
  ChevronDownIcon,
  FileIcon,
  FolderIcon,
  ForkIcon,
  MoreIcon,
  PinIcon,
  PlusIcon,
} from './icons'
import { formatAge } from './format'
import { pickProjectFolder, pickSessionFileToOpen } from './sessions/fileDialog'
import { useActivityStore } from '../state/sessionActivity.ts'
import css from './Sidebar.module.css'
import { useDismiss } from './useDismiss'

interface RowMenu {
  path: string
  left: number
  top: number
}

interface ProjectMenu {
  path: string
  root: string
  left: number
  top: number
}

const SECTION_KEY = 'zen.sidebar.sections'

function readClosedSections(): string[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(SECTION_KEY) ?? '[]')
    return Array.isArray(value)
      ? value.filter((entry): entry is string => typeof entry === 'string')
      : []
  } catch {
    return []
  }
}

export function SidebarCoding() {
  const t = useT()
  const sessions = useSessionStore((state) => state.sessions)
  const currentPath = useSessionStore((state) => state.currentPath)
  const collapsedProjects = useSessionStore((state) => state.collapsedProjects)
  const toggleProject = useSessionStore((state) => state.toggleProject)
  const projectEntries = useProjectStore((state) => state.projects)
  const addProject = useProjectStore((state) => state.addProject)
  const openProject = useAppStore((state) => state.openProject)
  const deleteProject = useAppStore((state) => state.deleteProject)
  const newSession = useAppStore((state) => state.newSession)
  const renameSession = useAppStore((state) => state.renameSession)
  const togglePin = useAppStore((state) => state.togglePin)
  const deleteSession = useAppStore((state) => state.deleteSession)
  const archiveSession = useAppStore((state) => state.archiveSession)
  const forkSession = useAppStore((state) => state.forkSession)
  const openSession = useAppStore((state) => state.openSession)
  const pending = useStatusStore((state) => currentPending(state.status).length)
  const [menu, setMenu] = useState<RowMenu | null>(null)
  const [armed, setArmed] = useState<string | null>(null)
  const [projectMenu, setProjectMenu] = useState<ProjectMenu | null>(null)
  const [armedProject, setArmedProject] = useState<string | null>(null)
  const [editing, setEditing] = useState<string | null>(null)
  // Pages revealed per project: one on open, +1 per "more" click. Keyed by
  // project so an expand survives a session-list refresh.
  const [projectPages, setProjectPages] = useState<Record<string, number>>({})
  const [closedSections, setClosedSections] = useState<string[]>(readClosedSections)
  const menuRef = useRef<HTMLDivElement | null>(null)
  const projectMenuRef = useRef<HTMLDivElement | null>(null)
  const triggerRef = useRef<HTMLButtonElement | null>(null)

  const { pinned, projects } = useMemo(() => {
    const sections = sessionSections(sessions, '')
    return {
      pinned: sections.pinned,
      projects: mergeProjects(sections.projects, projectEntries, ''),
    }
  }, [sessions, projectEntries])
  const current = sessions.find((session) => session.path === currentPath) ?? null
  const menuSession = menu === null ? null : sessions.find((session) => session.path === menu.path) ?? null
  const empty = pinned.length === 0 && projects.length === 0

  const openMenu = (event: MouseEvent<HTMLButtonElement>, path: string) => {
    event.stopPropagation()
    if (menu?.path === path) {
      closeMenu()
      return
    }
    triggerRef.current = event.currentTarget
    const rect = event.currentTarget.getBoundingClientRect()
    // Open leftward: a right-aligned panel would cover the next rows' triggers.
    const left = Math.max(8, rect.left - 176 - 4)
    setMenu({ path, left, top: rect.bottom + 4 })
  }

  const closeMenu = (restoreFocus = false) => {
    setMenu(null)
    setArmed(null)
    if (restoreFocus) triggerRef.current?.focus()
  }

  const closeProjectMenu = () => {
    setProjectMenu(null)
    setArmedProject(null)
  }

  const openProjectMenu = (
    event: MouseEvent<HTMLButtonElement>,
    path: string,
    root: string,
  ) => {
    event.stopPropagation()
    if (projectMenu?.root === root) {
      closeProjectMenu()
      return
    }
    // One floating surface at a time: a row menu left open behind this one
    // would sit on top of it.
    closeMenu()
    const rect = event.currentTarget.getBoundingClientRect()
    setArmedProject(null)
    setProjectMenu({
      path,
      root,
      left: Math.max(8, rect.left - 176 - 4),
      top: rect.bottom + 4,
    })
  }

  const toggleSection = (name: string) => {
    setClosedSections((value) => {
      const next = value.includes(name)
        ? value.filter((entry) => entry !== name)
        : [...value, name]
      try {
        localStorage.setItem(SECTION_KEY, JSON.stringify(next))
      } catch {
        // ignore
      }
      return next
    })
  }
  const projectsClosed = closedSections.includes('projects')

  const commitRename = (path: string, title: string) => {
    setEditing(null)
    const previous = sessions.find((session) => session.path === path)
    const next = title.trim()
    if (next !== '' && next !== (previous?.title || previous?.name || '')) void renameSession(path, next)
  }

  const deleteRow = (path: string) => {
    if (deleteArmed(armed, path)) {
      setArmed(null)
      setMenu(null)
      void deleteSession(path)
      return
    }
    setArmed(armDelete(armed, path))
  }

  useEffect(() => {
    if (menu === null) return
    menuRef.current?.querySelector<HTMLButtonElement>('[role="menuitem"]')?.focus()
  }, [menu])

  useEffect(() => {
    if (projectMenu === null) return
    projectMenuRef.current?.querySelector<HTMLButtonElement>('[role="menuitem"]')?.focus()
  }, [projectMenu])

  useDismiss({
    inside: [menuRef],
    active: menu !== null,
    onDismiss: closeMenu,
    onEscape: () => closeMenu(true),
    // A second click on the row that owns this menu toggles it rather than
    // closing and immediately reopening it.
    isInside: (target) =>
      target instanceof Element &&
      target.closest('[data-session-path]')?.getAttribute('data-session-path') === menu?.path,
    // Capture phase: App's document listener would otherwise cancel the run
    // before this menu sees the Escape.
    captureEscape: true,
  })

  useDismiss({
    inside: [projectMenuRef],
    active: projectMenu !== null,
    onDismiss: closeProjectMenu,
    onEscape: closeProjectMenu,
    captureEscape: true,
  })

  const renderRow = (session: SessionSummary, showProject = false) => (
    <SessionRow
      key={session.path}
      path={session.path}
      title={session.title || session.name}
      messages={session.messages}
      updatedAt={session.updated_at}
      model={session.model}
      project={session.project}
      derivedFrom={session.derived_from}
      showProject={showProject}
      current={session.path === currentPath}
      pinned={session.pinned === true}
      blocked={isBlockedSession(session, currentPath)}
      pending={session.path === currentPath ? pending : 0}
      editing={editing === session.path}
      menuOpen={menu?.path === session.path}
      onOpen={() => {
        showConversation()
        void openSession(session.path)
      }}
      onMenu={(event) => openMenu(event, session.path)}
      onRename={(title) => commitRename(session.path, title)}
      onCancelRename={() => setEditing(null)}
    />
  )

  const createProject = async () => {
    const path = await pickProjectFolder()
    if (path === null) return
    addProject(path)
    await openProject(path)
  }

  const newSessionIn = async (path: string) => {
    // A deliberate new conversation: boot that project fresh rather than
    // resuming its latest and switching away one frame later.
    showConversation()
    await openProject(path, null)
    await newSession()
  }

  const renderProject = (group: SidebarProjectGroup) => {
    const projectRoot = group.root !== '' ? group.root : (group.path ?? '')
    const collapsed = collapsedProjects.includes(group.project)
    const pages = projectPages[group.project] ?? 1
    const rows = group.sessions.slice(0, projectRowCount(group.sessions.length, pages))
    const hidden = group.sessions.length - rows.length
    return (
      <section
        key={group.project}
        className={css.projectGroup}
        data-project-group={group.project}
        data-sidebar-project-group={group.project}
        aria-labelledby={`project-${group.project}`}
      >
        <div className={css.projectHeader}>
          <button
            type="button"
            id={`project-${group.project}`}
            className={css.projectToggle}
            aria-label={t('sidebar.projectGroup', { name: group.project })}
            aria-expanded={!collapsed}
            onClick={() => toggleProject(group.project)}
          >
            <ChevronDownIcon
              size={13}
              className={css.projectChevron}
              data-collapsed={collapsed || undefined}
            />
            <FolderIcon size={13} />
            <span className={css.projectName}>{group.project}</span>
          </button>
          {group.path !== null && (
            <span className={css.projectActions}>
              <button
                type="button"
                className={css.projectAction}
                data-new-session
                aria-label={t('sidebar.newInProject', { name: group.project })}
                onClick={() => void newSessionIn(group.path as string)}
              >
                <PlusIcon size={12} />
              </button>
              <button
                type="button"
                className={css.projectAction}
                data-project-menu
                aria-label={t('sidebar.projectActions', { name: group.project })}
                aria-haspopup="menu"
                aria-expanded={projectMenu?.root === projectRoot}
                onClick={(event) =>
                  openProjectMenu(event, group.path as string, projectRoot)
                }
              >
                <MoreIcon size={12} />
              </button>
            </span>
          )}
        </div>
        <div
          className={css.projectBody}
          hidden={collapsed}
          aria-hidden={collapsed || undefined}
          {...(collapsed ? ({ inert: '' } as Record<string, string>) : {})}
        >
          {rows.map((session) => renderRow(session))}
          {rows.length === 0 && (
            <div className={css.sectionEmpty}>{t('sidebar.projectEmpty')}</div>
          )}
          {hidden > 0 && (
            <button
              type="button"
              className={css.loadMore}
              onClick={() =>
                setProjectPages((value) => ({
                  ...value,
                  [group.project]: (value[group.project] ?? 1) + 1,
                }))
              }
            >
              {t('sidebar.more', { count: hidden })}
            </button>
          )}
        </div>
      </section>
    )
  }

  return (
    <>
      {pinned.length > 0 && (
        <section className={css.pinned} data-sidebar-section="pinned" aria-labelledby="pinned-label">
          <div className={css.sectionToolbar}>
            <span id="pinned-label" className={css.sectionLabel}>{t('sidebar.pinned')}</span>
          </div>
          <div className={css.pinnedList}>{pinned.map((session) => renderRow(session, true))}</div>
        </section>
      )}

      <div className={css.sectionToolbar} data-sidebar-section="projects">
        <button
          type="button"
          className={css.sectionToggle}
          aria-expanded={!projectsClosed}
          aria-label={t(projectsClosed ? 'sidebar.expandSection' : 'sidebar.collapseSection', {
            name: t('sidebar.projects'),
          })}
          onClick={() => toggleSection('projects')}
        >
          <ChevronDownIcon
            size={12}
            className={css.sectionChevron}
            data-collapsed={projectsClosed || undefined}
          />
          <span className={css.sectionLabel}>{t('sidebar.projects')}</span>
        </button>
        <SessionTools />
        <Tooltip label={t('sidebar.newProject')}>
          <button
            type="button"
            className={css.toolbarButton}
            aria-label={t('sidebar.newProject')}
            onClick={() => void createProject()}
          >
            <PlusIcon size={13} />
          </button>
        </Tooltip>
      </div>
      {!projectsClosed && (
        <div className={css.projectList}>
          {projects.map(renderProject)}
          {empty && (
            <div className={css.empty}>
              <ChatIcon size={16} />
              <span>{t('sidebar.empty')}</span>
            </div>
          )}
        </div>
      )}

      {menu !== null && menuSession !== null &&
        createPortal(
          <div
            ref={menuRef}
            className={css.menu}
            role="menu"
            tabIndex={-1}
            style={{ left: menu.left, top: menu.top }}
            onKeyDown={(event) => {
              if (event.key === 'Tab') {
                event.preventDefault()
                closeMenu(true)
                return
              }
              if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
              event.preventDefault()
              const items = [
                ...(menuRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]') ?? []),
              ]
              if (items.length === 0) return
              const from = items.indexOf(document.activeElement as HTMLButtonElement)
              const next =
                (from + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length
              items[next]?.focus()
            }}
          >
            {/* One menu for every row: rename, pin, fork, archive, delete all
                address the row's own path, so a session you are not looking
                at offers exactly what the open one does. Undo/compact stay out
                — they rewrite the conversation on screen and belong to the
                composer, not to a row menu. */}
            <button
              type="button"
              role="menuitem"
              className={css.menuItem}
              onClick={() => {
                setEditing(menuSession.path)
                setMenu(null)
              }}
            >
              {t('session.rename')}
            </button>
            <button
              type="button"
              role="menuitem"
              className={css.menuItem}
              onClick={() => {
                setMenu(null)
                void togglePin(menuSession.path, menuSession.pinned === true)
              }}
            >
              {menuSession.pinned ? t('session.unpin') : t('session.pin')}
            </button>
            <button
              type="button"
              role="menuitem"
              className={css.menuItem}
              onClick={() => {
                setMenu(null)
                // Forking the open session lands in the fork; forking another
                // row only adds it to that project's list.
                if (menuSession.path === currentPath) showConversation()
                void forkSession(menuSession.path)
              }}
            >
              {t('session.fork')}
            </button>
            {/* Reversible: one click, no arm. No transcript yet — nothing to put away. */}
            {(menuSession.messages > 0 || menuSession.path === currentPath) && (
              <button
                type="button"
                role="menuitem"
                className={css.menuItem}
                onClick={() => {
                  setMenu(null)
                  void archiveSession(menuSession.path, true)
                }}
              >
                {t('session.archive')}
              </button>
            )}
            {/* Open beside the conversation: same project only (frames are
                project-filtered on the wire), while the strip has room — and
                never for the session already on screen, whose dead click
                would read as "the button is broken". */}
            {menuSession.path !== currentPath &&
              menuSession.project_path !== undefined &&
              menuSession.project_path !== '' &&
              menuSession.project_path === (current?.project_path ?? null) &&
              !usePanesStore.getState().panes.some((pane) => pane.path === menuSession.path) &&
              usePanesStore.getState().panes.length < PANE_CAP && (
                <button
                  type="button"
                  role="menuitem"
                  className={css.menuItem}
                  data-open-split
                  onClick={() => {
                    setMenu(null)
                    void usePanesStore.getState().open(menuSession.path)
                  }}
                >
                  {t('panes.openInSplit')}
                </button>
              )}
            <button
              type="button"
              role="menuitem"
              className={css.menuItemDanger}
              onClick={() => deleteRow(menuSession.path)}
            >
              {deleteArmed(armed, menuSession.path)
                ? t('session.deleteArmed')
                : t('session.delete')}
            </button>
          </div>,
          document.body,
        )}
      {projectMenu !== null &&
        createPortal(
          <div
            ref={projectMenuRef}
            className={css.menu}
            role="menu"
            tabIndex={-1}
            style={{ left: projectMenu.left, top: projectMenu.top }}
            onKeyDown={(event) => {
              if (event.key !== 'Tab') return
              event.preventDefault()
              closeProjectMenu()
            }}
          >
            <button
              type="button"
              role="menuitem"
              className={css.menuItem}
              onClick={() => {
                const path = projectMenu.path
                closeProjectMenu()
                void newSessionIn(path)
              }}
            >
              {t('sidebar.new')}
            </button>
            {/* Two steps, same as a session row: the first click says what
                will be lost, the second does it. A project with a live run is
                refused by the host, whose notice says why. */}
            {armedProject === projectMenu.root ? (
              <>
                <div className={css.menuHint}>{t('project.deleteHint')}</div>
                <button
                  type="button"
                  role="menuitem"
                  className={css.menuItemDanger}
                  data-project-delete-confirm
                  onClick={() => {
                    const target = projectMenu
                    closeProjectMenu()
                    void deleteProject(target.path, target.root)
                  }}
                >
                  {t('project.deleteArmed')}
                </button>
              </>
            ) : (
              <button
                type="button"
                role="menuitem"
                className={css.menuItemDanger}
                data-project-delete
                onClick={() => setArmedProject(projectMenu.root)}
              >
                {t('project.delete')}
              </button>
            )}
          </div>,
          document.body,
        )}
    </>
  )
}

function SessionTools() {
  const t = useT()
  const importSession = useAppStore((state) => state.importSession)
  const exportSession = useAppStore((state) => state.exportSession)
  const [exportOpen, setExportOpen] = useState(false)
  const exportRef = useRef<HTMLDivElement | null>(null)

  useDismiss({
    inside: [exportRef],
    active: exportOpen,
    onDismiss: () => setExportOpen(false),
    captureEscape: true,
  })

  const openFile = async () => {
    const path = await pickSessionFileToOpen()
    if (path !== null) await importSession(path)
  }

  const exportAs = async (format: 'md' | 'html') => {
    setExportOpen(false)
    const path = await exportSession(format)
    if (path !== null) {
      useNoticeStore.getState().show({ kind: 'info', text: t('session.exported', { path }) })
    }
  }

  return (
    <div className={css.toolbarActions}>
      <Tooltip label={t('sidebar.import')}>
        <button
          type="button"
          className={css.toolbarButton}
          aria-label={t('sidebar.import')}
          onClick={() => void openFile()}
        >
          <FolderIcon size={13} />
        </button>
      </Tooltip>
      <div className={css.exportAnchor} ref={exportRef}>
        <Tooltip label={t('sidebar.export')}>
          <button
            type="button"
            className={css.toolbarButton}
            aria-label={t('sidebar.export')}
            aria-haspopup="menu"
            aria-expanded={exportOpen}
            onClick={() => setExportOpen((value) => !value)}
          >
            <FileIcon size={13} />
          </button>
        </Tooltip>
        {exportOpen && (
          <div className={css.exportMenu} role="menu" data-export-menu>
            <button
              type="button"
              role="menuitem"
              className={css.menuItem}
              onClick={() => void exportAs('md')}
            >
              {t('session.exportMarkdown')}
            </button>
            <button
              type="button"
              role="menuitem"
              className={css.menuItem}
              onClick={() => void exportAs('html')}
            >
              {t('session.exportHtml')}
            </button>
          </div>
        )}
      </div>
      <Tooltip label={t('sidebar.new')}>
        <button
          type="button"
          className={css.toolbarButton}
          aria-label={t('sidebar.new')}
          onClick={() => {
            showConversation()
            void useAppStore.getState().newSession()
          }}
        >
          <PlusIcon size={14} />
        </button>
      </Tooltip>
    </div>
  )
}

function SessionRow(props: {
  path: string
  title: string
  messages: number
  updatedAt?: number
  model?: string
  project?: string
  derivedFrom?: string
  showProject: boolean
  current: boolean
  pinned: boolean
  blocked: boolean
  pending: number
  editing: boolean
  menuOpen: boolean
  onOpen(): void
  onMenu(event: MouseEvent<HTMLButtonElement>): void
  onRename(title: string): void
  onCancelRename(): void
}) {
  const t = useT()
  const locale = useSettingsStore((state) => state.locale)
  const sessionTime = useSettingsStore((state) => state.sessionTime)
  const lineage = props.derivedFrom
    ? t('session.forkedFrom', { name: props.derivedFrom })
    : null
  // A run in any slot lights the row: the current one, a side pane, a
  // background slot whose pane was already closed, or a detached window's
  // session. The activity store is the source of truth, so the dot clears on
  // the run's own end (or its prompt reply) rather than on the next poll.
  const running = useActivityStore((state) => state.running[props.path] !== undefined)
  const sub = [
    `${props.messages} ${t('session.messages')}`,
    props.showProject ? props.project ?? '' : '',
    props.model ?? '',
    sessionTime ? formatAge(props.updatedAt, locale) : '',
  ]
    .filter((part) => part !== '')
    .join(' · ')
  return (
    <div
      className={css.sessionRow}
      data-session-path={props.path}
      data-current={props.current || undefined}
      data-blocked={props.blocked || undefined}
      aria-disabled={props.blocked || undefined}
      onClick={props.blocked ? undefined : props.onOpen}
      role="button"
      tabIndex={0}
      title={props.blocked ? t('sidebar.blockedSession') : lineage ?? props.title}
      onKeyDown={(event) => {
        // Nested controls (the menu trigger, the rename input) handle their own
        // Enter; only the focused row itself opens the session.
        if (event.key === 'Enter' && !props.blocked && event.target === event.currentTarget) {
          props.onOpen()
        }
      }}
    >
      <div className={css.sessionIcon}>
        <ChatIcon size={14} />
      </div>
      <div className={css.sessionMeta}>
        {props.editing ? (
          <RenameInput
            value={props.title}
            label={t('topbar.title')}
            onCommit={props.onRename}
            onCancel={props.onCancelRename}
          />
        ) : (
          <span className={css.sessionTitle}>{props.title}</span>
        )}
        <span className={css.sessionSub}>{sub}</span>
      </div>
      {running && (
        <span
          className={css.sessionRunning}
          data-session-running
          title={t('session.running')}
          aria-label={t('session.running')}
          role="img"
        />
      )}
      {props.current && props.pending > 0 && (
        <span className={css.sessionPending}>{t('session.pending', { count: props.pending })}</span>
      )}
      {props.derivedFrom && (
        <span className={css.sessionLineage} title={lineage ?? undefined}>
          <ForkIcon size={10} />
        </span>
      )}
      {props.pinned && (
        <span className={css.sessionPin}><PinIcon size={11} /></span>
      )}
      <button
        type="button"
        className={css.rowMenuTrigger}
        data-action="menu"
        aria-label={t('sidebar.actions')}
        aria-haspopup="menu"
        aria-expanded={props.menuOpen}
        onClick={props.onMenu}
      >
        <MoreIcon size={13} />
      </button>
    </div>
  )
}

function RenameInput(props: {
  value: string
  label: string
  onCommit(title: string): void
  onCancel(): void
}) {
  const [draft, setDraft] = useState(props.value)
  const settled = useRef(false)
  const commit = () => {
    if (settled.current) return
    settled.current = true
    props.onCommit(draft)
  }
  const cancel = () => {
    if (settled.current) return
    settled.current = true
    props.onCancel()
  }
  return (
    <input
      className={css.renameInput}
      aria-label={props.label}
      value={draft}
      autoFocus
      onClick={(event) => event.stopPropagation()}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={cancel}
      onKeyDown={(event) => {
        event.stopPropagation()
        if (event.key === 'Enter') {
          event.preventDefault()
          commit()
        } else if (event.key === 'Escape') {
          event.preventDefault()
          cancel()
        }
      }}
    />
  )
}