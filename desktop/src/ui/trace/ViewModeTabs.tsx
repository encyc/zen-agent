/** The conversation's two views: the chat transcript and its trace.
 *
 * Shared by both layouts (single conversation and the multi-session pane
 * strip), because a feature that exists in one and not the other reads as a
 * bug. In a narrow pane the labels drop and only the icons remain. */

import { useT } from '../../i18n/locale'
import type { ViewMode } from '../../state/viewMode'
import { ChatIcon, TraceIcon } from '../icons'
import css from './ViewModeTabs.module.css'

export interface ViewModeTabsProps {
  mode: ViewMode
  onChange(mode: ViewMode): void
}

const TABS: { mode: ViewMode; label: 'view.tab.chat' | 'view.tab.trace'; Icon: typeof ChatIcon }[] = [
  { mode: 'chat', label: 'view.tab.chat', Icon: ChatIcon },
  { mode: 'trace', label: 'view.tab.trace', Icon: TraceIcon },
]

export function ViewModeTabs({ mode, onChange }: ViewModeTabsProps) {
  const t = useT()
  return (
    <div className={css.root} role="tablist" aria-label={t('view.tab.aria')}>
      {TABS.map(({ mode: value, label, Icon }) => {
        const selected = value === mode
        return (
          <button
            key={value}
            type="button"
            role="tab"
            className={css.tab}
            data-active={selected || undefined}
            aria-selected={selected}
            title={t(label)}
            onClick={() => {
              if (!selected) onChange(value)
            }}
          >
            <Icon size={13} />
            <span className={css.label}>{t(label)}</span>
          </button>
        )
      })}
    </div>
  )
}
