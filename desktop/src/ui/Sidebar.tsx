/** The sidebar shell: primary new-conversation action, quick nav rows
 * (Automations / Plugins), the conversation body, and the footer. Top window
 * controls live in the unified app banner above the three columns. */

import { useAppStore } from '../state/appStore'
import { useSettingsStore } from '../state/stores'
import { showConversation } from '../state/viewNav'
import { useT } from '../i18n/locale'
import { Tooltip } from './primitives'
import {
  ActivityIcon,
  BotIcon,
  MonitorIcon,
  MoonIcon,
  PlusIcon,
  SettingsIcon,
  SunIcon,
} from './icons'
import { Notifications } from './Notifications'
import { captureChatState } from './pages/navigation'
import { SidebarCoding } from './SidebarCoding'
import { useShellConfig } from '../shell/index.ts'
import css from './Sidebar.module.css'

export function Sidebar() {
  const config = useShellConfig()
  const SidebarBody = config.slots?.sidebarBody
  const SidebarFooter = config.slots?.sidebarFooter

  return (
    <div className={css.root} data-shell-sidebar>
      <TopNav />

      {SidebarBody !== undefined ? (
        <SidebarBody defaultBody={<SidebarCoding />} />
      ) : (
        <SidebarCoding />
      )}

      {SidebarFooter !== undefined && <SidebarFooter />}

      <Footer />
    </div>
  )
}

function TopNav() {
  const t = useT()
  const features = useShellConfig().features
  const showNewChat = features?.newChatButton !== false
  const showAutomations = features?.automationsNav !== false
  const showPlugins = features?.pluginsNav !== false
  const view = useSettingsStore((state) => state.view)
  const setView = useSettingsStore((state) => state.setView)
  const openSettings = useSettingsStore((state) => state.openSettings)
  const newSession = useAppStore((state) => state.newSession)
  const automationsActive = view === 'automations'
  const botActive = view === 'bot'

  if (!showNewChat && !showAutomations && !showPlugins) {
    return null
  }

  return (
    <div className={css.navWrap}>
      {showNewChat && (
        <button
          type="button"
          className={css.newChatButton}
          data-sidebar-new
          onClick={() => {
            showConversation()
            void newSession()
          }}
        >
          <PlusIcon size={14} />
          <span>{t('sidebar.new')}</span>
        </button>
      )}

      {(showAutomations || showPlugins) && (
        <div className={css.navList}>
          {showAutomations && (
            <button
              type="button"
              className={automationsActive ? `${css.navRow} ${css.navRowActive}` : css.navRow}
              data-sidebar-nav="automations"
              aria-current={automationsActive ? 'page' : undefined}
              onClick={() => {
                captureChatState()
                setView('automations')
              }}
            >
              <ActivityIcon size={14} />
              <span>{t('panel.automations.title')}</span>
            </button>
          )}

          <button
            type="button"
            className={botActive ? `${css.navRow} ${css.navRowActive}` : css.navRow}
            data-sidebar-nav="bot"
            aria-current={botActive ? 'page' : undefined}
            onClick={() => {
              captureChatState()
              setView('bot')
            }}
          >
            <BotIcon size={14} />
            <span>{t('panel.bot.title')}</span>
          </button>

          {showPlugins && (
            <button
              type="button"
              className={css.navRow}
              data-sidebar-nav="plugins"
              onClick={() => {
                captureChatState()
                openSettings('plugins')
              }}
            >
              <BotIcon size={14} />
              <span>{t('panel.overview.plugins')}</span>
            </button>
          )}
        </div>
      )}
    </div>
  )
}

function Footer() {
  const t = useT()
  const openSettings = useSettingsStore((state) => state.openSettings)
  const theme = useSettingsStore((state) => state.theme)
  const setTheme = useSettingsStore((state) => state.setTheme)
  const onOpenSettings = () => {
    captureChatState()
    openSettings('appearance')
  }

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
      <button
        type="button"
        className={css.settingsButton}
        aria-label={t('settings.title')}
        onClick={onOpenSettings}
      >
        <SettingsIcon size={14} />
        <span>{t('settings.title')}</span>
      </button>
      <div className={css.footerActions}>
        <Tooltip label={`${t('menu.theme')}: ${themeLabel}`}>
          <button
            type="button"
            className={css.footerButton}
            aria-label={`${t('menu.theme')}: ${themeLabel}`}
            onClick={() => setTheme(nextTheme)}
          >
            {themeIcon}
          </button>
        </Tooltip>
        <Notifications />
      </div>
    </div>
  )
}