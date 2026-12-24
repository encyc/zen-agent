/** The agent's vitals: a still lattice of dots with a light drifting through
 * it.
 *
 * This is the one mark in the shell that is alive while a run is on, and it
 * earns that by moving as little as possible. Nothing turns. The lattice
 * never moves; only the light inside it travels, from one corner toward the
 * other and back, on a slow pendulum — so a dot brightens as the light reaches
 * it and dims as it leaves. A shape that rotates drags the eye across the row
 * (and for some people the stomach with it); a light passing through a still
 * field is something the eye can rest on.
 *
 * The light is one element on the compositor: its layer is translated, never
 * repainted, and a dot-shaped mask is what lets it show only through the
 * lattice. With reduced motion the light sits at the centre: a steady lit
 * field. */

import type { CSSProperties, HTMLAttributes } from 'react'
import clsx from 'clsx'
import type { AgentPhase } from './agentPhase'
import css from './VitalsMark.module.css'

export function VitalsMark({
  size = 16,
  phase,
  className,
  ...rest
}: {
  /** The mark's side. The lattice is three dots across at any size. */
  size?: number
  /** The phase the run is in. It names the mark for the styles and the
   * tests; the lattice itself does not change with it. */
  phase?: AgentPhase
} & Omit<HTMLAttributes<HTMLSpanElement>, 'children' | 'style'>) {
  return (
    <span
      {...rest}
      className={clsx(css.mark, className)}
      data-vitals
      data-phase={phase}
      data-live=""
      style={{ '--pitch': `${size / 3}px` } as CSSProperties}
      aria-hidden
    />
  )
}
