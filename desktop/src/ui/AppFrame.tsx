/** Three-column shell (dsh AppFrame equivalent): sidebar | center | rightbar
 * with pointer-capture drag handles and the same column solve. The left track
 * carries the destination rail and the panel beside it — folding the panel
 * leaves the rail — the center holds the conversation, and the right column is
 * a track the work panel asks for. */

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from 'react'
import {
  CENTER_MIN,
  RAIL_WIDTH,
  SIDEBAR_DEFAULT,
  SIDEBAR_MIN,
  computeColumns,
  computeFullscreenColumns,
  sidebarMax,
} from './columns'
import { useChatBand } from './useChatBand'
import css from './AppFrame.module.css'

interface AppFrameProps {
  /** The destination rail. A frame without one (a detached session window)
   * folds its left track away entirely. */
  rail?: ReactNode
  /** Whether the panel beside the rail is open. */
  sidebarOpen: boolean
  /** The panel's own width; the rail's comes on top. */
  sidebarWidth: number
  onSidebarWidth(width: number): void
  onSidebarToggle(): void
  rightbarOpen: boolean
  rightbarWidth: number
  /** Optional full-width top banner spanning above all three columns. */
  topbar?: ReactNode
  /** The work panel's fullscreen: the center column is not rendered at all
   * (chat, room pages and composer) and the work rail fills the rest. The
   * banner is chrome, not a column — it keeps its row. */
  fullscreen?: boolean
  sidebar: ReactNode
  rightbar: ReactNode
  children: ReactNode
}

export function AppFrame(props: AppFrameProps) {
  const frameRef = useRef<HTMLDivElement | null>(null)
  const centerRef = useChatBand<HTMLDivElement>()
  const [viewport, setViewport] = useState(() => window.innerWidth)

  useEffect(() => {
    let raf: number | null = null
    const observer = new ResizeObserver(() => {
      raf ??= requestAnimationFrame(() => {
        raf = null
        setViewport(frameRef.current?.getBoundingClientRect().width ?? window.innerWidth)
      })
    })
    if (frameRef.current) observer.observe(frameRef.current)
    return () => observer.disconnect()
  }, [])

  const hasRail = props.rail !== undefined && props.rail !== null
  const sidebarCollapsed = props.sidebarOpen === false
  const sidebarPreference = sidebarCollapsed ? 0 : props.sidebarWidth || SIDEBAR_DEFAULT
  const rightbarPreference = props.rightbarOpen ? props.rightbarWidth || 380 : 0
  const fullscreen = props.fullscreen === true
  const cols = fullscreen
    ? computeFullscreenColumns(viewport)
    : computeColumns(viewport, sidebarPreference, rightbarPreference, hasRail)

  // Drag handles: pointer capture + rAF throttled deltas, frozen base.
  const [dragging, setDragging] = useState(false)
  const sidebarBase = useRef(0)
  const frame = useRef<number | null>(null)

  const endDrag = useCallback(() => {
    if (frame.current !== null) {
      cancelAnimationFrame(frame.current)
      frame.current = null
    }
    setDragging(false)
  }, [])

  const sidebarDrag = useCallback(
    (event: React.PointerEvent<HTMLDivElement>, start: boolean) => {
      if (start) {
        sidebarBase.current = cols.panel
        setDragging(true)
        return
      }
      // The pointer names the panel's right edge; the rail sits before it.
      const dx = event.clientX - (hasRail ? RAIL_WIDTH : 0) - sidebarBase.current
      if (frame.current !== null) cancelAnimationFrame(frame.current)
      frame.current = requestAnimationFrame(() => {
        frame.current = null
        props.onSidebarWidth(
          Math.min(sidebarMax(viewport), Math.max(SIDEBAR_MIN, sidebarBase.current + dx)),
        )
      })
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [cols.panel, hasRail, props.onSidebarWidth, viewport],
  )

  const hasTopbar = props.topbar !== undefined && props.topbar !== null

  // Both branches write the same three-track shape — `length`,
  // `minmax(length, 1fr)`, `minmax(0, length)` — because
  // `grid-template-columns` only tweens between lists whose tracks pair up and
  // share a type. The old fullscreen branch dropped to a single `1fr` track,
  // which cannot interpolate against a three-track list: the grid snapped in one
  // frame and only the panes' own margins had anything to move, so entering and
  // leaving fullscreen read as a cut rather than a glide.
  const centerMin = cols.rightbar === 0 ? 0 : CENTER_MIN
  const tracks = fullscreen
    ? `0px minmax(0px, 1fr) minmax(0px, ${cols.rightbar}px)`
    : `${cols.sidebar}px minmax(${centerMin}px, 1fr) minmax(0px, ${cols.rightbar}px)`

  return (
    <div
      ref={frameRef}
      className={css.frame}
      // The solved left track is published for the topbar's seat, so the
      // title lane starts where the conversation pane does — in a window narrow
      // enough to clamp the panel, not only at the default width.
      style={
        { gridTemplateColumns: tracks, '--ds-left-track': `${cols.sidebar}px` } as CSSProperties
      }
      data-sidebar-collapsed={sidebarCollapsed || undefined}
      data-rail={hasRail || undefined}
      data-has-topbar={hasTopbar || undefined}
      data-fullscreen={fullscreen || undefined}
      data-dragging={dragging || undefined}
    >
      {hasTopbar && <div className={css.topbarRow}>{props.topbar}</div>}
      {!fullscreen && (
        <div className={css.sidebarCol}>
          {hasRail && <div className={css.railCol}>{props.rail}</div>}
          <div className={css.panelCol}>{props.sidebar}</div>
        </div>
      )}
      {!fullscreen && (
        <div className={css.centerCol} ref={centerRef} data-shell-center>
          {props.children}
        </div>
      )}
      {(fullscreen || cols.rightbar > 0) && (
        <div className={css.rightbarCol}>{props.rightbar}</div>
      )}
      {!fullscreen && !sidebarCollapsed && (
        <div
          className={css.handle}
          data-side="sidebar"
          style={{ left: cols.sidebar }}
          onPointerDown={(event) => {
            if (event.button !== 0) return
            event.preventDefault()
            event.currentTarget.setPointerCapture(event.pointerId)
            sidebarDrag(event, true)
          }}
          onPointerMove={(event) => {
            if (event.currentTarget.hasPointerCapture(event.pointerId)) sidebarDrag(event, false)
          }}
          onPointerUp={endDrag}
          onPointerCancel={endDrag}
        />
      )}
    </div>
  )
}
