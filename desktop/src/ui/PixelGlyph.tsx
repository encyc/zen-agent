/** Coarse pixel glyphs for the appearance switch: moon, sun, display.
 *
 * The reference toggle draws them on a 15×15 field; at control size that grid
 * turns to mush, so these use a 9×9 field with 5-unit cells — the same rounded
 * pixel language, legible at 20–26px. Shape geometry is deterministic; the
 * component only paints, and inherits colour.
 *
 * The moon keeps the reference's two tones — the lit crescent at full strength,
 * the rest of the disc as a shade — because at 21px a bare crescent reads as a
 * smudge while a shaded disc still reads as a moon. `PixelMorph` reuses these
 * cells to animate between the shapes. */

import css from './PixelGlyph.module.css'

export const GRID = 9
export const CELL = 5
export const PITCH = 6
export const VIEWBOX = GRID * PITCH - (PITCH - CELL)

const MID = (GRID - 1) / 2

export type GlyphShape = 'moon' | 'sun' | 'display'
/** `shade` marks a cell the shape draws dimmed rather than at full strength. */
export type GlyphCell = { r: number; c: number; shade?: boolean }

const dist = (r: number, c: number, cr: number, cc: number) => Math.hypot(r - cr, c - cc)

function builds(shape: GlyphShape): GlyphCell[] {
  const cells: GlyphCell[] = []
  const push = (r: number, c: number, shade = false) => {
    if (r < 0 || c < 0 || r >= GRID || c >= GRID) return
    cells.push({ r, c, shade })
  }
  for (let r = 0; r < GRID; r += 1) {
    for (let c = 0; c < GRID; c += 1) {
      const dr = Math.abs(r - MID)
      const dc = Math.abs(c - MID)
      if (shape === 'moon') {
        // A disc, with a second disc offset up and right left in shade.
        if (dist(r, c, MID, MID) <= 3.8) push(r, c, dist(r, c, MID - 1.8, MID + 2.4) <= 3.9)
      } else if (shape === 'sun') {
        if (dist(r, c, MID, MID) <= 2.4) push(r, c)
        else if (
          (dr === 0 && (dc === 3 || dc === 4)) ||
          (dc === 0 && (dr === 3 || dr === 4)) ||
          (dr === 3 && dc === 3)
        ) {
          push(r, c)
        }
      } else {
        // A display: a lit frame with a stand.
        const frame =
          (r === 1 || r === 4) && c >= 1 && c <= 7
            ? true
            : (c === 1 || c === 7) && r >= 1 && r <= 4
              ? true
              : false
        if (frame) push(r, c)
        else if (r === 5 && c === MID) push(r, c)
        else if (r === 6 && c >= MID - 1 && c <= MID + 1) push(r, c)
      }
    }
  }
  // Two companion stars keep the moon from reading as a plain crescent.
  if (shape === 'moon') {
    push(0, 7)
    push(1, 8)
  }
  return cells
}

export const SHAPES: Record<GlyphShape, GlyphCell[]> = {
  moon: builds('moon'),
  sun: builds('sun'),
  display: builds('display'),
}

export function PixelGlyph({
  shape,
  size = 22,
  className,
}: {
  shape: GlyphShape
  size?: number
  className?: string
}) {
  return (
    <svg
      className={className === undefined ? css.glyph : `${css.glyph} ${className}`}
      viewBox={`0 0 ${VIEWBOX} ${VIEWBOX}`}
      width={size}
      height={size}
      aria-hidden
      focusable="false"
      data-pixel-glyph={shape}
    >
      {SHAPES[shape].map(({ r, c, shade }) => (
        <rect
          key={`${r}-${c}`}
          x={c * PITCH}
          y={r * PITCH}
          width={CELL}
          height={CELL}
          rx={1.1}
          opacity={shade === true ? 0.32 : 1}
        />
      ))}
    </svg>
  )
}
