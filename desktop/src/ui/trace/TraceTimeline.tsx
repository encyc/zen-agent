/** The timing overview: three lanes over the recorded clock.
 *
 * A fixed 50px strip above the ledger. Dragging selects a range (which filters
 * the ledger), the wheel zooms the time domain, and the right button pans or
 * clears. Nothing here invents a duration: a record with no usable clock has
 * no span, and a running one shows its start marker only. */

import {
  useCallback,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
  type WheelEvent as ReactWheelEvent,
} from 'react'
import { useT } from '../../i18n/locale'
import type { TimelineModel, TimelineMode, TimeRange } from '../../trace/timeline'
import css from './TraceTimeline.module.css'

const MINIMUM_DRAG_PX = 3
const LANES = ['trace.lane.input', 'trace.lane.model', 'trace.lane.tools'] as const

export interface TraceTimelineProps {
  model: TimelineModel | null
  mode: TimelineMode
  range: TimeRange | null
  searchMatches: ReadonlySet<number> | null
  onRangeChange(range: TimeRange | null): void
  onRecordSelect(index: number): void
  onRecordFocus(index: number): void
}

interface Drag {
  pointerId: number
  anchor: number
  clientX: number
}

function clamp(value: number, minimum: number, maximum: number): number {
  return Math.min(maximum, Math.max(minimum, value))
}

export function TraceTimeline(props: TraceTimelineProps) {
  const t = useT()
  const trackRef = useRef<HTMLDivElement | null>(null)
  const drag = useRef<Drag | null>(null)
  const [draft, setDraft] = useState<TimeRange | null>(null)
  const [viewport, setViewport] = useState<TimeRange | null>(null)

  const domain = useMemo<TimeRange | null>(() => {
    if (props.model === null) return null
    const full = { start: props.model.start, end: props.model.end }
    if (viewport === null) return full
    return {
      start: clamp(viewport.start, full.start, full.end),
      end: clamp(viewport.end, full.start, full.end),
    }
  }, [props.model, viewport])

  const fractionAt = useCallback((clientX: number): number => {
    const track = trackRef.current
    if (track === null) return 0
    const rect = track.getBoundingClientRect()
    return clamp((clientX - rect.left) / Math.max(1, rect.width), 0, 1)
  }, [])

  const timeAt = useCallback(
    (clientX: number): number => {
      if (domain === null) return 0
      return domain.start + fractionAt(clientX) * (domain.end - domain.start)
    },
    [domain, fractionAt],
  )

  const recordIndexAt = useCallback((target: EventTarget | null): number | null => {
    if (!(target instanceof HTMLElement)) return null
    const span = target.closest<HTMLElement>('[data-timeline-record-index]')
    const raw = span?.dataset.timelineRecordIndex
    if (raw === undefined) return null
    const index = Number(raw)
    return Number.isFinite(index) ? index : null
  }, [])

  const onPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button === 2) {
      // Right button clears the selection; with no selection it does nothing.
      if (props.range !== null) props.onRangeChange(null)
      return
    }
    if (event.button !== 0 || domain === null) return
    drag.current = { pointerId: event.pointerId, anchor: timeAt(event.clientX), clientX: event.clientX }
    event.currentTarget.setPointerCapture(event.pointerId)
    setDraft({ start: drag.current.anchor, end: drag.current.anchor })
  }

  const onPointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    const state = drag.current
    if (state === null || state.pointerId !== event.pointerId || domain === null) return
    const point = timeAt(event.clientX)
    setDraft({
      start: Math.min(state.anchor, point),
      end: Math.max(state.anchor, point),
    })
  }

  const onPointerUp = (event: ReactPointerEvent<HTMLDivElement>) => {
    const state = drag.current
    if (state === null || state.pointerId !== event.pointerId) return
    drag.current = null
    setDraft(null)
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId)
    }
    const clicked = Math.abs(event.clientX - state.clientX) < MINIMUM_DRAG_PX
    if (clicked) {
      const index = recordIndexAt(event.target)
      if (index !== null) {
        props.onRecordSelect(index)
        return
      }
      if (props.model !== null && domain !== null && props.model.spans.length > 0) {
        const point = timeAt(event.clientX)
        let nearest = props.model.spans[0]
        for (const span of props.model.spans) {
          if (Math.abs(span.start - point) < Math.abs(nearest.start - point)) nearest = span
        }
        props.onRecordFocus(nearest.index)
      }
      return
    }
    const point = timeAt(event.clientX)
    props.onRangeChange({
      start: Math.min(state.anchor, point),
      end: Math.max(state.anchor, point),
    })
  }

  const onWheel = (event: ReactWheelEvent<HTMLDivElement>) => {
    if (props.model === null || domain === null) return
    event.preventDefault()
    const full = { start: props.model.start, end: props.model.end }
    const fullDuration = Math.max(1, full.end - full.start)
    const focus = timeAt(event.clientX)
    const zoom = event.deltaY > 0 ? 1.25 : 0.8
    const duration = clamp((domain.end - domain.start) * zoom, fullDuration / 200, fullDuration)
    const start = clamp(focus - (focus - domain.start) * zoom, full.start, full.end - duration)
    setViewport({ start, end: start + duration })
  }

  if (props.model === null || domain === null) {
    return (
      <section className={css.root} aria-label={t('trace.timeline.aria')} data-trace-timeline>
        <div className={css.labels} aria-hidden="true">
          {LANES.map((lane) => (
            <span key={lane}>{t(lane)}</span>
          ))}
        </div>
        <div className={css.track}>
          <span className={css.empty}>{t('trace.timeline.noTiming')}</span>
        </div>
      </section>
    )
  }

  const span = Math.max(1, domain.end - domain.start)
  const active = draft ?? props.range
  const selection =
    active === null
      ? null
      : {
          left: clamp(((active.start - domain.start) / span) * 100, 0, 100),
          width: clamp(((active.end - active.start) / span) * 100, 0, 100),
        }

  return (
    <section className={css.root} aria-label={t('trace.timeline.aria')} data-trace-timeline>
      <div className={css.labels} aria-hidden="true">
        {LANES.map((lane) => (
          <span key={lane}>{t(lane)}</span>
        ))}
      </div>
      <div
        className={css.track}
        ref={trackRef}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={() => {
          drag.current = null
          setDraft(null)
        }}
        onWheel={onWheel}
        onContextMenu={(event) => {
          event.preventDefault()
        }}
      >
        {props.model.spans
          .filter((item) => item.end >= domain.start && item.start <= domain.end)
          .map((item) => {
            const left = clamp(((item.start - domain.start) / span) * 100, 0, 100)
            const width = clamp(((item.end - item.start) / span) * 100, 0.4, 100)
            return (
              <span
                key={item.index}
                className={css.span}
                data-timeline-record-index={item.index}
                data-lane={item.lane}
                data-kind={item.kind}
                data-error={item.isError || undefined}
                data-matched={props.searchMatches?.has(item.index) === true || undefined}
                style={{ left: `${left}%`, width: `${width}%` }}
                title={`#${item.index}`}
              />
            )
          })}
        {selection !== null && (
          <span
            className={css.selection}
            style={{ left: `${selection.left}%`, width: `${selection.width}%` }}
            aria-hidden="true"
          />
        )}
      </div>
    </section>
  )
}
