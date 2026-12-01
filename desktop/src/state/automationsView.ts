/** Pure view logic for the automations board — no DOM, no stores, no clock:
 * everything the rail, the dispatch list and the profile header render is
 * computed here so `node --test` can pin it. The type is a timetable first:
 * "when does it fire next" and "how did the last round end" are the two
 * questions every row answers, so the time words live beside the data that
 * produces them rather than being re-derived in three components.
 *
 * Wording mirrors the backend's `Schedule.describe` (one vocabulary per
 * concept). Locale-dependent phrases are resolved here with the caller's
 * locale — the same contract `scheduleText` already had — because a rail
 * label and its row label must agree to the minute. */

import type { AutomationTaskView } from '../rpc/types.ts'
import type { TaskStatus } from './automationsStore.ts'
import type { MessageKey } from '../i18n/messages.ts'

export type Filter = 'all' | 'running' | 'done' | 'failed'

/** The list's urgency buckets, in reading order. A task belongs to exactly
 * one: live work, a failure that wants a human, the next scheduled round,
 * a paused task, and one that has finished its schedule. */
export type TaskGroup = 'live' | 'attention' | 'upcoming' | 'paused' | 'finished'

const WEEKDAYS_ZH = ['一', '二', '三', '四', '五', '六', '日'] as const
const WEEKDAYS_EN = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'] as const
const MONTHS_EN = [
  'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
  'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec',
] as const

const TWO_DIGITS = (value: number): string => String(value).padStart(2, '0')

/** A local wall clock: HH:MM. */
export function clockLabel(epochSeconds: number): string {
  const date = new Date(epochSeconds * 1000)
  return `${TWO_DIGITS(date.getHours())}:${TWO_DIGITS(date.getMinutes())}`
}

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

/** The board's filter bucket: running/queued are in progress; completed or
 * expired means the schedule is over; a failed/timeout/stopped/interrupted
 * last round needs attention; everything else waits in `all`. */
export function filterBucket(status: TaskStatus): Filter | 'all' {
  if (status === 'running' || status === 'queued') return 'running'
  if (status === 'failed') return 'failed'
  // `done` means the schedule is over, not "the last round happened to
  // succeed": an active task with a good last round belongs in 全部, and a
  // paused one belongs under its own group, not under 已完成.
  if (status === 'completed' || status === 'expired') return 'done'
  return 'all'
}

export function filterTasks(
  tasks: AutomationTaskView[],
  filter: Filter,
  query: string,
  requested: Record<string, number> = {},
): AutomationTaskView[] {
  const needle = query.trim().toLowerCase()
  return tasks.filter((task) => {
    if (needle !== '') {
      const haystack = `${task.title}\n${task.prompt}\n${task.project}`.toLowerCase()
      if (!haystack.includes(needle)) return false
    }
    if (filter === 'all') return true
    return filterBucket(taskStatusOf(task, requested[task.id] !== undefined)) === filter
  })
}

/** How many tasks each filter would show — the tab's count, from the same
 * predicate the filter itself uses so the two can never disagree. */
export function filterCounts(
  tasks: AutomationTaskView[],
  requested: Record<string, number> = {},
): Record<Filter, number> {
  const counts: Record<Filter, number> = { all: tasks.length, running: 0, done: 0, failed: 0 }
  for (const task of tasks) {
    const bucket = filterBucket(taskStatusOf(task, requested[task.id] !== undefined))
    if (bucket !== 'all') counts[bucket] += 1
  }
  return counts
}

/** taskStatus needs the store's requestedAt; the view recomputes the cheap
 * part (live/queued/server status) so pure callers can share the bucket. */
function taskStatusOf(task: AutomationTaskView, requested = false): TaskStatus {
  if (task.current?.run) return 'running'
  if (task.current?.queued || requested) return 'queued'
  if (task.status === 'paused') return 'paused'
  if (task.status === 'completed') return 'completed'
  if (task.status === 'expired') return 'expired'
  const last = task.lastRun?.status
  if (last === 'failed' || last === 'timeout' || last === 'stopped' || last === 'interrupted') {
    return 'failed'
  }
  return 'ok'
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

/** The catalog key for a derived status. One map shared by the row tag, the
 * profile chip and the detail header, so the same state never gets two words. */
export function statusKey(status: TaskStatus): MessageKey {
  switch (status) {
    case 'running':
      return 'automations.running'
    case 'queued':
      return 'automations.queued'
    case 'failed':
      return 'automations.failed'
    case 'paused':
      return 'automations.paused'
    case 'completed':
      return 'automations.completed'
    case 'expired':
      return 'automations.expired'
    case 'ok':
      return 'automations.ok'
  }
}

/** The tone a status paints with: live success, a failure, a quiet ending. */
export function statusTone(status: TaskStatus): 'live' | 'failed' | 'idle' | 'ok' {
  if (status === 'running' || status === 'queued') return 'live'
  if (status === 'failed') return 'failed'
  if (status === 'paused' || status === 'completed' || status === 'expired') return 'idle'
  return 'ok'
}

// ---- the board -------------------------------------------------------------

/** The urgency group a task reads under. Paused and finished are separated
 * from `upcoming` because neither has a next round to count down to. */
export function taskGroup(status: TaskStatus): TaskGroup {
  if (status === 'running' || status === 'queued') return 'live'
  if (status === 'failed') return 'attention'
  if (status === 'paused') return 'paused'
  if (status === 'completed' || status === 'expired') return 'finished'
  return 'upcoming'
}

const GROUP_ORDER: TaskGroup[] = ['live', 'attention', 'upcoming', 'paused', 'finished']

function groupSort(group: TaskGroup, a: AutomationTaskView, b: AutomationTaskView): number {
  switch (group) {
    case 'live':
      // Running first (oldest run first: the one that has waited longest),
      // then queued rows in request order.
      return (a.current?.run?.startedAt ?? Infinity) - (b.current?.run?.startedAt ?? Infinity)
    case 'attention':
      return (b.lastRun?.startedAt ?? 0) - (a.lastRun?.startedAt ?? 0)
    case 'upcoming':
      return (a.nextDue ?? Infinity) - (b.nextDue ?? Infinity)
    case 'paused':
    case 'finished':
      return b.updated_at - a.updated_at
  }
}

/** Tasks in reading order, grouped. Empty groups are dropped — the board only
 * draws headers for sections that hold something. */
export function groupTasks(
  tasks: AutomationTaskView[],
  statusOf: (task: AutomationTaskView) => TaskStatus,
): Array<{ group: TaskGroup; tasks: AutomationTaskView[] }> {
  const buckets = new Map<TaskGroup, AutomationTaskView[]>()
  for (const task of tasks) {
    const group = taskGroup(statusOf(task))
    const rows = buckets.get(group)
    if (rows === undefined) buckets.set(group, [task])
    else rows.push(task)
  }
  return GROUP_ORDER.flatMap((group) => {
    const rows = buckets.get(group)
    if (rows === undefined || rows.length === 0) return []
    return [{ group, tasks: [...rows].sort((a, b) => groupSort(group, a, b)) }]
  })
}

/** The next round that will actually fire, ignoring paused and finished
 * tasks and the task already running. */
export function nextDueTask(
  tasks: AutomationTaskView[],
  now: number,
): AutomationTaskView | null {
  let best: AutomationTaskView | null = null
  for (const task of tasks) {
    if (task.status === 'paused' || task.status === 'completed' || task.status === 'expired') {
      continue
    }
    if (task.current?.run || task.current?.queued) continue
    const due = task.nextDue
    if (due === null || due <= now) continue
    if (best === null || due < (best.nextDue ?? Infinity)) best = task
  }
  return best
}

/** One marker on the 24-hour rail. `pct` is the horizontal position in
 * percent; a live round sits at the left edge, because it is happening now
 * rather than scheduled. */
export interface RailEntry {
  taskId: string
  title: string
  at: number
  pct: number
  live: boolean
}

export function scheduleRail(
  tasks: AutomationTaskView[],
  now: number,
  span = 86_400,
): RailEntry[] {
  const entries: RailEntry[] = []
  for (const task of tasks) {
    const run = task.current?.run
    if (run) {
      entries.push({ taskId: task.id, title: task.title, at: now, pct: 0, live: true })
      continue
    }
    if (task.status === 'paused' || task.status === 'completed' || task.status === 'expired') {
      continue
    }
    const due = task.nextDue
    if (due === null || due <= now || due > now + span) continue
    entries.push({
      taskId: task.id,
      title: task.title,
      at: due,
      pct: Math.min(100, Math.max(0, ((due - now) / span) * 100)),
      live: false,
    })
  }
  return entries.sort((a, b) => a.at - b.at)
}

/** The upcoming markers the rail spells out under the axis: at most `limit`,
 * live ones first, the rest in firing order. */
export function railLegend(entries: RailEntry[], limit = 4): RailEntry[] {
  return [...entries.filter((entry) => entry.live), ...entries.filter((entry) => !entry.live)]
    .slice(0, limit)
}

// ---- time words ------------------------------------------------------------

function dayStart(epochSeconds: number): number {
  const date = new Date(epochSeconds * 1000)
  date.setHours(0, 0, 0, 0)
  return date.getTime() / 1000
}

function monthDay(epochSeconds: number, locale: 'zh' | 'en'): string {
  const date = new Date(epochSeconds * 1000)
  return locale === 'zh'
    ? `${date.getMonth() + 1}月${date.getDate()}日`
    : `${MONTHS_EN[date.getMonth()]} ${date.getDate()}`
}

/** `今天 09:00` / `明天 09:00` / `12月3日 09:00` — the absolute next slot,
 * said in the reader's calendar rather than an epoch. */
export function dueLabel(
  nextDue: number,
  now: number,
  locale: 'zh' | 'en',
): string {
  const dayGap = Math.round((dayStart(nextDue) - dayStart(now)) / 86_400)
  const time = clockLabel(nextDue)
  const prefix =
    dayGap === 0
      ? locale === 'zh' ? '今天' : 'Today'
      : dayGap === 1
        ? locale === 'zh' ? '明天' : 'Tomorrow'
        : dayGap === -1
          ? locale === 'zh' ? '昨天' : 'Yesterday'
          : monthDay(nextDue, locale)
  return `${prefix} ${time}`
}

/** `还有 3 小时` / `in 3h` — the distance to a future slot, rounded down and
 * never longer than a day count (a weekly task reads "还有 5 天"). */
export function relativeFuture(
  at: number,
  now: number,
  locale: 'zh' | 'en',
): string {
  const seconds = Math.max(0, at - now)
  if (seconds < 60) return locale === 'zh' ? '即将' : 'now'
  if (seconds < 3_600) {
    const minutes = Math.floor(seconds / 60)
    return locale === 'zh' ? `还有 ${minutes} 分钟` : `in ${minutes}m`
  }
  if (seconds < 86_400) {
    const hours = Math.floor(seconds / 3_600)
    return locale === 'zh' ? `还有 ${hours} 小时` : `in ${hours}h`
  }
  const days = Math.floor(seconds / 86_400)
  return locale === 'zh' ? `还有 ${days} 天` : `in ${days}d`
}

/** `刚刚` / `2 小时前` / `12月3日` — a past event said as an age. */
export function relativePast(
  at: number,
  now: number,
  locale: 'zh' | 'en',
): string {
  const seconds = Math.max(0, now - at)
  if (seconds < 60) return locale === 'zh' ? '刚刚' : 'just now'
  if (seconds < 3_600) {
    const minutes = Math.floor(seconds / 60)
    return locale === 'zh' ? `${minutes} 分钟前` : `${minutes}m ago`
  }
  if (seconds < 86_400) {
    const hours = Math.floor(seconds / 3_600)
    return locale === 'zh' ? `${hours} 小时前` : `${hours}h ago`
  }
  const days = Math.floor(seconds / 86_400)
  if (days < 7) return locale === 'zh' ? `${days} 天前` : `${days}d ago`
  return monthDay(at, locale)
}

/** mm:ss under an hour, h:mm:ss above it — a live round's elapsed time. */
export function elapsedClock(startedAt: number, now: number): string {
  const total = Math.max(0, Math.floor(now - startedAt))
  const hours = Math.floor(total / 3_600)
  const minutes = Math.floor((total % 3_600) / 60)
  const seconds = total % 60
  return hours > 0
    ? `${hours}:${TWO_DIGITS(minutes)}:${TWO_DIGITS(seconds)}`
    : `${minutes}:${TWO_DIGITS(seconds)}`
}

/** A finished round's wall time: `1 分 20 秒` / `1m 20s`. */
export function durationText(ms: number | null, locale: 'zh' | 'en'): string {
  if (ms === null || ms < 0) return '—'
  const seconds = Math.round(ms / 1_000)
  if (seconds < 60) return locale === 'zh' ? `${seconds} 秒` : `${seconds}s`
  const minutes = Math.floor(seconds / 60)
  const rest = seconds % 60
  return locale === 'zh'
    ? `${minutes} 分${rest > 0 ? ` ${rest} 秒` : ''}`
    : `${minutes}m${rest > 0 ? ` ${rest}s` : ''}`
}

/** The row's right column: one absolute/state line and one distance line.
 * `tone` drives the marker and the failure note, never a background wash. */
export interface RowTime {
  primary: string
  secondary: string
  tone: 'live' | 'failed' | 'idle'
}

export function rowTime(
  task: AutomationTaskView,
  status: TaskStatus,
  now: number,
  locale: 'zh' | 'en',
): RowTime {
  const live = task.current?.run
  if (live) {
    return {
      primary: locale === 'zh' ? `第 ${live.runNumber} 次` : `Run #${live.runNumber}`,
      secondary: locale === 'zh'
        ? `已运行 ${elapsedClock(live.startedAt, now)}`
        : `${elapsedClock(live.startedAt, now)} elapsed`,
      tone: 'live',
    }
  }
  if (status === 'queued') {
    return {
      primary: locale === 'zh' ? '排队中' : 'Queued',
      secondary: locale === 'zh' ? '等待空位' : 'waiting for a slot',
      tone: 'idle',
    }
  }
  if (status === 'paused') {
    return {
      primary: locale === 'zh' ? '已暂停' : 'Paused',
      secondary: task.lastRun !== null
        ? relativePast(task.lastRun.startedAt, now, locale)
        : '',
      tone: 'idle',
    }
  }
  const lastStatus = task.lastRun?.status
  if (
    status === 'failed' ||
    lastStatus === 'failed' ||
    lastStatus === 'timeout' ||
    lastStatus === 'stopped' ||
    lastStatus === 'interrupted'
  ) {
    const started = task.lastRun?.startedAt ?? now
    const primary =
      lastStatus === 'timeout'
        ? locale === 'zh' ? '上次超时' : 'Last timed out'
        : lastStatus === 'stopped'
          ? locale === 'zh' ? '上次已停止' : 'Last stopped'
          : lastStatus === 'interrupted'
            ? locale === 'zh' ? '上次被中断' : 'Last interrupted'
            : locale === 'zh' ? '上次失败' : 'Last failed'
    return {
      primary,
      secondary: relativePast(started, now, locale),
      tone: lastStatus === 'stopped' ? 'idle' : 'failed',
    }
  }
  if (status === 'completed' || status === 'expired') {
    return {
      primary: locale === 'zh' ? '已完成' : 'Completed',
      secondary: task.lastRun !== null
        ? relativePast(task.lastRun.startedAt, now, locale)
        : '',
      tone: 'idle',
    }
  }
  if (task.nextDue === null) {
    return {
      primary: locale === 'zh' ? '已完成' : 'Completed',
      secondary: '',
      tone: 'idle',
    }
  }
  return {
    primary: dueLabel(task.nextDue, now, locale),
    secondary: relativeFuture(task.nextDue, now, locale),
    tone: 'idle',
  }
}

/** The failure the row should surface below the prompt: the last round's
 * message when it ended badly, else nothing. */
export function failureNote(task: AutomationTaskView, status: TaskStatus): string {
  const last = task.lastRun?.status
  const endedBadly =
    status === 'failed' ||
    last === 'failed' ||
    last === 'timeout' ||
    last === 'stopped' ||
    last === 'interrupted'
  if (!endedBadly) return ''
  return task.lastRun?.error ?? ''
}

/** What the profile's "last round" block says happened: a failure reason, a
 * one-line summary, or the honest absence of both. */
export function lastRunNote(task: AutomationTaskView): {
  kind: 'error' | 'summary' | 'none'
  text: string
} {
  const run = task.lastRun
  if (run === null) return { kind: 'none', text: '' }
  if (run.error !== null && run.error !== '') {
    return { kind: 'error', text: run.error }
  }
  if (run.summary !== null && run.summary !== '') {
    return { kind: 'summary', text: run.summary }
  }
  return { kind: 'none', text: '' }
}
