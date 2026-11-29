/** The schedule form's pure control logic: the wire shape ↔ six input kinds,
 * all fields as strings for controlled inputs. No semantic validation here —
 * that is the backend's `automations preview`, which owns cron (the plan's
 * one-implementation rule). */

export type ControlKind =
  | 'interval'
  | 'daily'
  | 'weekly'
  | 'monthly'
  | 'once'
  | 'cron'

export interface ScheduleControl {
  kind: ControlKind
  every: string
  unit: 'minute' | 'hour'
  atMinute: string
  at: string
  days: number[]
  day: string
  on: string
  expr: string
}

export function emptyControl(): ScheduleControl {
  return {
    kind: 'daily',
    every: '5',
    unit: 'minute',
    atMinute: '0',
    at: '09:00',
    days: [1, 2, 3, 4, 5],
    day: '1',
    on: '',
    expr: '',
  }
}

const HHMM = /^\d{2}:\d{2}$/

export function controlFromSchedule(
  schedule: Record<string, unknown>,
): ScheduleControl {
  const kind = String(schedule.kind ?? 'daily') as ControlKind
  const control = emptyControl()
  control.kind = kind
  if (kind === 'interval') {
    control.every = String(schedule.every ?? 5)
    control.unit = schedule.unit === 'hour' ? 'hour' : 'minute'
    control.atMinute = String(schedule.at_minute ?? 0)
  } else if (kind === 'daily') {
    control.at = String(schedule.at ?? '09:00')
  } else if (kind === 'weekly') {
    control.days = (Array.isArray(schedule.days) ? schedule.days : []) as number[]
    control.at = String(schedule.at ?? '09:00')
  } else if (kind === 'monthly') {
    control.day = String(schedule.day ?? 1)
    control.at = String(schedule.at ?? '09:00')
  } else if (kind === 'once') {
    control.on = String(schedule.on ?? '')
  } else if (kind === 'cron') {
    control.expr = String(schedule.expr ?? '')
  }
  return control
}

export function scheduleFromControl(
  control: ScheduleControl,
): Record<string, unknown> | null {
  switch (control.kind) {
    case 'interval': {
      const every = Number(control.every)
      const atMinute = Number(control.atMinute)
      if (!Number.isInteger(every) || every < 1) return null
      if (!Number.isInteger(atMinute) || atMinute < 0 || atMinute > 59) return null
      return control.unit === 'hour'
        ? { kind: 'interval', every, unit: 'hour', at_minute: atMinute }
        : { kind: 'interval', every, unit: 'minute', at_minute: 0 }
    }
    case 'daily':
      if (!HHMM.test(control.at)) return null
      return { kind: 'daily', at: control.at }
    case 'weekly':
      if (control.days.length === 0 || !HHMM.test(control.at)) return null
      return {
        kind: 'weekly',
        days: [...control.days].sort((a, b) => a - b),
        at: control.at,
      }
    case 'monthly': {
      if (!HHMM.test(control.at)) return null
      const day = control.day
      if (day === 'last') return { kind: 'monthly', day: 'last', at: control.at }
      const number = Number(day)
      if (!Number.isInteger(number) || number < 1 || number > 28) return null
      return { kind: 'monthly', day: number, at: control.at }
    }
    case 'once':
      // "YYYY-MM-DD HH:MM" complete, or nothing.
      if (!/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/.test(control.on)) return null
      return { kind: 'once', on: control.on }
    case 'cron':
      if (control.expr.trim() === '') return null
      return { kind: 'cron', expr: control.expr.trim() }
  }
}

const WEEKDAYS_ZH = ['一', '二', '三', '四', '五', '六', '日'] as const
const WEEKDAYS_EN = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'] as const

export function weekdayLabel(day: number, locale: 'zh' | 'en'): string {
  const names = locale === 'zh' ? WEEKDAYS_ZH : WEEKDAYS_EN
  return names[day - 1] ?? ''
}
