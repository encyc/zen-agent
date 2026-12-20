/** The destination rail: the narrow column at the left edge of the window.
 * It names the places the shell has — sessions, Automations, Bot — and keeps
 * the two keys that are there in every view (notifications, settings) at its
 * foot. It stays put when the panel folds, so every destination is one click
 * away in any state; the panel beside it is whatever the open destination
 * has to show. */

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
  PluginIcon,
  SettingsIcon,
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
  const collapsed = useSettingsStore((state) => state.sidebarCollapsed)
  const setCollapsed = useSettingsStore((state) => state.setSidebarCollapsed)
  const items = railItems(features)

  const open = (item: RailItem) => {
    if (item.id === 'plugins') {
      captureChatState()
      openSettings('plugins')
      return
    }
    if (view === item.id) {
      // Already there. For sessions the list is the destination, so a folded
      // panel is the one thing left to open; the work surfaces keep the fold
      // until their own lists move in beside them.
      if (item.id === 'chat' && collapsed) setCollapsed(false)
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
