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
import css from './Sidebar.module.css'

export function Sidebar() {
  return (
    <div className={css.root} data-shell-sidebar>
      <TopNav />

      <SidebarCoding />

      <Footer />
    </div>
  )
}

function TopNav() {
  const t = useT()
  const view = useSettingsStore((state) => state.view)
  const setView = useSettingsStore((state) => state.setView)
  const openSettings = useSettingsStore((state) => state.openSettings)
  const newSession = useAppStore((state) => state.newSession)
  const automationsActive = view === 'automations'

  return (
    <div className={css.navWrap}>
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

      <div className={css.navList}>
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
      </div>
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