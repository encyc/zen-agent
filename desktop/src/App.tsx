/** App shell: theme presenter, connection gate (welcome → boot → frame →
 * exit banner). Keyboard: Cmd/Ctrl+B folds the panel down to the rail, like
 * dsh's sidebar toggle; Cmd/Ctrl+N starts a session. */

import { Suspense, lazy, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { showShellWindow } from './state/windowShow.ts'
import { useAppStore } from './state/appStore'
import { defaultProjectCwd, lastProjectCwd } from './state/lastCwd'
import {
  clampFontScale,
  useApprovalStore,
  usePaletteStore,
  useSettingsStore,
  useSessionStore,
  useWorkPanelStore,
} from './state/stores'
import { useViewModeStore } from './state/viewMode'
import { useT } from './i18n/locale'
import type { T } from './i18n/messages.ts'
import { AppFrame } from './ui/AppFrame'
import { Rail } from './ui/Rail'
import { Sidebar } from './ui/Sidebar'
import { BrandMark } from './ui/BrandMark'
import { showConversation } from './state/viewNav'
import { SessionView } from './ui/trace/SessionView'
import { InputBar } from './ui/composer/InputBar'
import { restoreChatState } from './ui/pages/navigation'
import { isRuntimeMissing, type RuntimeProbe } from './state/startFailure.ts'
import { shouldShowWindow } from './state/shellWindow.ts'
import { runtimeProbe } from './rpc/client.ts'
import { ConversationTopbar } from './ui/ConversationTopbar'
import { NoticeBanner } from './ui/NoticeBanner'
import { useUpdateStore } from './state/updateStore'
import { usePanesStore } from './state/sessionPanes'
import { bootSessionWindow } from './state/sessionBoot'
import { listenSessionDetached } from './state/detachWindow'
import { parseBootOverride } from './state/bootMode'
import { SessionPanes } from './ui/panes/SessionPanes'
import { SIDEBAR_DEFAULT, RIGHTBAR_DEFAULT, clampChatWidth } from './ui/columns'
import { useShellConfig, useShellSlots } from './shell/index.ts'
import css from './App.module.css'

const SIDEBAR_KEY = 'zen.sidebar.width'
const RIGHTBAR_KEY = 'zen.rightbar.width'

// Secondary surfaces stay out of the boot chunk: settings, the work panel and
// the palette load on first use, behind a null fallback.
const SettingsPage = lazy(() =>
  import('./ui/pages/SettingsPage').then((module) => ({ default: module.SettingsPage })),
)
const AutomationsPage = lazy(() =>
  import('./ui/automations/AutomationsPage').then((module) => ({ default: module.AutomationsPage })),
)
const BotPage = lazy(() =>
  import('./ui/bot/BotPage').then((module) => ({ default: module.BotPage })),
)
const RightPanel = lazy(() =>
  import('./ui/rightbar/RightPanel').then((module) => ({ default: module.RightPanel })),
)
const OverviewSurface = lazy(() =>
  import('./ui/rightbar/OverviewSurface').then((module) => ({ default: module.OverviewSurface })),
)
const CommandPalette = lazy(() =>
  import('./ui/palette/CommandPalette').then((module) => ({ default: module.CommandPalette })),
)

function loadWidth(key: string, fallback: number): number {
  try {
    const raw = localStorage.getItem(key)
    const value = raw === null ? NaN : Number(raw)
    return Number.isFinite(value) && value > 0 ? value : fallback
  } catch {
    return fallback
  }
}

/** The last path segment of a project root, for the switching strip. */
function projectLabel(path: string): string {
  const parts = path.split('/').filter((part) => part !== '')
  return parts[parts.length - 1] ?? path
}

/** The strip's copy: a session bind names the session being prepared (its
 * sidebar title), a project switch names the project. */
function stripText(
  switching: { path: string; kind?: 'session' },
  sessions: { path: string; title?: string; name?: string }[],
  t: T,
): string {
  if (switching.kind !== 'session') {
    return t('connection.switching', { path: projectLabel(switching.path) })
  }
  const row = sessions.find((session) => session.path === switching.path)
  const label = row?.title || row?.name || projectLabel(switching.path)
  return t('connection.binding', { path: label })
}

export function App() {
  const t = useT()
  const slots = useShellSlots()
  // ⌘N is the panel head's "+" written as a key: a shell that hides the
  // action hides the binding with it.
  const newChatEnabled = useShellConfig().features?.newChatButton !== false
  const connection = useAppStore((state) => state.connection)
  const projectRoot = useAppStore((state) => state.project)
  const switching = useAppStore((state) => state.switching)
  const connect = useAppStore((state) => state.connect)
  const collapsed = useSettingsStore((state) => state.sidebarCollapsed)
  const setCollapsed = useSettingsStore((state) => state.setSidebarCollapsed)
  const theme = useSettingsStore((state) => state.theme)
  const themeId = useSettingsStore((state) => state.themeId)
  const chatWidth = useSettingsStore((state) => state.chatWidth)
  const fontScale = useSettingsStore((state) => state.fontScale)
  const view = useSettingsStore((state) => state.view)
  const openPanes = usePanesStore((state) => state.panes)
  const sessionPath = useSessionStore((state) => state.currentPath)
  const sessions = useSessionStore((state) => state.sessions)
  // The trace tab is read-only, so the floating composer is not mounted at
  // all there (unmounting also releases the dock height it publishes).
  const composable = useViewModeStore((state) => state.composable(sessionPath))
  const previousView = useRef(view)
  const updateChecked = useRef(false)
  // The shell opens straight into a chat: the last project, else the user's
  // home folder, else zen's own cwd. There is no idle welcome surface.
  const [lastCwd] = useState(lastProjectCwd)
  const autoConnected = useRef(false)
  const windowShown = useRef(false)
  // A detached session window (`session-*`) boots one pinned session off the
  // shared runtime instead of connecting a project slot.
  const bootOverride = useMemo(() => parseBootOverride(window.location.search), [])

  const [sidebarWidth, setSidebarWidth] = useState(() => loadWidth(SIDEBAR_KEY, SIDEBAR_DEFAULT))
  const rightbarOpen = useWorkPanelStore((state) => state.open)
  const overviewOpen = useWorkPanelStore((state) => state.overviewOpen)
  const rightbarFullscreen = useWorkPanelStore((state) => state.open && state.fullscreen)
  const [rightbarWidth, setRightbarWidth] = useState(() => loadWidth(RIGHTBAR_KEY, RIGHTBAR_DEFAULT))

  // Theme presenter: write the snapshot to the DOM, outside React (dsh pattern).
  // The palette rides a separate attribute so both sides of every palette
  // resolve against the same mode flip.
  useEffect(() => {
    const apply = () => {
      const dark =
        theme === 'dark' ||
        (theme === 'auto' && window.matchMedia('(prefers-color-scheme: dark)').matches)
      document.body.toggleAttribute('data-ds-dark-theme', dark)
    }
    document.body.dataset.dsTheme = themeId
    apply()
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    media.addEventListener('change', apply)
    return () => media.removeEventListener('change', apply)
  }, [theme, themeId])

  // The band width is a shell-wide custom property: both the transcript and
  // the docked composer read it.
  useEffect(() => {
    document.documentElement.style.setProperty(
      '--ds-chat-content-width',
      `${clampChatWidth(chatWidth)}px`,
    )
  }, [chatWidth])

  useEffect(() => {
    document.documentElement.style.setProperty(
      '--ds-font-scale',
      String(clampFontScale(fontScale)),
    )
  }, [fontScale])

  // Returning from Settings/Tools re-applies the scroll offset and composer
  // focus captured when the page opened; the chat view itself remounts.
  useEffect(() => {
    if (previousView.current !== 'chat' && view === 'chat') restoreChatState()
    previousView.current = view
  }, [view])

  // Platform flag (dsh: html[data-platform]) drives macOS chrome adjustments.
  useEffect(() => {
    const platform = navigator.userAgent.includes('Mac') ? 'darwin' : navigator.userAgent.includes('Win') ? 'windows' : 'linux'
    document.documentElement.dataset.platform = platform
  }, [])

  useEffect(() => {
    if (connection !== 'idle' || autoConnected.current) return
    autoConnected.current = true
    if (bootOverride !== null) {
      void bootSessionWindow(bootOverride)
      return
    }
    void (async () => {
      const cwd = lastCwd !== '' ? lastCwd : await defaultProjectCwd()
      await connect(undefined, cwd)
    })()
  }, [connection, lastCwd, connect, bootOverride])

  // The main shell drops a pane when another window takes the session over;
  // detached windows hear it too and have no such pane (a no-op close).
  useEffect(() => {
    let disposed = false
    let unlisten: (() => void) | null = null
    void listenSessionDetached((session) => {
      if (!disposed) usePanesStore.getState().close(session)
    }).then((un) => {
      if (disposed) un()
      else unlisten = un
    })
    return () => {
      disposed = true
      unlisten?.()
    }
  }, [])

  // One update check per launch, five seconds after the shell is usable: the
  // cached answer shows immediately, the network answer arrives later.
  useEffect(() => {
    if (connection !== 'ready' || updateChecked.current) return
    updateChecked.current = true
    void useUpdateStore.getState().start()
  }, [connection])

  // The shell window boots hidden (tauri.conf.json `visible: false`), so the
  // first thing the user sees is the ready tree — or the boot-failure screen —
  // not an empty webview. WebKit suspends requestAnimationFrame while the view
  // is hidden, which is exactly the state that must end, so the frame is only
  // a first-paint hint: a timer guarantees the reveal. A plain browser (dev,
  // e2e) has no window to show.
  //
  // `showShellWindow` owns "once": the boot fallback in main.tsx shares it, and
  // a rejected `show()` clears the owner so either caller can retry.
  useEffect(() => {
    if (!shouldShowWindow(connection) || windowShown.current) return
    windowShown.current = true
    const reveal = () => {
      void showShellWindow()
    }
    requestAnimationFrame(reveal)
    setTimeout(reveal, 500)
    // Intentionally not cancelled: a connection change right after ready (the
    // runtime dies while the reveal is pending) re-runs this effect, finds
    // `windowShown` set and returns; cancelling here would leave the window
    // hidden forever. `reveal` is idempotent and the effect never unmounts.
  }, [connection])

  const persistWidth = useCallback((key: string, value: number) => {
    try {
      localStorage.setItem(key, String(Math.round(value)))
    } catch {
      // ignore
    }
  }, [])

  // Global shortcuts (dsh fixed shortcuts, desktop flavor). Esc means
  // "interrupt the run" only when no approval owns it (the panel maps Esc to
  // reject, which must not also cancel the run).
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'b') {
        event.preventDefault()
        setCollapsed(!collapsed)
      }
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        usePaletteStore.getState().openPalette()
      }
      // Not on the settings page, which is a page rather than the frame, and
      // not in a detached session window, whose one session is the point.
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'n') {
        event.preventDefault()
        if (!newChatEnabled || bootOverride !== null) return
        if (useSettingsStore.getState().view === 'settings') return
        showConversation()
        void useAppStore.getState().newSession()
      }
      // While the palette is open it owns Enter and Escape.
      if (usePaletteStore.getState().open) return
      if (event.key === 'Escape' && useAppStore.getState().busy) {
        if (useApprovalStore.getState().queue.length > 0) return
        void useAppStore.getState().cancel()
        return
      }
      // Idle Escape leaves the work panel's fullscreen; a run keeps its
      // cancel binding above — fullscreen never steals it.
      if (event.key === 'Escape' && useWorkPanelStore.getState().fullscreen) {
        useWorkPanelStore.getState().toggleFullscreen()
      }
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [collapsed, setCollapsed, newChatEnabled, bootOverride])

  if (connection === 'idle') {
    return <BootScreen />
  }

  if (connection === 'starting') {
    return <BootScreen />
  }

  if (connection === 'exited') {
    return (
      <ExitScreen
        onRestart={() =>
          void (async () => {
            const cwd = lastCwd !== '' ? lastCwd : await defaultProjectCwd()
            await useAppStore.getState().connect(undefined, cwd)
          })()
        }
      />
    )
  }

  const readyContent =
    view === 'automations' || view === 'bot' ? (
      <AppFrame
        sidebarOpen={bootOverride !== null ? false : !collapsed}
        sidebarWidth={sidebarWidth}
        onSidebarWidth={(width) => {
          setSidebarWidth(width)
          persistWidth(SIDEBAR_KEY, width)
        }}
        onSidebarToggle={() => setCollapsed(!collapsed)}
        rightbarOpen={rightbarOpen}
        rightbarWidth={rightbarWidth}
        fullscreen={rightbarFullscreen}
        topbar={
          <ConversationTopbar
            collapsed={collapsed}
            detached={bootOverride !== null}
            pageTitle={t(view === 'bot' ? 'panel.bot.title' : 'panel.automations.title')}
            onToggleSidebar={() => setCollapsed(!collapsed)}
          />
        }
        rail={bootOverride === null ? <Rail /> : undefined}
        sidebar={bootOverride === null ? <Sidebar /> : null}
        rightbar={
          <Suspense fallback={null}>
            <RightPanel
              width={rightbarWidth}
              onWidth={(width) => {
                setRightbarWidth(width)
                persistWidth(RIGHTBAR_KEY, width)
              }}
              onClose={() => useWorkPanelStore.getState().closePanel()}
            />
          </Suspense>
        }
      >
        <Suspense fallback={null}>
          {view === 'bot' ? <BotPage /> : <AutomationsPage />}
        </Suspense>
      </AppFrame>
    ) : view === 'settings' ? (
      <Suspense fallback={null}>
        <SettingsPage />
      </Suspense>
    ) : (
      <>
        <AppFrame
          sidebarOpen={bootOverride !== null ? false : !collapsed}
          sidebarWidth={sidebarWidth}
          onSidebarWidth={(width) => {
            setSidebarWidth(width)
            persistWidth(SIDEBAR_KEY, width)
          }}
          onSidebarToggle={() => setCollapsed(!collapsed)}
          rightbarOpen={rightbarOpen}
          rightbarWidth={rightbarWidth}
          fullscreen={rightbarFullscreen}
          topbar={
            <ConversationTopbar
              collapsed={collapsed}
              detached={bootOverride !== null}
              onToggleSidebar={() => setCollapsed(!collapsed)}
            />
          }
          rail={bootOverride === null ? <Rail /> : undefined}
          sidebar={bootOverride === null ? <Sidebar /> : null}
          rightbar={
            <Suspense fallback={null}>
              <RightPanel
                width={rightbarWidth}
                onWidth={(width) => {
                  setRightbarWidth(width)
                  persistWidth(RIGHTBAR_KEY, width)
                }}
                onClose={() => useWorkPanelStore.getState().closePanel()}
              />
            </Suspense>
          }
        >
          <>
            {openPanes.length >= 2 ? (
              <SessionPanes />
            ) : (
              <>
                <SessionView key={sessionPath ?? 'none'} sessionPath={sessionPath} />
                {!rightbarOpen && overviewOpen && (
                  <Suspense fallback={null}>
                    <OverviewSurface mode="compact" />
                  </Suspense>
                )}
                {composable && <ComposerDock />}
              </>
            )}
          </>
          {switching !== null && (
            <div
              className={css.switchingBar}
              data-switching={switching.path}
              role="status"
              aria-live="polite"
              title={stripText(switching, sessions, t)}
            >
              {/* A project switch replaces the runtime without unmounting the shell:
                  the old conversation keeps painting until the new snapshot lands
                  and this strip is the only chrome that says "working". A session
                  bind (first write on an unheld view) says "preparing" instead. */}
              <span className={css.switchingLabel}>{stripText(switching, sessions, t)}</span>
            </div>
          )}
        </AppFrame>
        <Suspense fallback={null}>
          <CommandPalette />
        </Suspense>
      </>
    )

  const StartupGate = slots.startupGate
  if (StartupGate !== undefined) {
    return (
      <StartupGate connection={connection} projectRoot={projectRoot}>
        {readyContent}
      </StartupGate>
    )
  }
  return readyContent
}

/** The composer floats over the center column; the pane carries the dock's
 * real height so the transcript reserves exactly that much and fades out
 * behind it. The measurement belongs to this node's own lifecycle: a mode
 * switch remounts it, and a dock that is being torn down reports a zero box —
 * publishing either strands the transcript's bottom padding behind the
 * composer. */
function ComposerDock() {
  const ref = useRef<HTMLDivElement | null>(null)
  useLayoutEffect(() => {
    const dock = ref.current
    const pane = dock?.closest<HTMLElement>('[data-shell-center]')
    if (dock === null || pane === null || pane === undefined) return
    const publish = () => {
      const height = Math.round(dock.getBoundingClientRect().height)
      // Zero means "not laid out yet" (the window boots hidden), never a real
      // dock; the observer repaints once the box lands.
      if (height > 0) {
        pane.style.setProperty('--composer-dock-height', `${height}px`)
      }
    }
    publish()
    const observer = new ResizeObserver(publish)
    observer.observe(dock)
    return () => observer.disconnect()
  }, [])
  return (
    <div ref={ref} className={css.composerDock} data-shell-composer>
      {/* The banner rides above the plate inside the measured dock, so the
          notice never hides under the floating input and its height lands in
          `--composer-dock-height` for the transcript's padding and fade. */}
      <NoticeBanner />
      <InputBar />
    </div>
  )
}

function BootScreen() {
  const t = useT()
  return (
    <div className={css.bootScreen}>
      {/* The one moment the shell is allowed to perform: the dial assembles
          while the runtime comes up, then the conversation takes the stage. */}
      <div className={css.bootMark} aria-hidden>
        <span className={css.bootBloom} />
        <BrandMark size={64} />
      </div>
      <span>{t('connection.starting')}</span>
    </div>
  )
}

function ExitScreen({ onRestart }: { onRestart(): void }) {
  const t = useT()
  const exitCode = useAppStore((state) => state.exitCode)
  const stderrTail = useAppStore((state) => state.stderrTail)
  const startFailure = useAppStore((state) => state.startFailure)
  const tail = stderrTail.slice(-6).join('\n')
  if (isRuntimeMissing(startFailure) && startFailure !== null) {
    return <RuntimeScreen failure={startFailure} onRestart={onRestart} />
  }
  return (
    <div className={css.bootScreen}>
      <div className={css.exitCard}>
        <div className={css.exitTitle}>{t('connection.exited')}{exitCode !== null ? ` (${exitCode})` : ''}</div>
        {tail !== '' && <pre className={css.exitTail}>{tail}</pre>}
        <button type="button" className={css.exitButton} onClick={onRestart}>
          {t('connection.restart')}
        </button>
      </div>
    </div>
  )
}

/** The bundled runtime is gone (or not executable): say which binary, where it
 * was looked for, and offer the diagnostics instead of a raw spawn error. */
function RuntimeScreen({ failure, onRestart }: { failure: { bin: string; osError: string }; onRestart(): void }) {
  const t = useT()
  const [probe, setProbe] = useState<RuntimeProbe | null>(null)
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    let live = true
    void runtimeProbe()
      .then((result) => {
        if (live) setProbe(result)
      })
      // `runtime_probe` is a `Result`: a rejection is the shell's error string,
      // and the diagnostics card already renders "unknown" for a missing probe.
      .catch(() => {})
    return () => {
      live = false
    }
  }, [])

  const diagnostics = [
    `bin: ${failure.bin}`,
    `os: ${failure.osError}`,
    probe?.resolved != null ? `resolved: ${probe.resolved}` : 'resolved: (unknown)',
    probe !== null ? `exists: ${probe.exists}` : 'exists: (unknown)',
    probe?.version != null ? `version: ${probe.version}` : 'version: (unknown)',
  ].join('\n')

  const copy = () => {
    void navigator.clipboard
      .writeText(diagnostics)
      .then(() => setCopied(true))
      .catch(() => setCopied(false))
  }

  return (
    <div className={css.bootScreen}>
      <div className={css.exitCard}>
        <div className={css.exitTitle}>{t('connection.runtimeMissing')}</div>
        <pre className={css.exitTail}>{diagnostics}</pre>
        <div className={css.exitActions}>
          <button type="button" className={css.exitButton} onClick={copy}>
            {copied ? t('connection.copied') : t('connection.copyDiagnostics')}
          </button>
          <button type="button" className={css.exitButton} onClick={onRestart}>
            {t('connection.restart')}
          </button>
        </div>
      </div>
    </div>
  )
}
