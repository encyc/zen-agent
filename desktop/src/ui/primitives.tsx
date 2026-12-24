/** Small shared primitives matching dsh's ui-primitives vocabulary. */

import type { ButtonHTMLAttributes, HTMLAttributes, ReactNode } from 'react'
import clsx from 'clsx'
import css from './primitives.module.css'

/** A status light: one source wherever it is on. `running` and `ongoing` are
 * the one state that moves, and it moves as a breath: opacity only. It never
 * turns — a mark that spins drags the eye across the row, and for some people
 * the stomach with it. `data-live` is set on a light that is on, for the
 * styles and the e2e assertions. A light beside text that already names it is
 * hidden from assistive technology; one that carries a label is announced. */
export function StateDot({
  state,
  size = 8,
  ...rest
}: {
  state: 'running' | 'ok' | 'error' | 'warning' | 'idle' | 'ongoing'
  size?: number
} & Omit<HTMLAttributes<HTMLSpanElement>, 'children'>) {
  const live = state === 'running' || state === 'ongoing'
  const labelled = rest['aria-label'] !== undefined
  return (
    <span
      {...rest}
      className={clsx(css.stateDot, rest.className)}
      data-state={state}
      data-live={live || undefined}
      style={{ width: size, height: size, ...rest.style }}
      aria-hidden={rest['aria-hidden'] ?? (labelled ? undefined : true)}
    />
  )
}

export function TextShimmer({
  children,
  className,
}: {
  children: ReactNode
  className?: string
}) {
  return <span className={clsx(css.shimmer, className)}>{children}</span>
}

export function Button({
  variant = 'outline',
  className,
  children,
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: 'primary' | 'outline' | 'ghost' | 'danger' }) {
  return (
    <button
      type="button"
      className={clsx(css.button, css[variant], className)}
      {...rest}
    >
      {children}
    </button>
  )
}

/** dsh-style tooltip: a delayed native-title fallback is not acceptable for
 * the composer, so this renders a real CSS tooltip on hover, or on a focus
 * the keyboard placed — not on the focus a click leaves behind. */
export function Tooltip({
  label,
  children,
  side = 'top',
  align = 'center',
  hidden = false,
}: {
  label: string
  children: ReactNode
  side?: 'top' | 'bottom' | 'right'
  align?: 'center' | 'end'
  /** The host stays, the tip leaves: for a key whose menu is open, when a
   * second label under the pointer would only repeat the first row. */
  hidden?: boolean
}) {
  return (
    <span className={css.tooltipHost} data-side={side} data-align={align}>
      {children}
      <span className={css.tooltip} role="tooltip" hidden={hidden || undefined}>
        {label}
      </span>
    </span>
  )
}

export function KeyHint({ keys }: { keys: string }) {
  return <span className={css.keyHint}>{keys}</span>
}
