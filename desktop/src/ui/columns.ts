/** Column solve — port of dsh ui-layout columns.ts. The right column shrinks,
 * then loses its track, before the center drops below its minimum. */

export interface Columns {
  /** The whole left track: the destination rail plus the open panel. */
  sidebar: number
  /** The panel's own width; zero while it is folded down to the rail. */
  panel: number
  center: number
  rightbar: number
}

export const CENTER_MIN = 450
/** The destination rail. It stays when the panel folds, so a frame that has
 * one is never without a way back — except where there is no rail at all (a
 * detached session window, the work panel's fullscreen). */
export const RAIL_WIDTH = 48
/** The panel beside the rail. Wide enough for a session title and its age on
 * one line; the rail's 48 come on top of it. */
export const SIDEBAR_MIN = 240
export const SIDEBAR_MAX = 520
export const SIDEBAR_DEFAULT = 280

/** pi's clamp: min(520px, calc(100vw - 320px)), never below the drag floor.
 * The rail is part of what the panel leaves room for. */
export function sidebarMax(viewport: number): number {
  return Math.max(SIDEBAR_MIN, Math.min(SIDEBAR_MAX, viewport - RAIL_WIDTH - 320))
}
export const SIDEBAR_AUTO_COLLAPSE = 1024
export const RIGHTBAR_MIN = 244
export const RIGHTBAR_DEFAULT = 360
export const RIGHTBAR_MAX_RATIO = 0.7
export const RIGHTBAR_DEFAULT_RATIO = 0.45

export function clampWidth(px: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, Math.round(px)))
}

/** The conversation band's side gutters, in pixels: the empty margin the
 * centred lane leaves on each side of its host. `useChatBand` subtracts both
 * from the host column it measures. */
export const CHAT_GUTTER = 24

/** The conversation band's ceiling, in pixels. The band follows the window
 * instead of plateauing at a fixed 760px, but on a very wide screen an
 * uncapped band would stretch 14px prose past ~125 Latin characters a line —
 * so it stops here. Prose shares this edge with tool rows and the composer. */
export const CHAT_BAND_MAX = 1000

/** The conversation band: the center column less one gutter on each side,
 * capped at `CHAT_BAND_MAX`. It used to plateau at a fixed 760px, so widening
 * the window only grew the gutters while the transcript, the composer and the
 * ask card stayed put. The composer and the ask card read the same number, so
 * they stay flush with the transcript at every window size. */
export function chatBand(center: number): number {
  return Math.min(CHAT_BAND_MAX, Math.max(0, Math.round(center) - 2 * CHAT_GUTTER))
}

/** `sidebar` is the panel's preference: a width, or zero while it is folded.
 * `rail` says whether the frame has a destination rail to fold down to. */
export function computeColumns(
  viewport: number,
  sidebar: number,
  rightbar: number,
  rail = true,
): Columns {
  // A folded panel owns no width of its own. Where there is a rail the left
  // track keeps its 48px and the destination stays one click away; where there
  // is none the track closes entirely, so there is no residual strip to click
  // past.
  const panel = sidebar === 0 ? 0 : clampWidth(sidebar, SIDEBAR_MIN, sidebarMax(viewport))
  const s = (rail ? RAIL_WIDTH : 0) + panel
  const available = viewport - s - CENTER_MIN
  const r =
    rightbar === 0 || available < RIGHTBAR_MIN
      ? 0
      : Math.min(available, clampWidth(rightbar, RIGHTBAR_MIN, viewport * RIGHTBAR_MAX_RATIO))
  return { sidebar: s, panel, center: Math.max(0, viewport - s - r), rightbar: r }
}

/** The work panel's fullscreen solve: the work rail owns the whole viewport.
 * The destination rail and the panel are dropped too — fullscreen is a review
 * surface, and switching sessions there would need the layout it just gave
 * away; Escape restores the previous three-column frame. A layout branch, not
 * an overlay. */
export function computeFullscreenColumns(viewport: number): Columns {
  return { sidebar: 0, panel: 0, center: 0, rightbar: Math.max(0, viewport) }
}
