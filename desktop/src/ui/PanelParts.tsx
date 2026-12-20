/** The parts every destination's panel is built from: a head with the
 * destination's name and one action, and the filter that narrows its list in
 * place. They carry the panel's own look (Sidebar.module.css), so the three
 * lists read as one column that changes its contents — not three columns. */

import type { ReactNode } from 'react'
import { SearchIcon, XIcon } from './icons'
import css from './Sidebar.module.css'

export function PanelHead({ title, action }: { title: string; action?: ReactNode }) {
  return (
    <div className={css.head}>
      <h2 className={css.title}>{title}</h2>
      {action}
    </div>
  )
}

/** A quiet field: it narrows the list below it in place and offers nothing
 * else. The topbar's glass (⌘K) is the keyboard door to sessions and
 * commands; this one is for eyes that are already on the list. */
export function PanelFilter({
  value,
  onChange,
  label,
  clearLabel,
  inputData,
  clearData,
}: {
  value: string
  onChange(query: string): void
  label: string
  clearLabel: string
  /** Data attributes for the e2e selectors, on the field and on its clear key. */
  inputData?: Record<string, string>
  clearData?: Record<string, string>
}) {
  return (
    <div className={css.searchWrap}>
      <SearchIcon size={13} className={css.searchIcon} />
      <input
        className={css.search}
        type="text"
        inputMode="search"
        aria-label={label}
        placeholder={label}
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
        {...inputData}
      />
      {value !== '' && (
        <button
          type="button"
          className={css.searchClear}
          aria-label={clearLabel}
          onClick={() => onChange('')}
          {...clearData}
        >
          <XIcon size={12} />
        </button>
      )}
    </div>
  )
}
