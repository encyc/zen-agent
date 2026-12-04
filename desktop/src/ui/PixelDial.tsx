/** The pixel dial: a 15×15 field of rounded cells that resolves into a moon at
 * night and a sun by day. It is the one ornament the shell allows itself —
 * drawn in the current text colour, animated only when the theme flips.
 *
 * The geometry is computed once at module load with a fixed seed: a moon disc
 * with a checker-shaded bite and a few stars, a sun disc with eight rays. Cells
 * that belong to both shapes hold still across the flip; the rest spring away
 * toward the edge of the field and come back as the other body. */

import css from './PixelDial.module.css'

const GRID = 15
const CENTER = 7
const PITCH = 9
const CELL = 7
const VIEWBOX = GRID * PITCH - (PITCH - CELL)

type Kind = 'moon' | 'sun' | 'both'

interface Cell {
  r: number
  c: number
  kind: Kind
  /** Moon occupancy at this cell: 1 on the lit body, lower on the shaded bite. */
  moon?: number
  dx: number
  dy: number
  delay: number
}

function inDisc(r: number, c: number, cr: number, cc: number, radius: number): boolean {
  return Math.hypot(r - cr, c - cc) <= radius
}

function buildCells(): Cell[] {
  const moon = new Map<string, number>()
  const sun = new Set<string>()

  for (let r = 0; r < GRID; r += 1) {
    for (let c = 0; c < GRID; c += 1) {
      const key = `${r},${c}`
      if (inDisc(r, c, CENTER, CENTER, 5.4)) {
        const shaded = inDisc(r, c, CENTER - 2.4, CENTER + 2.4, 4.7)
        moon.set(key, shaded ? ((r + c) % 2 ? 0.42 : 0.24) : 1)
      }
      const dr = r - CENTER
      const dc = c - CENTER
      if (Math.hypot(dr, dc) <= 3.5) sun.add(key)
      if (dr === 0 && Math.abs(dc) >= 5 && Math.abs(dc) <= 7) sun.add(key)
      if (dc === 0 && Math.abs(dr) >= 5 && Math.abs(dr) <= 7) sun.add(key)
      if (Math.abs(dr) === Math.abs(dc) && Math.abs(dr) >= 4 && Math.abs(dr) <= 5) sun.add(key)
    }
  }

  // The moon keeps a few stars in the upper right; the sun has no companions.
  for (const [r, c, o] of [
    [0, 12, 1],
    [1, 11, 1],
    [1, 12, 1],
    [1, 13, 1],
    [2, 12, 1],
    [1, 8, 0.7],
    [3, 13, 0.7],
  ] as const) {
    moon.set(`${r},${c}`, o)
  }

  // Deterministic scatter direction and stagger: the same dial every launch, so
  // the motion reads as choreography rather than noise.
  let seed = 20261204
  const rand = () => {
    seed = (seed * 1103515245 + 12345) & 0x7fffffff
    return seed / 0x7fffffff
  }

  const cells: Cell[] = []
  for (let r = 0; r < GRID; r += 1) {
    for (let c = 0; c < GRID; c += 1) {
      const key = `${r},${c}`
      const inMoon = moon.has(key)
      const inSun = sun.has(key)
      if (!inMoon && !inSun) continue
      const dr = r - CENTER
      const dc = c - CENTER
      const len = Math.hypot(dr, dc) || 1
      const angle = len === 1 ? rand() * Math.PI * 2 : Math.atan2(dr, dc) + (rand() - 0.5) * 0.5
      const dist = 46 + rand() * 54
      cells.push({
        r,
        c,
        kind: inMoon && inSun ? 'both' : inMoon ? 'moon' : 'sun',
        moon: inMoon ? moon.get(key) : undefined,
        dx: Math.cos(angle) * dist,
        dy: Math.sin(angle) * dist,
        delay: rand() * 0.16,
      })
    }
  }
  return cells
}

const CELLS = buildCells()

const CLASS: Record<Kind, string> = {
  moon: css.moonOnly,
  sun: css.sunOnly,
  both: css.both,
}

export function PixelDial({
  size = 96,
  className,
  title,
}: {
  size?: number
  className?: string
  /** Accessible name; omit for decoration next to a visible label. */
  title?: string
}) {
  return (
    <svg
      className={className === undefined ? css.dial : `${css.dial} ${className}`}
      viewBox={`0 0 ${VIEWBOX} ${VIEWBOX}`}
      width={size}
      height={size}
      role={title === undefined ? undefined : 'img'}
      aria-label={title}
      aria-hidden={title === undefined ? true : undefined}
      focusable="false"
    >
      {CELLS.map((cell) => (
        <rect
          key={`${cell.r}-${cell.c}`}
          className={`${css.cell} ${CLASS[cell.kind]}`}
          x={cell.c * PITCH}
          y={cell.r * PITCH}
          width={CELL}
          height={CELL}
          rx={1.6}
          style={
            {
              '--dx': `${cell.dx.toFixed(1)}px`,
              '--dy': `${cell.dy.toFixed(1)}px`,
              '--d': `${cell.delay.toFixed(3)}s`,
              '--mo': cell.moon ?? 1,
            } as React.CSSProperties
          }
        />
      ))}
    </svg>
  )
}
