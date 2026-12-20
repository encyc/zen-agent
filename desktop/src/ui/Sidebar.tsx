/** The panel beside the rail: its name and one action in the head, a filter
 * that narrows the list in place, the list itself, and a status line at the
 * foot. Top window controls live in the topbar above; destinations live on
 * the rail to the left — this column is only what the open destination has
 * to show, which for now is the session list in every view. */

import { useState } from 'react'
import { useAppStore } from '../state/appStore'
import { useSettingsStore } from '../state/stores'
import { showConversation } from '../state/viewNav'
import { useT } from '../i18n/locale'
import { StateDot, Tooltip } from './primitives'
import {
  MonitorIcon,
  MoonIcon,
  PlusIcon,
  SearchIcon,
  SunIcon,
  XIcon,
} from './icons'
import { SidebarCoding } from './SidebarCoding'
import { useShellConfig } from '../shell/index.ts'
import { useActivityStore } from '../state/sessionActivity.ts'
import css from './Sidebar.module.css'

export function Sidebar() {
  const config = useShellConfig()
  const showNewChat = config.features?.newChatButton !== false
  const SidebarBody = config.slots?.sidebarBody
  const SidebarFooter = config.slots?.sidebarFooter
  const [query, setQuery] = useState('')
  // The filter belongs to the default list. A shell that brings its own body
  // brings its own way into it.
  const ownBody = SidebarBody === undefined

  return (
    <div className={css.root} data-shell-sidebar>
      <Head showNewChat={showNewChat} />
      {ownBody && <Filter value={query} onChange={setQuery} />}
      {ownBody ? (
        <SidebarCoding query={query} />
      ) : (
        <SidebarBody defaultBody={<SidebarCoding query="" />} />
      )}
      {SidebarFooter !== undefined && <SidebarFooter />}
      <Footer />
    </div>
  )
}

function Head({ showNewChat }: { showNewChat: boolean }) {
  const t = useT()
  const newSession = useAppStore((state) => state.newSession)
  return (
    <div className={css.head}>
      <h2 className={css.title}>{t('sidebar.sessions')}</h2>
      {/* The tip opens below the key, like the topbar's own: above it is the
          topbar row, and the panel clips what tries to reach into it. */}
      {showNewChat && (
        <Tooltip label={`${t('sidebar.new')} ⌘N`} side="bottom" align="end">
          <button
            type="button"
            className={css.create}
            data-sidebar-new
            aria-label={t('sidebar.new')}
            onClick={() => {
              showConversation()
              void newSession()
            }}
          >
            <PlusIcon size={14} />
          </button>
        </Tooltip>
      )}
    </div>
  )
}

function Filter({
  value,
  onChange,
}: {
  value: string
  onChange(query: string): void
}) {
  const t = useT()
  return (
    <div className={css.searchWrap}>
      <SearchIcon size={13} className={css.searchIcon} />
      <input
        className={css.search}
        type="text"
        inputMode="search"
        aria-label={t('sidebar.search')}
        placeholder={t('sidebar.search')}
        value={value}
        spellCheck={false}
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={(event) => {
          if (event.key !== 'Escape') return
          // Escape clears the filter before it reaches App's listener, where
          // an idle Escape means "stop the run".
          event.stopPropagation()
          if (value === '') {
            event.currentTarget.blur()
            return
          }
          event.preventDefault()
          onChange('')
        }}
      />
      {value !== '' && (
        <button
          type="button"
          className={css.searchClear}
          aria-label={t('sidebar.clearSearch')}
          onClick={() => onChange('')}
        >
          <XIcon size={12} />
        </button>
      )}
    </div>
  )
}

function Footer() {
  const t = useT()
  const theme = useSettingsStore((state) => state.theme)
  const setTheme = useSettingsStore((state) => state.setTheme)
  const running = useActivityStore((state) => Object.keys(state.running).length)

  // One compact button that walks the three climates; the settings card owns
  // the full switch.
  const nextTheme = theme === 'light' ? 'dark' : theme === 'dark' ? 'auto' : 'light'
  const themeLabel =
    theme === 'light' ? t('theme.light') : theme === 'dark' ? t('theme.dark') : t('theme.auto')
  const themeIcon =
    theme === 'light' ? (
      <SunIcon size={14} />
    ) : theme === 'dark' ? (
      <MoonIcon size={14} />
    ) : (
      <MonitorIcon size={14} />
    )

  return (
    <div className={css.footer} data-sidebar-footer>
      {/* A count, not a dot per row: the rows say which; this says how many
          are still going when the list has scrolled past them. It carries no
          `data-session-running` — that marker is a row's, and a spec counts
          it. */}
      <span className={css.footerStatus} data-sidebar-running={running > 0 ? running : undefined}>
        {running > 0 && (
          <>
            <StateDot state="running" size={6} />
            {t('sidebar.runningCount', { count: running })}
          </>
        )}
      </span>
      <Tooltip label={`${t('menu.theme')}: ${themeLabel}`} align="end">
        <button
          type="button"
          className={css.footerButton}
          aria-label={`${t('menu.theme')}: ${themeLabel}`}
          onClick={() => setTheme(nextTheme)}
        >
          {themeIcon}
        </button>
      </Tooltip>
    </div>
  )
}
