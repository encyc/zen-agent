/** One kebab menu for the automations surface (list rows and the profile
 * header). Rendered through a portal so a menu near the bottom of the
 * scrolling page is not clipped, positioned against the trigger's rect, and
 * dismissed by the same gestures a native menu answers: outside click,
 * Escape, Tab, and an arrow-key loop over its items. */

import { useEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { MoreIcon } from '../icons'
import css from './ActionMenu.module.css'

export interface MenuItem {
  key: string
  label: string
  icon?: ReactNode
  disabled?: boolean
  /** Draws the item in the error colour (delete, stop). */
  danger?: boolean
  /** A hairline above this item, so destructive work reads apart. */
  separated?: boolean
  onSelect(): void
}

export function ActionMenu(props: {
  label: string
  items: MenuItem[]
  /** A data attribute on the trigger, for the e2e selectors. */
  triggerData?: Record<string, string>
  buttonClassName?: string
}) {
  const [open, setOpen] = useState(false)
  const [position, setPosition] = useState<{ top: number; right: number } | null>(null)
  const triggerRef = useRef<HTMLButtonElement | null>(null)
  const menuRef = useRef<HTMLDivElement | null>(null)

  const place = () => {
    const rect = triggerRef.current?.getBoundingClientRect()
    if (rect === undefined) return
    setPosition({
      top: rect.bottom + 4,
      // Right-aligned to the trigger, clamped so a narrow window keeps it on
      // screen; the menu is 176px wide (its own stylesheet).
      right: Math.max(8, window.innerWidth - rect.right),
    })
  }

  const close = (restoreFocus = false) => {
    setOpen(false)
    setPosition(null)
    if (restoreFocus) triggerRef.current?.focus()
  }

  useEffect(() => {
    if (!open) return
    menuRef.current?.querySelector<HTMLButtonElement>('[role="menuitem"]:not(:disabled)')?.focus()
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node
      if (menuRef.current?.contains(target)) return
      if (triggerRef.current?.contains(target)) return
      close()
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        event.stopImmediatePropagation()
        close(true)
        return
      }
      if (event.key === 'Tab') {
        close()
        return
      }
      if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
      event.preventDefault()
      const items = [
        ...(menuRef.current?.querySelectorAll<HTMLButtonElement>(
          '[role="menuitem"]:not(:disabled)',
        ) ?? []),
      ]
      if (items.length === 0) return
      const from = items.indexOf(document.activeElement as HTMLButtonElement)
      const next = (from + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length
      items[next]?.focus()
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKeyDown, true)
    const onResize = () => place()
    window.addEventListener('resize', onResize)
    window.addEventListener('scroll', onResize, true)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown, true)
      window.removeEventListener('resize', onResize)
      window.removeEventListener('scroll', onResize, true)
    }
  }, [open])

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={props.buttonClassName ?? css.trigger}
        aria-label={props.label}
        aria-haspopup="menu"
        aria-expanded={open}
        {...props.triggerData}
        onClick={() => {
          if (open) {
            close()
            return
          }
          place()
          setOpen(true)
        }}
      >
        <MoreIcon size={14} />
      </button>
      {open && position !== null &&
        createPortal(
          <div
            ref={menuRef}
            className={css.menu}
            role="menu"
            aria-label={props.label}
            style={{ top: position.top, right: position.right }}
          >
            {props.items.map((item) => (
              <div key={item.key}>
                {item.separated === true && <div className={css.separator} role="separator" />}
                <button
                  type="button"
                  role="menuitem"
                  className={item.danger === true ? css.itemDanger : css.item}
                  disabled={item.disabled === true}
                  data-menu-item={item.key}
                  onClick={() => {
                    close(true)
                    if (item.disabled !== true) item.onSelect()
                  }}
                >
                  {item.icon !== undefined && <span className={css.icon}>{item.icon}</span>}
                  <span>{item.label}</span>
                </button>
              </div>
            ))}
          </div>,
          document.body,
        )}
    </>
  )
}
