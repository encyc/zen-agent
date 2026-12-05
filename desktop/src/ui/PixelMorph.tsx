/** The glyph that rides the appearance switch's knob.
 *
 * One field holds the cells of all three shapes. A cell belonging only to the
 * shape being left flies out along its own bearing and fades; a cell belonging
 * to the shape being entered arrives from that bearing; a cell both shapes share
 * stays put and only changes tone. Each cell's delay is a fraction of the morph
 * window, so the scatter reads as one gesture with the slide. */

import { useMemo, type CSSProperties } from 'react'
import { CELL, GRID, PITCH, SHAPES, VIEWBOX, type GlyphShape } from './PixelGlyph'
import css from './PixelMorph.module.css'

const MID = (GRID - 1) / 2
const SHAPE_ORDER: GlyphShape[] = ['display', 'moon', 'sun']

type MorphCell = {
  key: string
  r: number
  c: number
  members: Record<GlyphShape, 'lit' | 'shade' | undefined>
  /** Flight vector in user units; absent cells sit at its far end. */
  dx: number
  dy: number
  /** 0..1 position in the stagger. */
  i: number
}

function buildCells(): MorphCell[] {
  // A fixed seed: a cell flies the same way on every switch.
  let seed = 20261204
  const random = () => {
    seed = (seed * 1103515245 + 12345) & 0x7fffffff
    return seed / 0x7fffffff
  }
  const cells = new Map<string, MorphCell>()
  for (const shape of SHAPE_ORDER) {
    for (const { r, c, shade } of SHAPES[shape]) {
      const key = `${r}-${c}`
      let cell = cells.get(key)
      if (cell === undefined) {
        const bearing = Math.atan2(r - MID, c - MID) + (random() - 0.5) * 0.6
        const reach = 16 + random() * 18
        cell = {
          key,
          r,
          c,
          members: { display: undefined, moon: undefined, sun: undefined },
          dx: Math.cos(bearing) * reach,
          dy: Math.sin(bearing) * reach,
          i: random(),
        }
        cells.set(key, cell)
      }
      cell.members[shape] = shade === true ? 'shade' : 'lit'
    }
  }
  return [...cells.values()]
}

export function PixelMorph({ shape, size = 22 }: { shape: GlyphShape; size?: number }) {
  const cells = useMemo(buildCells, [])
  return (
    <svg
      className={css.morph}
      viewBox={`0 0 ${VIEWBOX} ${VIEWBOX}`}
      width={size}
      height={size}
      data-shape={shape}
      aria-hidden
      focusable="false"
    >
      {cells.map((cell) => {
        const classes = [css.cell]
        if (cell.members.display !== undefined) classes.push(css.inDisplay)
        if (cell.members.moon !== undefined) classes.push(css.inMoon)
        if (cell.members.sun !== undefined) classes.push(css.inSun)
        if (cell.members.moon === 'shade') classes.push(css.shade)
        return (
          <rect
            key={cell.key}
            className={classes.join(' ')}
            x={cell.c * PITCH}
            y={cell.r * PITCH}
            width={CELL}
            height={CELL}
            rx={1.1}
            style={
              {
                '--dx': `${cell.dx.toFixed(1)}px`,
                '--dy': `${cell.dy.toFixed(1)}px`,
                '--i': cell.i.toFixed(3),
              } as CSSProperties
            }
          />
        )
      })}
    </svg>
  )
}
