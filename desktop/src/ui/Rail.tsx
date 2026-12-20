/** The destination rail: the narrow column at the left edge of the window.
 * It names the places the shell has — sessions, Automations, Bot — and keeps
 * the keys that are there in every view (notifications, the theme cycle,
 * settings) at its foot. It stays put when the panel folds, so every
 * destination is one click away in any state; the panel beside it is whatever
 * the open destination has to show. */

import type { ComponentType } from 'react'
import { useSettingsStore } from '../state/stores'
import { showConversation } from '../state/viewNav'
import { useT } from '../i18n/locale'
import { useShellConfig } from '../shell/index.ts'
import { captureChatState } from './pages/navigation'
import { BrandMark } from './BrandMark'
import { railItems, type RailDestination, type RailItem } from './railItems'
import { Tooltip } from './primitives'
import { Notifications } from './Notifications'
import {
  ActivityIcon,
  BotIcon,
  ChatIcon,
  MonitorIcon,
  MoonIcon,
  PluginIcon,
  SettingsIcon,
  SunIcon,
} from './icons'
import css from './Rail.module.css'

const ICONS: Record<RailDestination, ComponentType<{ size?: number }>> = {
  chat: ChatIcon,
  automations: ActivityIcon,
  bot: BotIcon,
  plugins: PluginIcon,
}

export function Rail() {
  const t = useT()
  const features = useShellConfig().features
  const view = useSettingsStore((state) => state.view)
  const setView = useSettingsStore((state) => state.setView)
  const openSettings = useSettingsStore((state) => state.openSettings)
  const theme = useSettingsStore((state) => state.theme)
  const setTheme = useSettingsStore((state) => state.setTheme)
  const collapsed = useSettingsStore((state) => state.sidebarCollapsed)
  const setCollapsed = useSettingsStore((state) => state.setSidebarCollapsed)
  const items = railItems(features)

  // One compact key that walks the three climates; the settings card owns the
  // full switch. It sits on the rail, above the cog, because it is true in
  // every destination — not one panel's to carry.
  const nextTheme = theme === 'light' ? 'dark' : theme === 'dark' ? 'auto' : 'light'
  const themeLabel =
    theme === 'light' ? t('theme.light') : theme === 'dark' ? t('theme.dark') : t('theme.auto')
  const themeIcon =
    theme === 'light' ? (
      <SunIcon size={16} />
    ) : theme === 'dark' ? (
      <MoonIcon size={16} />
    ) : (
      <MonitorIcon size={16} />
    )

  const open = (item: RailItem) => {
    if (item.id === 'plugins') {
      captureChatState()
      openSettings('plugins')
      return
    }
    if (view === item.id) {
      // Already there. A destination's list is what the panel shows, so a
      // folded panel is the one thing left to open.
      if (collapsed) setCollapsed(false)
      return
    }
    captureChatState()
    if (item.id === 'chat') showConversation()
    else setView(item.id)
  }

  return (
    <nav className={css.rail} data-rail-nav aria-label={t('rail.title')}>
      {/* The mark sits here only where the topbar gives its corner to the
          traffic lights; elsewhere the topbar already carries it. */}
      <span className={css.brand} aria-hidden>
        <BrandMark size={22} />
      </span>
      <div className={css.destinations}>
        {items.map((item) => {
          const Icon = ICONS[item.id]
          return (
            <Tooltip key={item.id} label={t(item.label)} side="right">
              <button
                type="button"
                className={css.item}
                data-rail-item={item.id}
                aria-label={t(item.label)}
                // Plugins opens a settings section rather than a view, so it
                // is never "where you are": no view carries its name.
                aria-current={view === item.id ? 'page' : undefined}
                onClick={() => open(item)}
              >
                <Icon size={16} />
              </button>
            </Tooltip>
          )
        })}
      </div>
      <div className={css.foot}>
        <Notifications />
        <Tooltip label={`${t('menu.theme')}: ${themeLabel}`} side="right">
          <button
            type="button"
            className={css.item}
            data-rail-item="theme"
            aria-label={`${t('menu.theme')}: ${themeLabel}`}
            onClick={() => setTheme(nextTheme)}
          >
            {themeIcon}
          </button>
        </Tooltip>
        <Tooltip label={t('settings.title')} side="right">
          <button
            type="button"
            className={css.item}
            data-rail-item="settings"
            aria-label={t('settings.title')}
            onClick={() => {
              captureChatState()
              openSettings('appearance')
            }}
          >
            <SettingsIcon size={16} />
          </button>
        </Tooltip>
      </div>
    </nav>
  )
}
