/* eslint-disable jsx-a11y/no-noninteractive-element-interactions, jsx-a11y/no-noninteractive-tabindex, jsx-a11y/no-static-element-interactions */
/*
 * The rules above fire on this component's ARIA widget pattern, not on a
 * missing role:
 *   - jsx-a11y/no-noninteractive-element-interactions: the element carries an ARIA widget role (separator / dialog / menu); these handlers are that widget's
 *   - jsx-a11y/no-noninteractive-tabindex: a scroll region or split handle is focusable on purpose: tabIndex is how a keyboard user reaches it
 *   - jsx-a11y/no-static-element-interactions: the event is delegated here; the interactive targets inside own their roles
 */
/** Work panel — pi's docked right rail: a 46px tab strip with review, files,
 * and per-subagent tabs, a terminal tab whose shell outlives tab
 * switches, a launcher for the tool tabs, a close control, a fullscreen
 * toggle and a resizable left edge. */

import {
  Suspense,
  lazy,
  useEffect,
  useRef,
  useState,
  type ComponentType,
  type KeyboardEvent,
  type PointerEvent,
} from 'react'
import { useSessionStore, useStatusStore, useWorkPanelStore } from '../../state/stores'
import { useBrowserStore } from '../../state/browserStore'
import { useSwarmStore } from '../../state/swarmStore'
import { useT } from '../../i18n/locale'
import {
  RIGHTBAR_DEFAULT,
  RIGHTBAR_MAX_RATIO,
  RIGHTBAR_MIN,
  clampWidth,
} from '../columns'
import {
  BotIcon,
  BranchIcon,
  ExpandIcon,
  FolderIcon,
  ListIcon,
  PlusIcon,
  SparkIcon,
  TerminalIcon,
  XIcon,
} from '../icons'
import { OverviewSurface } from './OverviewSurface'
import {
  filterBuiltinIds,
  mergeExtensionItems,
  resolveText,
  useShellConfig,
} from '../../shell/index.ts'
import css from './RightPanel.module.css'

// Only the active tab's panel ships in the rail chunk; the other four load on
// first activation, each as its own chunk.
const FilesPanel = lazy(() =>
  import('./FilesPanel').then((module) => ({ default: module.FilesPanel })),
)
const MemoryPanel = lazy(() =>
  import('./MemoryPanel').then((module) => ({ default: module.MemoryPanel })),
)
const SubagentTranscript = lazy(() =>
  import('./SubagentTranscript').then((module) => ({ default: module.SubagentTranscript })),
)
const TerminalPanel = lazy(() =>
  import('./TerminalPanel').then((module) => ({ default: module.TerminalPanel })),
)
const GitPanel = lazy(() =>
  import('./GitPanel').then((module) => ({ default: module.GitPanel })),
)
const BrowserPanel = lazy(() =>
  import('./BrowserPanel').then((module) => ({ default: module.BrowserPanel })),
)
const SwarmPanel = lazy(() =>
  import('./SwarmPanel').then((module) => ({ default: module.SwarmPanel })),
)

export interface RightPanelProps {
  width: number
  onWidth(width: number): void
  onClose(): void
}

interface DragState {
  pointerId: number
  startX: number
  startWidth: number
  frame: number
}

function GlobeIcon({ size = 14 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
    >
      <circle cx="8" cy="8" r="6" />
      <path d="M2.2 8h11.6M8 2a9.5 9.5 0 0 1 0 12M8 2a9.5 9.5 0 0 0 0 12" />
    </svg>
  )
}

function SwarmIcon({ size = 14 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
    >
      <circle cx="8" cy="3.5" r="2" />
      <circle cx="3.5" cy="12" r="2" />
      <circle cx="12.5" cy="12" r="2" />
      <path d="M6.8 5.2 4.6 10.2M9.2 5.2l2.2 5M5.5 12h5" />
    </svg>
  )
}

const TOOL_TABS = [
  { kind: 'git', label: 'panel.git', Icon: BranchIcon },
  { kind: 'files', label: 'panel.files', Icon: FolderIcon },
  { kind: 'memory', label: 'panel.memory', Icon: SparkIcon },
  { kind: 'terminal', label: 'panel.terminal', Icon: TerminalIcon },
  { kind: 'browser', label: 'panel.browser', Icon: GlobeIcon },
] as const

function clampPanel(px: number): number {
  return clampWidth(px, RIGHTBAR_MIN, Math.max(RIGHTBAR_MIN, window.innerWidth * RIGHTBAR_MAX_RATIO))
}

export function RightPanel({ width, onWidth, onClose }: RightPanelProps) {
  const t = useT()
  const shellConfig = useShellConfig()
  const customTabs = shellConfig.slots?.rightbarTabs ?? []
  const allowedBuiltins = filterBuiltinIds(TOOL_TABS, shellConfig.features?.builtinRightbarTabs)
  const allowedBuiltinSet = new Set<string>(allowedBuiltins.map((entry) => entry.kind))
  const launcherItems = mergeExtensionItems<{
    id: string
    label: string
    Icon: ComponentType<{ size?: number }>
  }>(
    allowedBuiltins.map((entry) => ({
      id: entry.kind as string,
      label: t(entry.label),
      Icon: entry.Icon,
    })),
    customTabs.map((entry) => ({
      id: entry.id,
      label: resolveText(entry.label, entry.id),
      Icon: entry.icon,
    })),
  )
  const allowedTabIds = new Set<string>(launcherItems.map((entry) => entry.id))
  const status = useStatusStore((state) => state.status)
  const currentSession = useSessionStore((state) => state.currentPath)
  const hasSwarm = useSwarmStore((state) =>
    currentSession !== null && state.sessions[currentSession] !== undefined,
  )
  const tabs = useWorkPanelStore((state) => state.tabs)
  const activeId = useWorkPanelStore((state) => state.activeId)
  const homeOpen = useWorkPanelStore((state) => state.homeOpen)
  const fullscreen = useWorkPanelStore((state) => state.fullscreen)
  const toggleFullscreen = useWorkPanelStore((state) => state.toggleFullscreen)
  const openHome = useWorkPanelStore((state) => state.openHome)
  const showTab = useWorkPanelStore((state) => state.showTab)
  const activate = useWorkPanelStore((state) => state.activate)
  const closeTab = useWorkPanelStore((state) => state.closeTab)
  const [launcher, setLauncher] = useState(false)
  const launcherRef = useRef<HTMLDivElement | null>(null)
  const drag = useRef<DragState | null>(null)

  useEffect(() => {
    if (!launcher) return
    const close = (event: MouseEvent) => {
      if (!launcherRef.current?.contains(event.target as Node)) setLauncher(false)
    }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [launcher])

  const baseVisibleTabs = tabs.filter(
    (tab) =>
      tab.kind === 'subagent' ||
      (tab.kind === 'swarm' ? hasSwarm : allowedTabIds.has(tab.kind)),
  )
  const visibleTabs =
    hasSwarm && !baseVisibleTabs.some((tab) => tab.kind === 'swarm')
      ? [...baseVisibleTabs, { id: 'swarm', kind: 'swarm' as const }]
      : baseVisibleTabs
  const activeTab = visibleTabs.find((tab) => tab.id === activeId) ?? visibleTabs[0]
  const subagentName = (callId: string | undefined, fallback: string | undefined) =>
    status?.subagents?.find((entry) => entry.call_id === callId)?.name ||
    fallback ||
    t('panel.subagent')

  const labelFor = (tab: (typeof tabs)[number]): string => {
    if (tab.kind === 'subagent') return subagentName(tab.callId, tab.name)
    if (tab.kind === 'swarm') return t('panel.swarm')
    const custom = customTabs.find((entry) => entry.id === tab.kind)
    if (custom !== undefined) return resolveText(custom.label, custom.id)
    const tool = TOOL_TABS.find((entry) => entry.kind === tab.kind)
    return tool === undefined ? tab.kind : t(tool.label)
  }

  const iconFor = (kind: string) => {
    if (kind === 'swarm') return SwarmIcon
    const custom = customTabs.find((entry) => entry.id === kind)
    if (custom !== undefined) return custom.icon
    const tool = TOOL_TABS.find((entry) => entry.kind === kind)
    return tool?.Icon ?? BotIcon
  }

  const stopDrag = () => {
    const state = drag.current
    if (state === null) return
    if (state.frame !== 0) cancelAnimationFrame(state.frame)
    drag.current = null
    document.documentElement.removeAttribute('data-work-panel-resizing')
  }

  const start = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return
    event.preventDefault()
    event.currentTarget.focus({ preventScroll: true })
    drag.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startWidth: width,
      frame: 0,
    }
    document.documentElement.setAttribute('data-work-panel-resizing', 'true')
    event.currentTarget.setPointerCapture(event.pointerId)
  }

  const move = (event: PointerEvent<HTMLDivElement>) => {
    const state = drag.current
    if (state === null || state.pointerId !== event.pointerId) return
    const next = clampPanel(state.startWidth + (state.startX - event.clientX))
    if (state.frame !== 0) cancelAnimationFrame(state.frame)
    state.frame = requestAnimationFrame(() => {
      state.frame = 0
      if (drag.current === state) onWidth(next)
    })
  }

  const keyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const step = event.shiftKey ? 32 : 16
    let next: number | null = null
    if (event.key === 'ArrowLeft') next = width + step
    else if (event.key === 'ArrowRight') next = width - step
    else if (event.key === 'Home') next = RIGHTBAR_DEFAULT
    if (next === null) return
    event.preventDefault()
    onWidth(clampPanel(next))
  }

  // In fullscreen the rail spans the frame; panels deciding wide/narrow off
  // `width` should see the live span, not the last dragged dock width.
  const effectiveWidth = fullscreen ? window.innerWidth : width

  return (
    <div
      className={css.root}
      data-work-panel
      data-fullscreen={fullscreen || undefined}
      data-tab={activeTab?.kind ?? 'git'}>
      <div
        className={css.resize}
        role="separator"
        aria-orientation="vertical"
        aria-label={t('chat.resizeWidth')}
        aria-valuemin={RIGHTBAR_MIN}
        aria-valuenow={width}
        tabIndex={0}
        onPointerDown={start}
        onPointerMove={move}
        onPointerUp={(event) => {
          if (drag.current?.pointerId !== event.pointerId) return
          if (event.currentTarget.hasPointerCapture(event.pointerId)) {
            event.currentTarget.releasePointerCapture(event.pointerId)
          }
          stopDrag()
        }}
        onPointerCancel={(event) => {
          if (drag.current?.pointerId !== event.pointerId) return
          stopDrag()
        }}
        onDoubleClick={() => onWidth(RIGHTBAR_DEFAULT)}
        onKeyDown={keyDown}
      />
      <div className={css.header} data-work-panel-header>
        <div className={css.tabs} role="tablist">
          <div
            className={css.tabWrap}
            data-active={homeOpen || undefined}
            role="presentation"
          >
            <button
              type="button"
              role="tab"
              aria-selected={homeOpen}
              className={css.tab}
              title={t('panel.overview')}
              onClick={openHome}
            >
              <ListIcon size={13} />
              <span className={css.tabLabel}>{t('panel.overview')}</span>
            </button>
          </div>
          {visibleTabs.map((tab) => {
            const Icon = iconFor(tab.kind)
            const label = labelFor(tab)
            const selected = !homeOpen && tab.id === activeTab?.id
            return (
              <div
                key={tab.id}
                className={css.tabWrap}
                data-active={selected || undefined}
                role="presentation"
              >
                <button
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  className={css.tab}
                  title={label}
                  onClick={() => (tab.kind === 'swarm' ? showTab('swarm') : activate(tab.id))}
                >
                  <Icon size={13} />
                  <span className={css.tabLabel}>{label}</span>
                </button>
                {tab.kind !== 'swarm' && (
                  <button
                    type="button"
                    className={css.tabClose}
                    aria-label={t('panel.closeTab', { name: label })}
                    title={t('panel.closeTab', { name: label })}
                    onClick={() => {
                      if (tab.kind === 'browser') {
                        useBrowserStore.getState().markUserClosedTab()
                      }
                      closeTab(tab.id)
                    }}
                  >
                    <XIcon size={11} />
                  </button>
                )}
              </div>
            )
          })}
        </div>
        <div
          className={css.launcherWrap}
          ref={launcherRef}
          onKeyDown={(event) => {
            if (event.key === 'Escape') setLauncher(false)
          }}
        >
          <button
            type="button"
            className={css.iconButton}
            aria-label={fullscreen ? t('panel.fullscreenExit') : t('panel.fullscreen')}
            title={fullscreen ? t('panel.fullscreenExit') : t('panel.fullscreen')}
            aria-pressed={fullscreen || undefined}
            onClick={toggleFullscreen}
          >
            <ExpandIcon size={14} />
          </button>
          <button
            type="button"
            className={css.iconButton}
            aria-label={t('panel.launcher')}
            title={t('panel.launcher')}
            aria-expanded={launcher}
            onClick={() => setLauncher((value) => !value)}
          >
            <PlusIcon size={14} />
          </button>
          {launcher && (
            <div className={css.launcher} role="menu">
              {launcherItems.map(({ id, label, Icon }) => (
                <button
                  key={id}
                  type="button"
                  role="menuitem"
                  className={css.launcherRow}
                  data-launcher-item={id}
                  onClick={() => {
                    showTab(id)
                    setLauncher(false)
                  }}
                >
                  <Icon size={13} />
                  <span>{label}</span>
                  {tabs.some((entry) => entry.id === id) && (
                    <span className={css.launcherOpen} />
                  )}
                </button>
              ))}
            </div>
          )}
        </div>
        <button
          type="button"
          className={css.close}
          aria-label={t('panel.close')}
          onClick={onClose}
        >
          <XIcon size={13} />
        </button>
      </div>
      <div className={css.body} data-selectable data-embed="">
        <Suspense fallback={null}>
          {/* The shell survives tab switches: hiding the pane keeps xterm's
              buffer (and the PTY) alive while another tab is on screen. */}
          {allowedBuiltinSet.has('terminal') &&
            visibleTabs.some((tab) => tab.kind === 'terminal') && (
              <div className={css.terminalPane} hidden={homeOpen || activeTab?.kind !== 'terminal'}>
                <TerminalPanel active={!homeOpen && activeTab?.kind === 'terminal'} />
              </div>
            )}
          {homeOpen ? (
            <OverviewSurface mode="expanded" />
          ) : activeTab === undefined ? null : (() => {
            const CustomTab = customTabs.find((entry) => entry.id === activeTab.kind)
            if (CustomTab !== undefined) {
              return (
                <CustomTab.render
                  key={activeTab.id}
                  tabId={activeTab.id}
                  effectiveWidth={effectiveWidth}
                  fullscreen={fullscreen}
                />
              )
            }
            if (activeTab.kind === 'terminal') return null
            if (activeTab.kind === 'swarm' && hasSwarm) {
              return <SwarmPanel />
            }
            if (activeTab.kind === 'subagent') {
              return (
                <SubagentTranscript
                  target={{ callId: activeTab.callId ?? '', name: activeTab.name ?? '' }}
                />
              )
            }
            if (activeTab.kind === 'memory' && allowedBuiltinSet.has('memory')) {
              return <MemoryPanel />
            }
            if (activeTab.kind === 'files' && allowedBuiltinSet.has('files')) {
              return <FilesPanel />
            }
            if (activeTab.kind === 'browser' && allowedBuiltinSet.has('browser')) {
              return <BrowserPanel />
            }
            if (activeTab.kind === 'git' && allowedBuiltinSet.has('git')) {
              return <GitPanel width={effectiveWidth} />
            }
            return null
          })()}
        </Suspense>
      </div>
    </div>
  )
}
