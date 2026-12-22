/** Unified full-width app top banner: macOS traffic lights + sidebar toggle +
 * search on the left, project crumb · inline-rename session title in the middle,
 * and overview + right-panel toggles on the right — all centered on one bar. */

import { useState, useRef, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import { useAppStore } from '../state/appStore'
import { inFlightSessions, useAutomationsStore } from '../state/automationsStore'
import { goAutomations } from '../state/automationNav'
import { usePaletteStore, useSessionStore, useWorkPanelStore } from '../state/stores'
import { useT } from '../i18n/locale'
import {
  FolderIcon,
  ListIcon,
  PanelLeftIcon,
  PanelRightIcon,
  SearchIcon,
} from './icons'
import { captureChatState } from './pages/navigation'
import { BrandMark } from './BrandMark'
import { ZenWordmark } from './ZenWordmark'
import { Tooltip } from './primitives'
import { useShellConfig } from '../shell/index.ts'
import css from './ConversationTopbar.module.css'

interface ConversationTopbarProps {
  collapsed: boolean
  /** A detached session window has no sidebar: the toggle seat stays hidden. */
  detached?: boolean
  /** Optional static title (e.g. Automations view) replacing the session crumb. */
  pageTitle?: string
  onToggleSidebar(): void
}

export function ConversationTopbar(props: ConversationTopbarProps) {
  const t = useT()
  const shellConfig = useShellConfig()
  const TopbarRight = shellConfig.slots?.topbarRight
  const brand = shellConfig.brand
  const sessions = useSessionStore((state) => state.sessions)
  const currentPath = useSessionStore((state) => state.currentPath)
  const current = sessions.find((session) => session.path === currentPath) ?? null
  const renameSession = useAppStore((state) => state.renameSession)
  const rightbarOpen = useWorkPanelStore((state) => state.open)
  const overviewOpen = useWorkPanelStore((state) => state.overviewOpen)
  const toggleOverview = useWorkPanelStore((state) => state.toggleOverview)
  const origin = current?.origin ?? ''
  const automationTasks = useAutomationsStore((state) => state.tasks)
  const originRun = origin === 'automation'
    ? inFlightSessions(automationTasks)[currentPath ?? ''] ?? null
    : null

  const title = current?.title || current?.name || t('topbar.untitled')
  const [editing, setEditing] = useState(false)
  const inputRef = useRef<HTMLInputElement | null>(null)
  const settled = useRef(false)

  const startEditing = () => {
    settled.current = false
    setEditing(true)
  }

  const finishEditing = (commit: boolean) => {
    if (settled.current) return
    settled.current = true
    setEditing(false)
    if (!commit) return
    const next = inputRef.current?.value.trim() ?? ''
    const path = current?.path ?? currentPath
    if (next !== '' && next !== title && path !== null) {
      void renameSession(path, next)
    }
  }

  const onTitleKeyDown = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'Enter') {
      event.preventDefault()
      finishEditing(true)
    } else if (event.key === 'Escape') {
      event.stopPropagation()
      finishEditing(false)
    }
  }

  const sidebarExpanded = !props.collapsed && !props.detached

  return (
    <div
      className={css.root}
      role="toolbar"
      aria-label={t('topbar.conversation')}
      /* deep: the whole bar drags the window wherever it is not an explicit
         control, including the crumb spans and the empty middle. A bare
         attribute only fires when the mousedown target is this element, so
         any child (a flexed heading, a gap) shadows it and drag dies. */
      data-tauri-drag-region="deep"
      data-collapsed={props.collapsed || undefined}
    >
      {/* The seat is exactly the frame's left track — rail plus panel, as the
          frame solved it (a narrow window clamps the panel) — so the title
          cluster keeps the pane edge beside it. */}
      <div
        className={css.sidebarSlot}
        style={sidebarExpanded ? { width: 'var(--ds-left-track)' } : undefined}
      >
        <div className={css.brand}>
          <div className={css.brandMark} aria-hidden>
            <BrandMark size={16} />
          </div>
          {brand?.title !== undefined ? (
            <span className={css.titleStatic}>{brand.title}</span>
          ) : (
            <ZenWordmark height={12} />
          )}
        </div>
        <div className={css.leftActions}>
          {!props.detached && (
            <Tooltip label="⌘B" side="bottom">
              <button
                type="button"
                className={css.button}
                onClick={props.onToggleSidebar}
                aria-label={props.collapsed ? t('topbar.expandSidebar') : 'toggle sidebar'}
              >
                <PanelLeftIcon size={15} />
              </button>
            </Tooltip>
          )}
          <Tooltip label="⌘K" side="bottom">
            <button
              type="button"
              className={css.button}
              aria-label={t('topbar.search')}
              onClick={() => usePaletteStore.getState().openPalette()}
            >
              <SearchIcon size={14} />
            </button>
          </Tooltip>
        </div>
      </div>

      <div className={css.titleWrap}>
        {props.pageTitle !== undefined ? (
          <h1 className={css.titleHeading}>
            <span className={css.titleStatic}>{props.pageTitle}</span>
          </h1>
        ) : (
          <>
            {origin === 'automation' && (
              <button
                type="button"
                className={css.originChip}
                data-topbar-origin
                title={t('automations.originChip')}
                onClick={() => {
                  captureChatState()
                  goAutomations()
                }}
              >
                {originRun !== null
                  ? t('automations.originChipLive', { n: originRun.runNumber })
                  : t('automations.originChip')}
              </button>
            )}
            {current?.project ? (
              <>
                <span className={css.project} data-topbar-project>
                  <FolderIcon size={12} />
                  <span className={css.projectName}>{current.project}</span>
                </span>
                <span className={css.sep} data-topbar-sep aria-hidden>
                  /
                </span>
              </>
            ) : null}
            {editing ? (
              <input
                ref={inputRef}
                className={css.titleInput}
                data-tauri-drag-region="false"
                aria-label={t('topbar.title')}
                defaultValue={title}
                spellCheck={false}
                autoFocus
                onBlur={() => finishEditing(false)}
                onKeyDown={onTitleKeyDown}
              />
            ) : (
              <h1 className={css.titleHeading}>
                <span className={css.titleHotzone} data-tauri-drag-region="false">
                  <button
                    type="button"
                    className={css.titleButton}
                    data-topbar-title
                    data-tauri-drag-region="false"
                    aria-label={t('topbar.rename')}
                    onClick={startEditing}
                    onDoubleClick={startEditing}
                    title={title}
                  >
                    {title}
                  </button>
                  <span className={css.titleHint} aria-hidden>
                    {t('topbar.dblclickRename')}
                  </span>
                </span>
              </h1>
            )}
          </>
        )}
      </div>

      <div className={css.right}>
        {TopbarRight !== undefined && <TopbarRight />}
        {!rightbarOpen && props.pageTitle === undefined && (
          <Tooltip
            label={overviewOpen ? t('panel.overview.hide') : t('panel.overview.show')}
            side="bottom"
            align="end"
          >
            <button
              type="button"
              className={css.button}
              aria-label={overviewOpen ? t('panel.overview.hide') : t('panel.overview.show')}
              aria-pressed={overviewOpen}
              data-active={overviewOpen || undefined}
              onClick={toggleOverview}
            >
              <ListIcon size={15} />
            </button>
          </Tooltip>
        )}
        <Tooltip
          label={rightbarOpen ? t('panel.close') : t('panel.overview.expand')}
          side="bottom"
          align="end"
        >
          <button
            type="button"
            className={css.button}
            aria-label={t('panel.open')}
            aria-expanded={rightbarOpen}
            data-active={rightbarOpen || undefined}
            onClick={() => {
              const panel = useWorkPanelStore.getState()
              if (panel.open) panel.closePanel()
              else panel.openHome()
            }}
          >
            <PanelRightIcon size={15} />
          </button>
        </Tooltip>
      </div>
    </div>
  )
}
