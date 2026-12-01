/** The schedule control: kind selector plus the per-kind inputs, with the
 * "next runs" preview underneath. Validation and computation live on the
 * backend (`automations preview`) — this only renders what comes back. */

import { useEffect, useRef, useState } from 'react'
import {
  scheduleFromControl,
  weekdayLabel,
  type ControlKind,
  type ScheduleControl,
} from '../../state/scheduleControl.ts'
import { scheduleText, tzLabel } from '../../state/automationsView.ts'
import { useAppStore } from '../../state/appStore.ts'
import { useSettingsStore } from '../../state/stores'
import { useT } from '../../i18n/locale'
import type { MessageKey } from '../../i18n/messages'
import css from './ScheduleField.module.css'

const KINDS: ControlKind[] = ['interval', 'daily', 'weekly', 'monthly', 'once', 'cron']

const KIND_KEYS: Record<ControlKind, MessageKey> = {
  interval: 'automations.kind.interval',
  daily: 'automations.kind.daily',
  weekly: 'automations.kind.weekly',
  monthly: 'automations.kind.monthly',
  once: 'automations.kind.once',
  cron: 'automations.kind.cron',
}

const TWO = (value: number): string => String(value).padStart(2, '0')

/** Time-only for today's slots; a date prefix once the slot is another day
 * (a `once` schedule days out must not read "09:00" with no anchor). */
function previewStamp(epochSeconds: number): string {
  const date = new Date(epochSeconds * 1000)
  const time = `${TWO(date.getHours())}:${TWO(date.getMinutes())}`
  const today = new Date()
  if (
    date.getFullYear() === today.getFullYear() &&
    date.getMonth() === today.getMonth() &&
    date.getDate() === today.getDate()
  ) {
    return time
  }
  return `${date.getFullYear()}-${TWO(date.getMonth() + 1)}-${TWO(date.getDate())} ${time}`
}

export function ScheduleField(props: {
  control: ScheduleControl
  onChange(control: ScheduleControl): void
}) {
  const t = useT()
  const locale = useSettingsStore((state) => state.locale)
  const control = props.control
  const schedule = scheduleFromControl(control)
  // `scheduleFromControl` builds a fresh object every render; the effect
  // must key on the VALUE, or the preview loop re-arms itself forever.
  const scheduleKey = schedule === null ? null : JSON.stringify(schedule)
  const [preview, setPreview] = useState<{ valid: boolean; problem: string | null; next: number[] } | null>(null)
  const previewTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => {
    if (scheduleKey === null) {
      setPreview(null)
      return
    }
    const schedule = JSON.parse(scheduleKey) as Record<string, unknown>
    if (previewTimer.current !== null) clearTimeout(previewTimer.current)
    previewTimer.current = setTimeout(() => {
      void useAppStore
        .getState()
        .client()
        .send({ type: 'automations', op: 'preview', schedule })
        .then((frame) => {
          if (frame.type === 'result' && frame.ok === true) {
            setPreview({
              valid: frame.valid === true,
              problem: (frame.problem as string | null) ?? null,
              next: (frame.next as number[]) ?? [],
            })
          }
        })
        .catch(() => {})
    }, 300)
    return () => {
      if (previewTimer.current !== null) clearTimeout(previewTimer.current)
    }
  }, [scheduleKey])

  const set = (patch: Partial<ScheduleControl>) =>
    props.onChange({ ...control, ...patch })

  const toggleDay = (day: number) => {
    const days = control.days.includes(day)
      ? control.days.filter((entry) => entry !== day)
      : [...control.days, day]
    set({ days })
  }

  return (
    <div className={css.field} data-field="schedule">
      <div className={css.kinds} data-field="schedule-kind">
        {KINDS.map((kind) => (
          <button
            key={kind}
            type="button"
            className={control.kind === kind ? css.kindActive : css.kind}
            onClick={() => set({ kind })}
          >
            {t(KIND_KEYS[kind])}
          </button>
        ))}
      </div>

      <div className={css.inputs}>
        {control.kind === 'interval' && (
          <>
            <input
              className={css.input}
              aria-label={t('automations.kind.every')}
              value={control.every}
              onChange={(event) => set({ every: event.target.value })}
              inputMode="numeric"
            />
            <select
              className={css.input}
              aria-label={t('automations.kind.unit')}
              value={control.unit}
              onChange={(event) => set({ unit: event.target.value === 'hour' ? 'hour' : 'minute' })}
            >
              <option value="minute">{t('automations.unitMinutes')}</option>
              <option value="hour">{t('automations.unitHours')}</option>
            </select>
            {control.unit === 'hour' && (
              <input
                className={css.input}
                aria-label={t('automations.kind.atMinute')}
                value={control.atMinute}
                onChange={(event) => set({ atMinute: event.target.value })}
                inputMode="numeric"
                placeholder=":00"
              />
            )}
          </>
        )}
        {(control.kind === 'daily' || control.kind === 'weekly' || control.kind === 'monthly') && (
          <input
            className={css.input}
            aria-label={t('automations.kind.at')}
            value={control.at}
            onChange={(event) => set({ at: event.target.value })}
            placeholder="09:00"
          />
        )}
        {control.kind === 'weekly' && (
          <div className={css.days}>
            {[1, 2, 3, 4, 5, 6, 7].map((day) => (
              <button
                key={day}
                type="button"
                className={control.days.includes(day) ? css.dayActive : css.day}
                onClick={() => toggleDay(day)}
              >
                {weekdayLabel(day, locale)}
              </button>
            ))}
          </div>
        )}
        {control.kind === 'monthly' && (
          <select
            className={css.input}
            aria-label={t('automations.kind.day')}
            value={control.day}
            onChange={(event) => set({ day: event.target.value })}
          >
            <option value="last">{t('automations.dayLast')}</option>
            {Array.from({ length: 28 }, (_, index) => index + 1).map((day) => (
              <option key={day} value={String(day)}>
                {day}
              </option>
            ))}
          </select>
        )}
        {control.kind === 'once' && (
          <input
            className={css.input}
            aria-label={t('automations.kind.onceAt')}
            value={control.on}
            onChange={(event) => set({ on: event.target.value })}
            placeholder="2026-12-01 09:00"
          />
        )}
        {control.kind === 'cron' && (
          <input
            className={css.input}
            aria-label="cron"
            value={control.expr}
            onChange={(event) => set({ expr: event.target.value })}
            placeholder="0 9 * * 1-5"
          />
        )}
      </div>

      <div className={css.preview}>
        {schedule !== null && <span>{scheduleText(schedule, locale)}</span>}
        {schedule !== null && (
          <span className={css.previewMuted}>{tzLabel(-new Date().getTimezoneOffset())}</span>
        )}
        {preview !== null && !preview.valid && preview.problem !== null && (
          <span className={css.problem} data-schedule-problem>
            {preview.problem}
          </span>
        )}
        {preview !== null && preview.valid && preview.next.length > 0 && (
          <span className={css.previewNext} data-schedule-next>
            <span className={css.previewLabel}>{t('automations.nextRuns')}</span>
            {preview.next.map((slot) => (
              <span key={slot} className={css.previewTime}>
                {previewStamp(slot)}
              </span>
            ))}
          </span>
        )}
      </div>
    </div>
  )
}
