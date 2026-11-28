/** Pure view logic for the automations page — no DOM, no stores, no clock:
 * everything the card renders is computed here so `node --test` can pin it.
 * Wording mirrors the backend's `Schedule.describe` (one vocabulary per
 * concept), and every string is looked up through the caller's `t` at render
 * time — these functions return keys and numbers, not prose. */

import type { AutomationTaskView } from '../rpc/types.ts'
import type { TaskStatus } from './automationsStore.ts'

export type Filter = 'all' | 'running' | 'done' | 'failed'

const WEEKDAYS_ZH = ['一', '二', '三', '四', '五', '六', '日'] as const
const WEEKDAYS_EN = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'] as const

/** The card's filter bucket: running/queued are "in progress"; completed or
 * a last `done` round is finished; a failed/timeout/stopped/interrupted last
 * round is failed; everything else waits in `all`. */
export function filterBucket(task: AutomationTaskView, status: TaskStatus): Filter | 'all' {
  if (status === 'running' || status === 'queued') return 'running'
  if (status === 'failed') return 'failed'
  if (status === 'completed' || status === 'expired' || task.lastRun?.status === 'done') {
    return 'done'
  }
  return 'all'
}

export function filterTasks(
  tasks: AutomationTaskView[],
  filter: Filter,
  query: string,
  now: number,
): AutomationTaskView[] {
  const needle = query.trim().toLowerCase()
  return tasks.filter((task) => {
    if (needle !== '') {
      const haystack = `${task.title}\n${task.prompt}`.toLowerCase()
      if (!haystack.includes(needle)) return false
    }
    if (filter === 'all') return true
    return filterBucket(task, taskStatusOf(task, now)) === filter
  })
}

/** taskStatus needs the store's requestedAt; the view recomputes the cheap
 * part (live/queued/server status) so pure callers can share the bucket. */
function taskStatusOf(task: AutomationTaskView, _now: number): TaskStatus {
  if (task.current?.run) return 'running'
  if (task.current?.queued) return 'queued'
  if (task.status === 'paused') return 'paused'
  if (task.status === 'completed') return 'completed'
  if (task.status === 'expired') return 'expired'
  const last = task.lastRun?.status
  if (last === 'failed' || last === 'timeout' || last === 'stopped' || last === 'interrupted') {
    return 'failed'
  }
  return 'ok'
}

const TWO_DIGITS = (value: number): string => String(value).padStart(2, '0')

/** The schedule as words, matching the backend's describe vocabulary. */
export function scheduleText(
  schedule: Record<string, unknown>,
  locale: 'zh' | 'en',
): string {
  const kind = String(schedule.kind ?? '')
  const at = String(schedule.at ?? '')
  if (kind === 'daily') {
    return locale === 'zh' ? `每天 ${at}` : `daily at ${at}`
  }
  if (kind === 'interval') {
    const every = Number(schedule.every ?? 0)
    const unit = String(schedule.unit ?? 'minute')
    if (unit === 'hour') {
      const minute = TWO_DIGITS(Number(schedule.at_minute ?? 0))
      return locale === 'zh'
        ? `每 ${every} 小时，第 ${minute} 分`
        : `every ${every}h at :${minute}`
    }
    return locale === 'zh' ? `每 ${every} 分钟` : `every ${every}m`
  }
  if (kind === 'weekly') {
    const days = (Array.isArray(schedule.days) ? schedule.days : []) as number[]
    const names = days
      .map((day) => (locale === 'zh' ? WEEKDAYS_ZH[day - 1] : WEEKDAYS_EN[day - 1]))
      .filter((name) => name !== undefined)
      .join(locale === 'zh' ? ',' : ',')
    return locale === 'zh' ? `每周 ${names} ${at}` : `weekly ${names} at ${at}`
  }
  if (kind === 'monthly') {
    const day = String(schedule.day ?? 1)
    const label =
      locale === 'zh'
        ? day === 'last'
          ? '最后一天'
          : `第 ${day} 天`
        : day === 'last'
          ? 'the last day'
          : `day ${day}`
    return locale === 'zh' ? `每月${label} ${at}` : `monthly on ${label} at ${at}`
  }
  if (kind === 'once') {
    const on = String(schedule.on ?? '')
    return locale === 'zh' ? `一次 ${on}` : `once at ${on}`
  }
  if (kind === 'cron') {
    const expr = String(schedule.expr ?? '')
    return locale === 'zh' ? `cron ${expr}` : `cron ${expr}`
  }
  return locale === 'zh' ? '未知时间表' : 'unknown schedule'
}

export interface CardLine {
  mark: 'clock' | 'running' | 'failed'
  text: string
  view: boolean
}

/** The card's second line: when it next fires, or how long the live round has
 * run, or why the last one failed. `view` offers "watch it" only for a live
 * round. */
export function cardLine(
  task: AutomationTaskView,
  status: TaskStatus,
  now: number,
  locale: 'zh' | 'en',
): CardLine {
  const live = task.current?.run
  if (live) {
    const elapsedS = Math.max(0, Math.floor(now - live.startedAt))
    const text =
      locale === 'zh'
        ? `第 ${live.runNumber} 次运行中 · 已运行 ${elapsedS} 秒`
        : `run #${live.runNumber} in progress · ${elapsedS}s`
    return { mark: 'running', text, view: true }
  }
  if (status === 'failed' || task.lastRun?.status === 'failed') {
    const reason = task.lastRun?.error ?? ''
    const text =
      locale === 'zh'
        ? `上次失败${reason !== '' ? `：${reason}` : ''}`
        : `last run failed${reason !== '' ? `: ${reason}` : ''}`
    return { mark: 'failed', text, view: false }
  }
  if (status === 'queued') {
    return {
      mark: 'clock',
      text: locale === 'zh' ? '排队等待中' : 'waiting for a slot',
      view: false,
    }
  }
  if (status === 'completed' || status === 'expired') {
    return {
      mark: 'clock',
      text: locale === 'zh' ? '已完成' : 'completed',
      view: false,
    }
  }
  if (task.nextDue === null) {
    return {
      mark: 'clock',
      text: locale === 'zh' ? '已完成' : 'completed',
      view: false,
    }
  }
  const due = new Date(task.nextDue * 1000)
  const pad = TWO_DIGITS
  const when = `${due.getFullYear()}-${pad(due.getMonth() + 1)}-${pad(due.getDate())} ${pad(due.getHours())}:${pad(due.getMinutes())}`
  const text = locale === 'zh' ? `下次 ${when}` : `next ${when}`
  return { mark: 'clock', text, view: false }
}

export function schedulerActionsEnabled(schedulerActive: boolean): boolean {
  return schedulerActive
}

/** `GMT+8` / `GMT-5`: minutes east of UTC → the wall-clock label. */
export function tzLabel(offsetMinutes: number): string {
  const sign = offsetMinutes < 0 ? '-' : '+'
  const minutes = Math.abs(offsetMinutes)
  const hours = Math.floor(minutes / 60)
  const rest = minutes % 60
  return `GMT${sign}${hours}${rest !== 0 ? `:${TWO_DIGITS(rest)}` : ''}`
}
