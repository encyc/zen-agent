/** Column solve — port of dsh ui-layout columns.ts. The right column shrinks,
 * then loses its track, before the center drops below its minimum. */

import { CHAT_WIDTH_DEFAULT } from '../shared/layout.ts'

export interface Columns {
  sidebar: number
  center: number
  rightbar: number
}

export const CENTER_MIN = 450
export const SIDEBAR_MIN = 240
export const SIDEBAR_MAX = 520
export const SIDEBAR_DEFAULT = 275

/** pi's clamp: min(520px, calc(100vw - 320px)), never below the drag floor. */
export function sidebarMax(viewport: number): number {
  return Math.max(SIDEBAR_MIN, Math.min(SIDEBAR_MAX, viewport - 320))
}
export const SIDEBAR_AUTO_COLLAPSE = 1024
export const RIGHTBAR_MIN = 244
export const RIGHTBAR_DEFAULT = 360
export const RIGHTBAR_MAX_RATIO = 0.7
export const RIGHTBAR_DEFAULT_RATIO = 0.45

export const CHAT_WIDTH_MIN = 560
export const CHAT_WIDTH_MAX = 900
export { CHAT_WIDTH_DEFAULT } from '../shared/layout.ts'

export function clampChatWidth(px: number): number {
  return Number.isFinite(px) ? clampWidth(px, CHAT_WIDTH_MIN, CHAT_WIDTH_MAX) : CHAT_WIDTH_DEFAULT
}

export function clampWidth(px: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, Math.round(px)))
}

export function computeColumns(
  viewport: number,
  sidebar: number,
  rightbar: number,
): Columns {
  // A collapsed sidebar owns no column at all: pi unmounts the rail and gives
  // the center the full width, so there is no residual strip to click past.
  const s = sidebar === 0 ? 0 : clampWidth(sidebar, SIDEBAR_MIN, sidebarMax(viewport))
  const available = viewport - s - CENTER_MIN
  const r =
    rightbar === 0 || available < RIGHTBAR_MIN
      ? 0
      : Math.min(available, clampWidth(rightbar, RIGHTBAR_MIN, viewport * RIGHTBAR_MAX_RATIO))
  return { sidebar: s, center: Math.max(0, viewport - s - r), rightbar: r }
}

/** The work panel's fullscreen solve: the rail owns the whole viewport. The
 * sidebar is dropped too — fullscreen is a review surface, and switching
 * sessions there would need the layout it just gave away; Escape restores the
 * previous three-column frame. A layout branch, not an overlay. */
export function computeFullscreenColumns(viewport: number): Columns {
  return { sidebar: 0, center: 0, rightbar: Math.max(0, viewport) }
}
