/** The ZN mark as a running indicator: the cube spins while a turn is live.
 *
 * Drawn inline rather than from a copy of the app icon. The icon is ink on a
 * paper tile, and that tile is the only white the mark has — a live turn on the
 * dark canvas would show black on near-black. `currentColor` lets the glyph do
 * what every other icon in the chrome does and take the label's own colour. */

import css from './RunningMark.module.css'
import { ZEN_MARK } from './zenMark'

export function RunningMark({ size = 14 }: { size?: number }) {
  return (
    <svg
      className={css.mark}
      viewBox={`0 0 ${ZEN_MARK.width} ${ZEN_MARK.height}`}
      width={size}
      height={size}
      aria-hidden
      data-running-logo
    >
      {ZEN_MARK.faces.map((face) => (
        <path key={face} d={face} fill="currentColor" />
      ))}
    </svg>
  )
}
