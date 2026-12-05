/** The sidebar shell: a brand header, the conversation body, and the footer. */

import { useSettingsStore } from '../state/stores'
import { useT } from '../i18n/locale'
import { Tooltip } from './primitives'
import { ActivityIcon, PanelLeftIcon, SettingsIcon } from './icons'
import { Notifications } from './Notifications'
import { captureChatState } from './pages/navigation'
import { PixelDial } from './PixelDial'
import { ThemeSwitch } from './ThemeSwitch'
import { ZenWordmark } from './ZenWordmark'
import { SidebarCoding } from './SidebarCoding'
import css from './Sidebar.module.css'

export function Sidebar(props: { onCollapse(): void }) {
  return (
    <div className={css.root} data-shell-sidebar>
      <div className={css.header} data-tauri-drag-region>
        <div className={css.brand} data-tauri-drag-region>
          <div className={css.brandMark} aria-hidden>
            <PixelDial size={18} />
          </div>
          <ZenWordmark height={13} />
        </div>
        <Tooltip label="⌘B">
          <button
            type="button"
            className={css.iconButton}
            aria-label="toggle sidebar"
            onClick={props.onCollapse}
          >
            <PanelLeftIcon size={15} />
          </button>
        </Tooltip>
      </div>

      <AutomationsNav />

      <SidebarCoding />

      <Footer />
    </div>
  )
}

function AutomationsNav() {
  const t = useT()
  const view = useSettingsStore((state) => state.view)
  const setView = useSettingsStore((state) => state.setView)
  const active = view === 'automations'
  return (
    <div className={css.navWrap}>
      <button
        type="button"
        className={active ? `${css.navRow} ${css.navRowActive}` : css.navRow}
        data-sidebar-nav="automations"
        aria-current={active ? 'page' : undefined}
        onClick={() => {
          captureChatState()
          setView('automations')
        }}
      >
        <ActivityIcon size={14} />
        <span>{t('panel.automations.title')}</span>
      </button>
    </div>
  )
}

function Footer() {
  const t = useT()
  const setView = useSettingsStore((state) => state.setView)
  const theme = useSettingsStore((state) => state.theme)
  const setTheme = useSettingsStore((state) => state.setTheme)
  const openSettings = () => {
    captureChatState()
    setView('settings')
  }

  return (
    <div className={css.footer} data-sidebar-footer>
      <div className={css.footerActions}>
        <Tooltip label={t('settings.title')}>
          <button
            type="button"
            className={css.footerButton}
            aria-label={t('settings.title')}
            onClick={openSettings}
          >
            <SettingsIcon size={14} />
          </button>
        </Tooltip>
        {/* Three stops, one knob, a spring between them — the control the whole
            palette was drawn after, between the two buttons it has always sat
            between. */}
        <ThemeSwitch theme={theme} onChange={setTheme} fluid />
        <Notifications />
      </div>
      <span className={css.version}>v{__APP_VERSION__}</span>
    </div>
  )
}