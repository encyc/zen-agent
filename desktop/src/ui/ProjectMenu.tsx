/** The project header's menu: start a conversation here, or delete the
 * project. Deleting takes two steps and says what moves to the trash; the host
 * refuses a project with a live run, and its notice says why. */

import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useT } from '../i18n/locale'
import { useDismiss } from './useDismiss'
import css from './Sidebar.module.css'

export interface ProjectMenuProps {
  path: string
  root: string
  left: number
  top: number
  onClose(): void
  onNewSession(): void
  onDelete(): void
}

export function ProjectMenu(props: ProjectMenuProps) {
  const t = useT()
  const [armed, setArmed] = useState(false)
  const ref = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    ref.current?.querySelector<HTMLButtonElement>('[role="menuitem"]')?.focus()
  }, [])

  useDismiss({
    inside: [ref],
    active: true,
    onDismiss: props.onClose,
    onEscape: props.onClose,
    // A second click on the project's trigger toggles the menu instead of
    // closing it and letting the trigger's own click reopen it.
    isInside: (target) =>
      target instanceof Element && target.closest('[data-project-menu]') !== null,
    // Capture phase: App's document listener would otherwise cancel the run
    // before this menu sees the Escape.
    captureEscape: true,
  })

  return createPortal(
    <div
      ref={ref}
      className={css.menu}
      role="menu"
      tabIndex={-1}
      style={{ left: props.left, top: props.top }}
      onKeyDown={(event) => {
        if (event.key !== 'Tab') return
        event.preventDefault()
        props.onClose()
      }}
    >
      <button
        type="button"
        role="menuitem"
        className={css.menuItem}
        onClick={() => {
          props.onClose()
          props.onNewSession()
        }}
      >
        {t('sidebar.new')}
      </button>
      {armed ? (
        <>
          <div className={css.menuHint}>{t('project.deleteHint')}</div>
          <button
            type="button"
            role="menuitem"
            className={css.menuItemDanger}
            data-project-delete-confirm
            onClick={() => {
              props.onClose()
              props.onDelete()
            }}
          >
            {t('project.deleteArmed')}
          </button>
        </>
      ) : (
        <button
          type="button"
          role="menuitem"
          className={css.menuItemDanger}
          data-project-delete
          onClick={() => setArmed(true)}
        >
          {t('project.delete')}
        </button>
      )}
    </div>,
    document.body,
  )
}
