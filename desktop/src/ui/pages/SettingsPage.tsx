/** Full-window settings page with pi's two-pane anatomy: a searchable
 * destination rail pinned to the left edge, and a scrolling content column
 * whose rows are single-decision tiles. Every destination is backed by the
 * persisted settings store; there are no placeholder sections. */

import {
  Suspense,
  lazy,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from 'react'
import { createPortal } from 'react-dom'
import clsx from 'clsx'
import {
  FONT_SCALE_MAX,
  FONT_SCALE_MIN,
  clampFontScale,
  useApprovalStore,
  useNoticeStore,
  useSettingsStore,
  type Locale,
  type ThemeId,
  type ThemeMode,
} from '../../state/stores'
import { useAppStore } from '../../state/appStore'
import {
  loadDesktopChartsPref,
  setDesktopChartsPref,
  useDesktopChartsStore,
} from '../../state/desktopChartsStore'
import { useT } from '../../i18n/locale'
import { compareVersions } from '../../state/update'
import { ensureRunNotificationPermission } from '../../state/runNotifier'
import { useUpdateStore } from '../../state/updateStore'
import {
  CHAT_WIDTH_DEFAULT,
  CHAT_WIDTH_MAX,
  CHAT_WIDTH_MIN,
  clampChatWidth,
} from '../columns'
import { ArrowLeftIcon, CheckIcon, ChevronDownIcon, SearchIcon } from '../icons'
import { NAV_GROUPS, NAV_ITEMS } from './settingsNav'
import type { MessageKey } from '../../i18n/messages'
import {
  filterBuiltinIds,
  mergeExtensionItems,
  resolveText,
  useShellConfig,
  type SettingsSectionSpec,
} from '../../shell/index.ts'
import { useDismiss } from '../useDismiss'
import { ZenWordmark } from '../ZenWordmark'
import css from './SettingsPage.module.css'

// Each destination is its own chunk: opening Settings must not fetch every
// provider, skill and project panel at once.
const ModelSettings = lazy(() =>
  import('./ModelSettings').then((module) => ({ default: module.ModelSettings })),
)
const UsageSettings = lazy(() =>
  import('./UsageSettings').then((module) => ({ default: module.UsageSettings })),
)
const SkillSettings = lazy(() =>
  import('./SkillSettings').then((module) => ({ default: module.SkillSettings })),
)
const LimitSettings = lazy(() =>
  import('./LimitSettings').then((module) => ({ default: module.LimitSettings })),
)
const McpSettings = lazy(() =>
  import('./McpSettings').then((module) => ({ default: module.McpSettings })),
)
const SshSettings = lazy(() =>
  import('./SshSettings').then((module) => ({ default: module.SshSettings })),
)
const PluginSettings = lazy(() =>
  import('./PluginSettings').then((module) => ({ default: module.PluginSettings })),
)
const ProjectSettings = lazy(() =>
  import('./ProjectSettings').then((module) => ({ default: module.ProjectSettings })),
)

const THEMES: { value: ThemeMode; labelKey: MessageKey }[] = [
  { value: 'auto', labelKey: 'theme.auto' },
  { value: 'light', labelKey: 'theme.light' },
  { value: 'dark', labelKey: 'theme.dark' },
]

/** One preview triple per palette side; the picker shows the side that the
 * current mode setting resolves to, so cards read as they would render. */
interface PalettePreview {
  bg: string
  line: string
  lineSoft: string
  accent: string
  edge: string
}

const PALETTES: {
  value: ThemeId
  labelKey: MessageKey
  light: PalettePreview
  dark: PalettePreview
}[] = [  {
    value: 'zen',
    labelKey: 'theme.zen',
    light: { bg: '#ffffff', line: '#0f1115', lineSoft: '#adb2b8', accent: '#0f1115', edge: 'rgba(0,0,0,0.1)' },
    dark: { bg: '#151517', line: '#f9fafb', lineSoft: '#61656b', accent: '#f9fafb', edge: 'rgba(255,255,255,0.12)' },
  },
  {
    value: 'vscode',
    labelKey: 'theme.vscode',
    light: { bg: '#ffffff', line: '#3b3b3b', lineSoft: '#9d9d9d', accent: '#005fb8', edge: 'rgba(0,0,0,0.1)' },
    dark: { bg: '#1f1f1f', line: '#cccccc', lineSoft: '#6f6f6f', accent: '#0078d4', edge: 'rgba(255,255,255,0.12)' },
  },
  {
    value: 'github',
    labelKey: 'theme.github',
    light: { bg: '#ffffff', line: '#1f2328', lineSoft: '#818b98', accent: '#0969da', edge: 'rgba(0,0,0,0.1)' },
    dark: { bg: '#0d1117', line: '#e6edf3', lineSoft: '#6e7681', accent: '#1f6feb', edge: 'rgba(255,255,255,0.12)' },
  },
  {
    value: 'tokyonight',
    labelKey: 'theme.tokyonight',
    light: { bg: '#e1e2e7', line: '#3760bf', lineSoft: '#9aa2c6', accent: '#2e7de9', edge: 'rgba(54,89,169,0.24)' },
    dark: { bg: '#1a1b26', line: '#c0caf5', lineSoft: '#6b74a3', accent: '#7aa2f7', edge: 'rgba(169,177,214,0.2)' },
  },
  {
    value: 'linear',
    labelKey: 'theme.linear',
    light: { bg: '#ffffff', line: '#282a30', lineSoft: '#6d7178', accent: '#5e6ad2', edge: 'rgba(40,42,48,0.18)' },
    dark: { bg: '#0f1011', line: '#f7f8f8', lineSoft: '#80848c', accent: '#6e79d6', edge: 'rgba(255,255,255,0.15)' },
  },
]

function resolvesToDark(mode: ThemeMode, systemDark: boolean): boolean {
  return mode === 'dark' || (mode === 'auto' && systemDark)
}

const LOCALES: { value: Locale; labelKey: MessageKey }[] = [
  { value: 'zh', labelKey: 'language.zh' },
  { value: 'en', labelKey: 'language.en' },
]

const FONT_PRESETS: { scale: number; labelKey: MessageKey }[] = [
  { scale: FONT_SCALE_MIN, labelKey: 'settings.fontSizeSmall' },
  { scale: 1, labelKey: 'settings.fontSizeDefault' },
  { scale: 1.1, labelKey: 'settings.fontSizeLarge' },
  { scale: FONT_SCALE_MAX, labelKey: 'settings.fontSizeXl' },
]

function Row(props: {
  title: string
  detail?: string
  nested?: boolean
  /** Stacks the control under the copy so a wide control gets the full row. */
  wide?: boolean
  children: ReactNode
}) {
  return (
    <div className={clsx(css.row, props.nested && css.rowNested, props.wide && css.rowWide)}>
      <div className={css.rowCopy}>
        <div className={css.rowTitle}>{props.title}</div>
        {props.detail ? <div className={css.rowDetail}>{props.detail}</div> : null}
      </div>
      <div className={css.rowControl}>{props.children}</div>
    </div>
  )
}

function Card(props: { title: string; caption?: string; children: ReactNode }) {
  return (
    <section className={css.cardBlock}>
      <div className={css.cardHeadline}>
        <h2 className={css.cardHeading}>{props.title}</h2>
        {props.caption ? <p className={css.cardCaption}>{props.caption}</p> : null}
      </div>
      <div className={css.panel}>{props.children}</div>
    </section>
  )
}

function Picker<T extends string>(props: {
  value: T
  label: string
  options: { value: T; label: string }[]
  onChange(value: T): void
}) {
  const [open, setOpen] = useState(false)
  const [menuPos, setMenuPos] = useState<{
    style: CSSProperties
    placement: 'top' | 'bottom'
  } | null>(null)
  const root = useRef<HTMLDivElement | null>(null)
  const menu = useRef<HTMLDivElement | null>(null)
  const selected = props.options.find((option) => option.value === props.value) ?? props.options[0]

  const positionMenu = useCallback(() => {
    const el = root.current
    if (el === null) return
    const rect = el.getBoundingClientRect()
    const gap = 8
    const estimated = Math.min(420, props.options.length * 36 + 24)
    const spaceBelow = window.innerHeight - rect.bottom
    const openUp = spaceBelow < estimated && rect.top > spaceBelow
    const right = Math.max(12, window.innerWidth - rect.right)
    setMenuPos(
      openUp
        ? {
            placement: 'top',
            style: { bottom: `${Math.round(window.innerHeight - rect.top + gap)}px`, right: `${Math.round(right)}px` },
          }
        : {
            placement: 'bottom',
            style: { top: `${Math.round(rect.bottom + gap)}px`, right: `${Math.round(right)}px` },
          },
    )
  }, [props.options.length])

  useDismiss({ inside: [root, menu], active: open, onDismiss: () => setOpen(false), captureEscape: true })

  useLayoutEffect(() => {
    if (!open) return
    positionMenu()
  }, [open, positionMenu])

  useEffect(() => {
    if (!open) return
    const onScroll = (event: Event) => {
      if (menu.current !== null && event.target instanceof Node && menu.current.contains(event.target)) {
        return
      }
      positionMenu()
    }
    window.addEventListener('resize', positionMenu)
    document.addEventListener('scroll', onScroll, true)
    return () => {
      window.removeEventListener('resize', positionMenu)
      document.removeEventListener('scroll', onScroll, true)
    }
  }, [open, positionMenu])

  return (
    <div className={css.picker} ref={root}>
      <button
        type="button"
        className={css.pickerTrigger}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={props.label}
        onClick={() => setOpen((value) => !value)}
      >
        <span className={css.pickerLabel}>{selected?.label}</span>
        <ChevronDownIcon size={14} />
      </button>
      {open &&
        menuPos !== null &&
        createPortal(
          <div
            ref={menu}
            className={css.pickerMenu}
            data-placement={menuPos.placement}
            style={menuPos.style}
            role="listbox"
            aria-label={props.label}
          >
            {props.options.map((option) => (
              <button
                key={option.value}
                type="button"
                role="option"
                aria-selected={option.value === props.value}
                className={css.pickerOption}
                onClick={() => {
                  setOpen(false)
                  props.onChange(option.value)
                }}
              >
                <span>{option.label}</span>
                {option.value === props.value && <CheckIcon size={14} />}
              </button>
            ))}
          </div>,
          document.body,
        )}
    </div>
  )
}

function Segmented<T extends string>(props: {
  value: T
  label: string
  options: { value: T; label: string }[]
  onChange(value: T): void
}) {
  return (
    <div className={css.segment} role="group" aria-label={props.label}>
      {props.options.map((option) => (
        <button
          key={option.value}
          type="button"
          className={css.segmentItem}
          aria-pressed={option.value === props.value}
          onClick={() => props.onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </div>
  )
}

/** The palette chooser: four miniature canvases, each a two-line document and
 * an accent chip drawn in that palette's own colors. */
function PalettePicker(props: {
  value: ThemeId
  dark: boolean
  label: string
  onChange(value: ThemeId): void
}) {
  const t = useT()
  return (
    <div className={css.paletteGrid} role="group" aria-label={props.label}>
      {PALETTES.map((palette) => {
        const preview = props.dark ? palette.dark : palette.light
        return (
          <button
            key={palette.value}
            type="button"
            className={css.paletteItem}
            aria-pressed={palette.value === props.value}
            onClick={() => props.onChange(palette.value)}
          >
            <span
              className={css.palettePreview}
              style={{ background: preview.bg, boxShadow: `inset 0 0 0 1px ${preview.edge}` }}
            >
              <span className={css.paletteLines}>
                <span
                  className={css.paletteLine}
                  style={{ width: '62%', background: preview.line }}
                />
                <span
                  className={css.paletteLine}
                  style={{ width: '40%', background: preview.lineSoft }}
                />
              </span>
              <span className={css.paletteChip} style={{ background: preview.accent }} />
            </span>
            <span className={css.paletteName}>{t(palette.labelKey)}</span>
          </button>
        )
      })}
    </div>
  )
}

/** Manual check: ignores the cache and says what happened, unlike the silent
 * boot check. The adjacent button installs a found release in place, with the
 * same mid-run guard as the sidebar notification. */
function UpdateCheckButton() {
  const t = useT()
  const [result, setResult] = useState<'latest' | 'available' | 'failed' | null>(null)
  const [running, setRunning] = useState(false)
  const phase = useUpdateStore((state) => state.phase)
  const cache = useUpdateStore((state) => state.cache)
  const selfUpdatable = useUpdateStore((state) => state.selfUpdatable)
  const busy = useAppStore((state) => state.busy)
  const pendingApprovals = useApprovalStore((state) => state.queue.length)
  // The cache, not the phase: a dismissed notification must not hide the
  // update from someone who came to Settings to install it deliberately.
  const available = cache !== null && compareVersions(cache.latest, __APP_VERSION__) > 0
  const installing = phase === 'installing'
  const canInstall =
    available &&
    !installing &&
    !running &&
    phase !== 'checking' &&
    !busy &&
    pendingApprovals === 0
  return (
    <div className={css.aboutCheck}>
      <button
        type="button"
        className={css.reset}
        disabled={running}
        onClick={() => {
          setRunning(true)
          setResult(null)
          void useUpdateStore
            .getState()
            .checkNow()
            .then((outcome) => setResult(outcome))
            .finally(() => setRunning(false))
        }}
      >
        {running ? t('update.checking') : t('update.check')}
      </button>
      {selfUpdatable && (
        <button
          type="button"
          className={css.reset}
          disabled={!canInstall}
          onClick={() => void useUpdateStore.getState().install({ busy, pendingApprovals })}
        >
          {installing
            ? t('update.installing', { version: cache?.latest ?? '' })
            : t('update.apply')}
        </button>
      )}
      {result !== null && (
        <span className={css.value}>
          {result === 'latest'
            ? t('update.latest')
            : result === 'available'
              ? t('update.available', { version: useUpdateStore.getState().cache?.latest ?? '' })
              : t('update.checkFailed')}
        </span>
      )}
    </div>
  )
}

function Switch(props: { checked: boolean; label: string; onChange(checked: boolean): void }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={props.checked}
      aria-label={props.label}
      className={css.switch}
      onClick={() => props.onChange(!props.checked)}
    >
      <span className={css.switchThumb} />
    </button>
  )
}

export function SettingsPage() {
  const t = useT()
  const theme = useSettingsStore((state) => state.theme)
  const themeId = useSettingsStore((state) => state.themeId)
  const locale = useSettingsStore((state) => state.locale)
  const fontScale = useSettingsStore((state) => state.fontScale)
  const chatWidth = useSettingsStore((state) => state.chatWidth)
  const sessionTime = useSettingsStore((state) => state.sessionTime)
  const runNotifications = useSettingsStore((state) => state.runNotifications)
  const updateChecks = useSettingsStore((state) => state.updateChecks)
  const showThinking = useSettingsStore((state) => state.showThinking)
  const autoCollapseThinking = useSettingsStore((state) => state.autoCollapseThinking)
  const contextUsageDisplay = useSettingsStore((state) => state.contextUsageDisplay)
  const enterToSend = useSettingsStore((state) => state.enterToSend)
  const setTheme = useSettingsStore((state) => state.setTheme)
  const setThemeId = useSettingsStore((state) => state.setThemeId)
  const setLocale = useSettingsStore((state) => state.setLocale)
  const setFontScale = useSettingsStore((state) => state.setFontScale)
  const setChatWidth = useSettingsStore((state) => state.setChatWidth)
  const setSessionTime = useSettingsStore((state) => state.setSessionTime)
  const setRunNotifications = useSettingsStore((state) => state.setRunNotifications)
  const setUpdateChecks = useSettingsStore((state) => state.setUpdateChecks)
  const setShowThinking = useSettingsStore((state) => state.setShowThinking)
  const setAutoCollapseThinking = useSettingsStore((state) => state.setAutoCollapseThinking)
  const setContextUsageDisplay = useSettingsStore((state) => state.setContextUsageDisplay)
  const setEnterToSend = useSettingsStore((state) => state.setEnterToSend)
  const setView = useSettingsStore((state) => state.setView)
  const settingsTab = useSettingsStore((state) => state.settingsTab)
  const desktopCharts = useDesktopChartsStore((state) => state.enabled)
  const desktopChartsPending = useDesktopChartsStore((state) => state.applyPending)

  const [tab, setTab] = useState<string>(settingsTab || 'appearance')
  useEffect(() => {
    if (settingsTab !== '') {
      setTab(settingsTab)
    }
  }, [settingsTab])
  const [query, setQuery] = useState('')
  const [goalPauseOnLeave, setGoalPauseOnLeave] = useState(false)
  const [sandboxMode, setSandboxMode] = useState<'auto' | 'workspace-write' | 'read-only' | 'off'>(
    'auto',
  )
  const [sandboxEffective, setSandboxEffective] = useState<'off' | 'workspace-write' | 'read-only'>(
    'off',
  )
  const [sandboxBackend, setSandboxBackend] = useState('')
  const [sandboxEnvOverride, setSandboxEnvOverride] = useState<string | null>(null)
  const sandboxSeq = useRef(0)

  function applyPrefsFrame(frame: unknown) {
    const data = frame as {
      prefs?: Record<string, unknown>
      sandbox_mode?: 'auto' | 'workspace-write' | 'read-only' | 'off'
      sandbox_effective?: 'off' | 'workspace-write' | 'read-only'
      sandbox_backend?: string
      sandbox_env_override?: string | null
    }
    if (data.prefs !== undefined) {
      setGoalPauseOnLeave(Boolean(data.prefs.goal_pause_on_session_switch))
    }
    if (data.sandbox_mode !== undefined) setSandboxMode(data.sandbox_mode)
    if (data.sandbox_effective !== undefined) setSandboxEffective(data.sandbox_effective)
    if (data.sandbox_backend !== undefined) setSandboxBackend(data.sandbox_backend)
    if (data.sandbox_env_override !== undefined) setSandboxEnvOverride(data.sandbox_env_override)
  }

  useEffect(() => {
    // The persisted desktop_charts pref lives in the child's settings store;
    // every page open re-syncs it so a hand-edited settings.json shows up.
    void loadDesktopChartsPref(useAppStore.getState().client()).catch(() => {})
  }, [])

  function changeDesktopCharts(next: boolean) {
    void setDesktopChartsPref(useAppStore.getState().client(), next)
      .then((result) => {
        if (result.applyPending) {
          useNoticeStore.getState().show({
            kind: 'info',
            text: t('settings.desktopChartsPending'),
          })
        }
      })
      .catch(() => {
        // The store kept the previous value, so the switch has already
        // snapped back; the notice explains why nothing changed.
        useNoticeStore.getState().show({
          kind: 'error',
          text: t('settings.desktopChartsFailed'),
        })
      })
  }

  useEffect(() => {
    let cancelled = false
    const seq = sandboxSeq.current
    void useAppStore
      .getState()
      .client()
      .send({ type: 'prefs' })
      .then((frame) => {
        if (cancelled || seq !== sandboxSeq.current) return
        applyPrefsFrame(frame)
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [])

  /** Enabling notifications is the person's moment to grant the OS permission;
   * a notice fired from the background never raises a prompt itself. */
  function changeRunNotifications(enabled: boolean) {
    setRunNotifications(enabled)
    if (enabled) void ensureRunNotificationPermission()
  }

  function changeGoalPause(value: boolean) {
    setGoalPauseOnLeave(value)
    void useAppStore
      .getState()
      .client()
      .send({
        type: 'set_pref',
        name: 'goal_pause_on_session_switch',
        value,
      })
  }

  function changeSandboxMode(value: 'auto' | 'workspace-write' | 'read-only' | 'off') {
    const previous = sandboxMode
    const seq = ++sandboxSeq.current
    setSandboxMode(value)
    void useAppStore
      .getState()
      .client()
      .send({
        type: 'set_pref',
        name: 'sandbox_mode',
        value,
      })
      .then((frame) => {
        if (seq !== sandboxSeq.current) return
        applyPrefsFrame(frame)
      })
      .catch(() => {
        if (seq !== sandboxSeq.current) return
        setSandboxMode(previous)
        useNoticeStore.getState().show({ kind: 'error', text: t('settings.sandboxSaveFailed') })
      })
  }

  const sandboxEffectiveLabel =
    sandboxEffective === 'workspace-write'
      ? t('settings.sandboxWorkspaceWrite')
      : sandboxEffective === 'read-only'
        ? t('settings.sandboxReadOnly')
        : t('settings.sandboxOff')
  const sandboxBackendLabel =
    sandboxBackend === 'seatbelt'
      ? 'macOS Seatbelt'
      : sandboxBackend === 'bwrap' || sandboxBackend === 'bubblewrap'
        ? 'Linux Bubblewrap'
        : sandboxBackend
  const sandboxDetail =
    sandboxEnvOverride !== null && sandboxEnvOverride !== ''
      ? t('settings.sandboxEnvOverride', {
          value: sandboxEnvOverride,
          mode: sandboxEffectiveLabel,
        })
      : sandboxBackendLabel !== ''
        ? t('settings.sandboxActive', {
            mode: sandboxEffectiveLabel,
            backend: sandboxBackendLabel,
          })
        : sandboxMode === 'workspace-write' || sandboxMode === 'read-only'
          ? t('settings.sandboxFailClosed')
          : t('settings.sandboxUnavailable')
  // The palette previews follow the resolved side, so track the system half
  // of 'auto' here too.
  const [systemDark, setSystemDark] = useState(
    () => window.matchMedia('(prefers-color-scheme: dark)').matches,
  )
  useEffect(() => {
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    const onChange = () => setSystemDark(media.matches)
    media.addEventListener('change', onChange)
    return () => media.removeEventListener('change', onChange)
  }, [])
  const shellConfig = useShellConfig()
  const customSections = shellConfig.slots?.settingsSections
  const resolvedItems = useMemo(() => {
    const builtins = filterBuiltinIds(NAV_ITEMS, shellConfig.features?.builtinSettingsTabs).map(
      (item) => ({
        id: item.id as string,
        label: t(item.labelKey),
        hint: t(item.hintKey),
        icon: item.icon,
        group: item.group as string,
        keywords: item.keywords.map((key) => t(key)),
        custom: undefined as SettingsSectionSpec | undefined,
      }),
    )
    const extensions = (customSections ?? []).map((sec) => ({
      id: sec.id,
      label: resolveText(sec.label, sec.id),
      hint: resolveText(sec.hint, ''),
      icon: sec.icon,
      group: sec.group,
      keywords: [...(sec.keywords ?? [])],
      custom: sec,
    }))
    return mergeExtensionItems(builtins, extensions)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [shellConfig.features?.builtinSettingsTabs, customSections, locale])

  const contentRef = useRef<HTMLElement | null>(null)
  const searchRef = useRef<HTMLInputElement | null>(null)
  const active = resolvedItems.find((item) => item.id === tab) ?? resolvedItems[0]
  const effectiveTab = active?.custom === undefined ? active?.id : ''

  // pi focuses the rail search without letting it scroll the content column,
  // and resets that column before paint whenever the destination changes.
  useLayoutEffect(() => {
    searchRef.current?.focus({ preventScroll: true })
  }, [])
  useLayoutEffect(() => {
    if (contentRef.current) contentRef.current.scrollTop = 0
  }, [tab])

  const needle = query.trim().toLowerCase()
  const groups = useMemo(() => {
    const groupOrder: { id: string; label: string }[] = NAV_GROUPS.map((group) => ({
      id: group.id,
      label: t(group.labelKey),
    }))
    for (const item of resolvedItems) {
      if (!groupOrder.some((g) => g.id === item.group)) {
        groupOrder.push({
          id: item.group,
          label: resolveText(item.custom?.groupLabel, item.group),
        })
      }
    }
    return groupOrder
      .map((group) => ({
        ...group,
        items: resolvedItems.filter(
          (item) =>
            item.group === group.id &&
            (needle === '' ||
              [item.label, ...item.keywords].some((text) => text.toLowerCase().includes(needle))),
        ),
      }))
      .filter((group) => group.items.length > 0)
    // t is recreated per render; the query and locale drive the result.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [needle, locale, resolvedItems])

  return (
    <div className={css.shell} data-page="settings">
      <div className={css.titlebar} aria-hidden data-tauri-drag-region />

      <aside className={css.nav} aria-label={t('settings.title')}>
        <div className={css.navTop} data-tauri-drag-region="deep">
          <div className={css.searchWrap}>
            <SearchIcon size={14} />
            <input
              ref={searchRef}
              className={css.search}
              type="text"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder={t('settings.searchPlaceholder')}
              aria-label={t('settings.search')}
              spellCheck={false}
              autoCorrect="off"
              autoCapitalize="off"
            />
          </div>
        </div>

        <nav className={css.navScroll}>
          {groups.length === 0 ? (
            <div className={css.navEmpty}>{t('settings.noResults')}</div>
          ) : (
            groups.map((group) => (
              <div key={group.id} className={css.navGroup}>
                <div className={css.navGroupLabel}>{group.label}</div>
                {group.items.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className={css.navItem}
                    data-active={item.id === active?.id || undefined}
                    onClick={() => setTab(item.id)}
                  >
                    <span className={css.navIcon}>{item.icon}</span>
                    <span className={css.navLabel}>{item.label}</span>
                  </button>
                ))}
              </div>
            ))
          )}
        </nav>

        <div className={css.navFooter}>
          <button
            type="button"
            className={css.back}
            aria-label={t('common.back')}
            onClick={() => setView('chat')}
          >
            <ArrowLeftIcon size={15} />
            <span>{t('settings.backToApp')}</span>
          </button>
        </div>
      </aside>

      <main className={css.content} ref={contentRef}>
        <div className={`${css.contentInner} ${css.contentEnter}`}>
          {active !== undefined && (
            <header className={css.pageHeader}>
              <span className={css.pageIcon} aria-hidden>
                {active.icon}
              </span>
              <div className={css.pageHeading}>
                <h1 className={css.sectionTitle}>{active.label}</h1>
                {active.hint !== '' && <p className={css.pageSubtitle}>{active.hint}</p>}
              </div>
            </header>
          )}
          {active?.custom !== undefined && <active.custom.render key={active.id} />}

          {effectiveTab === 'appearance' && (
            <div className={css.stack}>
              <Card title={t('settings.interface')}>
                <Row wide title={t('settings.themePalette')} detail={t('settings.themePaletteHint')}>
                  <PalettePicker
                    value={themeId}
                    dark={resolvesToDark(theme, systemDark)}
                    label={t('settings.themePalette')}
                    onChange={setThemeId}
                  />
                </Row>
                <Row title={t('settings.theme')} detail={t('settings.themeHint')}>
                  <Picker
                    value={theme}
                    label={t('settings.theme')}
                    options={THEMES.map((option) => ({
                      value: option.value,
                      label: t(option.labelKey),
                    }))}
                    onChange={setTheme}
                  />
                </Row>
                <Row title={t('settings.language')} detail={t('settings.languageHint')}>
                  <Picker
                    value={locale}
                    label={t('settings.language')}
                    options={LOCALES.map((option) => ({
                      value: option.value,
                      label: t(option.labelKey),
                    }))}
                    onChange={setLocale}
                  />
                </Row>
                <Row title={t('settings.fontScale')} detail={t('settings.fontScaleHint')}>
                  <div className={css.fontSize}>
                    <Segmented
                      value={String(clampFontScale(fontScale))}
                      label={t('settings.fontScale')}
                      options={FONT_PRESETS.map((preset) => ({
                        value: String(preset.scale),
                        label: t(preset.labelKey),
                      }))}
                      onChange={(value) => setFontScale(Number(value))}
                    />
                    <div className={css.sliderRow}>
                      <input
                        type="range"
                        min={FONT_SCALE_MIN}
                        max={FONT_SCALE_MAX}
                        step={0.05}
                        value={clampFontScale(fontScale)}
                        aria-label={t('settings.fontSizeScale')}
                        onChange={(event) => setFontScale(Number(event.target.value))}
                      />
                      <span className={css.value}>{Math.round(fontScale * 100)}%</span>
                    </div>
                  </div>
                </Row>
              </Card>
            </div>
          )}

          {effectiveTab === 'models' && (
            <Suspense fallback={null}>
              <ModelSettings />
            </Suspense>
          )}

          {effectiveTab === 'usage' && (
            <Suspense fallback={null}>
              <UsageSettings />
            </Suspense>
          )}

          {effectiveTab === 'skills' && (
            <Suspense fallback={null}>
              <SkillSettings />
            </Suspense>
          )}

          {effectiveTab === 'limits' && (
            <Suspense fallback={null}>
              <LimitSettings />
            </Suspense>
          )}

          {effectiveTab === 'mcp' && (
            <Suspense fallback={null}>
              <McpSettings />
            </Suspense>
          )}

          {effectiveTab === 'ssh' && (
            <Suspense fallback={null}>
              <SshSettings />
            </Suspense>
          )}

          {effectiveTab === 'plugins' && (
            <Suspense fallback={null}>
              <PluginSettings />
            </Suspense>
          )}

          {effectiveTab === 'projects' && (
            <Suspense fallback={null}>
              <ProjectSettings />
            </Suspense>
          )}

          {effectiveTab === 'conversation' && (
            <div className={css.stack}>
              <Card
                title={t('settings.chatDisplay')}
                caption={t('settings.chatDisplayCaption')}
              >
                <Row title={t('settings.sessionTime')} detail={t('settings.sessionTimeHint')}>
                  <Switch
                    checked={sessionTime}
                    label={t('settings.sessionTime')}
                    onChange={setSessionTime}
                  />
                </Row>
                <Row
                  title={t('settings.runNotifications')}
                  detail={t('settings.runNotificationsHint')}
                >
                  <Switch
                    checked={runNotifications}
                    label={t('settings.runNotifications')}
                    onChange={changeRunNotifications}
                  />
                </Row>
                <Row title={t('settings.showThinking')} detail={t('settings.showThinkingHint')}>
                  <Switch
                    checked={showThinking}
                    label={t('settings.showThinking')}
                    onChange={setShowThinking}
                  />
                </Row>
                {showThinking && (
                  <Row
                    nested
                    title={t('settings.autoCollapseThinking')}
                    detail={t('settings.autoCollapseThinkingHint')}
                  >
                    <Switch
                      checked={autoCollapseThinking}
                      label={t('settings.autoCollapseThinking')}
                      onChange={setAutoCollapseThinking}
                    />
                  </Row>
                )}
                <Row
                  title={t('settings.desktopCharts')}
                  detail={t('settings.desktopChartsHint')}
                >
                  <Switch
                    checked={desktopCharts}
                    label={t('settings.desktopCharts')}
                    onChange={changeDesktopCharts}
                  />
                </Row>
                {desktopChartsPending && (
                  <p className={css.cardCaption}>{t('settings.desktopChartsPending')}</p>
                )}
                <Row
                  title={t('settings.contextUsageDisplay')}
                  detail={t('settings.contextUsageDisplayHint')}
                >
                  <Segmented
                    value={contextUsageDisplay}
                    label={t('settings.contextUsageDisplay')}
                    options={[
                      {
                        value: 'remaining',
                        label: t('settings.contextUsageDisplayRemaining'),
                      },
                      { value: 'used', label: t('settings.contextUsageDisplayUsed') },
                    ]}
                    onChange={setContextUsageDisplay}
                  />
                </Row>
                {__UPDATE_ENABLED__ && (
                  <Row title={t('update.toggle')} detail={t('update.toggleHint')}>
                    <Switch
                      checked={updateChecks}
                      label={t('update.toggle')}
                      onChange={setUpdateChecks}
                    />
                  </Row>
                )}
                <Row title={t('settings.chatWidth')} detail={t('settings.chatWidthHint')}>
                  <div className={css.widthControl}>
                    <div className={css.sliderRow}>
                      <input
                        type="range"
                        min={CHAT_WIDTH_MIN}
                        max={CHAT_WIDTH_MAX}
                        step={10}
                        value={clampChatWidth(chatWidth)}
                        aria-label={t('settings.chatWidth')}
                        onChange={(event) => setChatWidth(clampChatWidth(Number(event.target.value)))}
                      />
                      <span className={css.value}>{clampChatWidth(chatWidth)}px</span>
                    </div>
                    <button
                      type="button"
                      className={css.reset}
                      onClick={() => setChatWidth(CHAT_WIDTH_DEFAULT)}
                    >
                      {t('settings.reset')}
                    </button>
                  </div>
                </Row>
              </Card>
              <Card title={t('settings.chatInput')}>
                <Row title={t('settings.enterToSend')} detail={t('settings.enterToSendHint')}>
                  <Switch
                    checked={enterToSend}
                    label={t('settings.enterToSend')}
                    onChange={setEnterToSend}
                  />
                </Row>
                <Row
                  title={t('settings.goalPauseOnLeave')}
                  detail={t('settings.goalPauseOnLeaveHint')}
                >
                  <Switch
                    checked={goalPauseOnLeave}
                    label={t('settings.goalPauseOnLeave')}
                    onChange={changeGoalPause}
                  />
                </Row>
              </Card>
              <Card
                title={t('settings.security')}
                caption={t('settings.securityCaption')}
              >
                <Row title={t('settings.sandbox')} detail={sandboxDetail}>
                  <Picker
                    value={sandboxMode}
                    label={t('settings.sandbox')}
                    options={[
                      { value: 'auto', label: t('settings.sandboxAuto') },
                      { value: 'workspace-write', label: t('settings.sandboxWorkspaceWrite') },
                      { value: 'read-only', label: t('settings.sandboxReadOnly') },
                      { value: 'off', label: t('settings.sandboxOff') },
                    ]}
                    onChange={changeSandboxMode}
                  />
                </Row>
              </Card>
            </div>
          )}

          {effectiveTab === 'about' && (
            <div className={css.aboutHero}>
              {shellConfig.brand?.title !== undefined ? (
                <h2 className={css.sectionTitle}>{shellConfig.brand.title}</h2>
              ) : (
                <ZenWordmark height={28} />
              )}
              <div className={css.aboutVersion}>
                {t('settings.aboutVersion', { version: __APP_VERSION__ })}
              </div>
              {__UPDATE_ENABLED__ && <UpdateCheckButton />}
            </div>
          )}
        </div>
      </main>
    </div>
  )
}
