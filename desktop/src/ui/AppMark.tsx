/** The brand mark: the bundled app icon, falling back to a drawn copy of the
 * "ZN" cube when the asset can't load. A stale webview cache can keep 404ing
 * the old hashed asset forever — a broken-image glyph must never stand in for
 * the brand. */

import { useState } from 'react'
import appIcon from '../assets/app-icon.png'
import { ZEN_MARK } from './zenMark'

/** The icon grid the PNG is drawn on: an 824px tile centred on a 1024px canvas,
 * the mark at 0.72 of that tile. Keeping the same numbers here is what lets the
 * drawing stand in for the asset without the page shifting around it. */
const GRID = 1024
const TILE = 824
const TILE_OFFSET = (GRID - TILE) / 2
const TILE_CORNER = 165
const MARK_FRACTION = 0.72

export function AppMark(props: React.ComponentProps<'img'>) {
  const [failed, setFailed] = useState(false)
  if (failed) {
    // Drawn in the palette's own ink on the canvas colour, so the plate and the
    // cube both read on either side of the mode switch. Callers pass img-style
    // props (alt, draggable, data-*), so the svg side narrows them.
    const { alt, ...svgProps } = props
    const height = TILE * MARK_FRACTION
    const width = (height * ZEN_MARK.width) / ZEN_MARK.height
    const scale = height / ZEN_MARK.height
    return (
      <svg
        viewBox={`0 0 ${GRID} ${GRID}`}
        role={alt ? 'img' : undefined}
        aria-label={alt || undefined}
        aria-hidden={alt ? undefined : true}
        {...(svgProps as React.ComponentProps<'svg'>)}
        data-app-mark="fallback"
      >
        <rect
          x={TILE_OFFSET}
          y={TILE_OFFSET}
          width={TILE}
          height={TILE}
          rx={TILE_CORNER}
          fill="var(--dsw-alias-bg-base)"
        />
        <g
          transform={`translate(${(GRID - width) / 2} ${(GRID - height) / 2}) scale(${scale})`}
        >
          {ZEN_MARK.faces.map((face) => (
            <path key={face} d={face} fill="currentColor" />
          ))}
        </g>
      </svg>
    )
  }
  return <img alt="" {...props} src={appIcon} onError={() => setFailed(true)} />
}
