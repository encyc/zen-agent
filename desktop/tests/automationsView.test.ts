/** Pure view logic for the automations board (no DOM, no stores).
 * Run with `node --test tests/automationsView.test.ts`. */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  clockLabel,
  dueLabel,
  durationText,
  elapsedClock,
  failureNote,
  filterCounts,
  filterTasks,
  groupTasks,
  lastRunNote,
  nextDueTask,
  railLegend,
  relativeFuture,
  relativePast,
  rowTime,
  scheduleRail,
  scheduleText,
  schedulerActionsEnabled,
  taskGroup,
  tzLabel,
} from '../src/state/automationsView.ts'
import type { AutomationRunView, AutomationTaskView } from '../src/rpc/types.ts'

const RUN_ROW: AutomationRunView = {
  runId: 'r',
  taskId: 'a_1',
  title: '',
  project: '',
  session: '',
  runNumber: 1,
  trigger: 'schedule',
  missed: 0,
  anchor: 0,
  startedAt: 1,
  endedAt: 2,
  status: 'done',
  termination: null,
  error: null,
  summary: null,
  cost: 0,
  durationMs: null,
}

const make = (extra: Partial<AutomationTaskView> = {}): AutomationTaskView => ({
  id: 'a_1',
  title: '日报',
  prompt: '跑取数脚本找异常',
  project: '/repo',
  schedule: { kind: 'daily', at: '09:00' },
  status: 'active',
  permission: 'auto',
  model: null,
  thinking: null,
  timeout_minutes: 30,
  max_runs: null,
  keep_runs: 20,
  run_count: 1,
  anchor_at: 100,
  created_at: 90,
  updated_at: 95,
  nextDue: 1500,
  lastRun: null,
  current: null,
  ...extra,
})

/** A local date, so the labels below are timezone-independent. */
const at = (month: number, day: number, hour: number, minute = 0): number =>
  new Date(2026, month - 1, day, hour, minute, 0, 0).getTime() / 1_000

test('filters: running, done, failed, counts and the search box', () => {
  const running = make({ id: 'a_run', title: '在跑', current: { run: null, queued: true, reason: '' } })
  const done = make({ id: 'a_done', title: '完成的', status: 'completed', nextDue: null, lastRun: RUN_ROW })
  const activeWithGoodRun = make({ id: 'a_ok', title: '刚跑好的', lastRun: RUN_ROW })
  const failed = make({
    id: 'a_fail',
    title: '失败的',
    prompt: 'watch econnrefused',
    lastRun: { ...RUN_ROW, status: 'failed', error: '炸了' },
  })
  const idle = make({ id: 'a_idle', title: '平常的', prompt: '巡检磁盘' })
  const tasks = [running, done, failed, idle, activeWithGoodRun]
  assert.deepEqual(filterTasks(tasks, 'running', '').map((t) => t.id), ['a_run'])
  assert.deepEqual(filterTasks(tasks, 'done', '').map((t) => t.id), ['a_done'])
  // A successful last round does not make an active task "done".
  assert.deepEqual(filterTasks(tasks, 'done', '').map((t) => t.id).includes('a_ok'), false)
  assert.deepEqual(filterTasks(tasks, 'failed', '').map((t) => t.id), ['a_fail'])
  assert.deepEqual(filterTasks(tasks, 'all', '磁盘').map((t) => t.id), ['a_idle'])
  assert.deepEqual(filterTasks(tasks, 'all', 'ECONNREFUSED').map((t) => t.id), ['a_fail'])
  // The project path is searchable too: people remember where a task lives.
  assert.deepEqual(filterTasks(tasks, 'all', '/repo').length, 5)
  assert.deepEqual(filterCounts(tasks), { all: 5, running: 1, done: 1, failed: 1 })
  // The optimistic "run now" marker counts as running until the server answers.
  assert.deepEqual(filterCounts(tasks, { a_idle: 1 }), { all: 5, running: 2, done: 1, failed: 1 })
})

test('taskGroup puts live, attention, upcoming, paused and finished in that order', () => {
  assert.equal(taskGroup('ok'), 'upcoming')
  assert.equal(taskGroup('running'), 'live')
  assert.equal(taskGroup('queued'), 'live')
  assert.equal(taskGroup('failed'), 'attention')
  assert.equal(taskGroup('paused'), 'paused')
  assert.equal(taskGroup('completed'), 'finished')
  assert.equal(taskGroup('expired'), 'finished')
})

test('groupTasks orders within a group and drops empty groups', () => {
  const liveOld = make({
    id: 'live-old',
    current: { run: { ...RUN_ROW, runNumber: 2, startedAt: 100, endedAt: null, status: 'running' }, queued: false, reason: '' },
  })
  const liveNew = make({
    id: 'live-new',
    current: { run: { ...RUN_ROW, runNumber: 3, startedAt: 200, endedAt: null, status: 'running' }, queued: false, reason: '' },
  })
  const soon = make({ id: 'soon', nextDue: at(12, 1, 9) })
  const later = make({ id: 'later', nextDue: at(12, 2, 9) })
  const paused = make({ id: 'paused', status: 'paused', updated_at: 10 })
  const finished = make({ id: 'finished', status: 'completed', updated_at: 20, nextDue: null })
  const failed = make({
    id: 'failed',
    lastRun: { ...RUN_ROW, status: 'failed', startedAt: at(11, 30, 10), error: 'x' },
  })
  const statusOf = (task: AutomationTaskView) =>
    task.current?.run
      ? 'running' as const
      : task.status === 'paused'
        ? 'paused' as const
        : task.status === 'completed'
          ? 'completed' as const
          : task.lastRun?.status === 'failed'
            ? 'failed' as const
            : 'ok' as const
  const groups = groupTasks([finished, soon, paused, failed, later, liveNew, liveOld], statusOf)
  assert.deepEqual(
    groups.map((entry) => [entry.group, entry.tasks.map((task) => task.id)]),
    [
      ['live', ['live-old', 'live-new']],
      ['attention', ['failed']],
      ['upcoming', ['soon', 'later']],
      ['paused', ['paused']],
      ['finished', ['finished']],
    ],
  )
})

test('rowTime: live, queued, failed, paused, completed and a countdown', () => {
  const now = at(11, 30, 10, 0)
  const live = rowTime(
    make({
      current: {
        run: { ...RUN_ROW, runNumber: 3, startedAt: now - 192, endedAt: null, status: 'running' },
        queued: false,
        reason: '',
      },
    }),
    'running',
    now,
    'zh',
  )
  assert.deepEqual(live, { primary: '第 3 次', secondary: '已运行 3:12', tone: 'live' })
  assert.deepEqual(
    rowTime(
      make({
        current: {
          run: { ...RUN_ROW, runNumber: 3, startedAt: now - 192, endedAt: null, status: 'running' },
          queued: false,
          reason: '',
        },
      }),
      'running',
      now,
      'en',
    ),
    { primary: 'Run #3', secondary: '3:12 elapsed', tone: 'live' },
  )
  assert.equal(rowTime(make({ current: { run: null, queued: true, reason: '' } }), 'queued', now, 'en').primary, 'Queued')
  const failed = rowTime(
    make({ lastRun: { ...RUN_ROW, status: 'failed', startedAt: now - 7_200, error: 'x' } }),
    'failed',
    now,
    'zh',
  )
  assert.equal(failed.primary, '上次失败')
  assert.equal(failed.secondary, '2 小时前')
  assert.equal(failed.tone, 'failed')
  const timedOut = rowTime(
    make({ lastRun: { ...RUN_ROW, status: 'timeout', error: 'took too long' } }),
    'failed',
    now,
    'zh',
  )
  assert.equal(timedOut.primary, '上次超时')
  assert.equal(timedOut.tone, 'failed')
  const stopped = rowTime(
    make({ lastRun: { ...RUN_ROW, status: 'stopped' } }),
    'failed',
    now,
    'en',
  )
  assert.equal(stopped.primary, 'Last stopped')
  assert.equal(stopped.tone, 'idle')
  assert.equal(rowTime(make({ status: 'paused' }), 'paused', now, 'en').primary, 'Paused')
  // A paused task stays paused in its time column; a failed last round is the
  // note below the prompt, not the state word.
  const pausedAfterFailure = make({
    status: 'paused',
    lastRun: { ...RUN_ROW, status: 'failed', error: 'boom' },
  })
  assert.equal(rowTime(pausedAfterFailure, 'paused', now, 'zh').primary, '已暂停')
  assert.equal(failureNote(pausedAfterFailure, 'paused'), 'boom')
  assert.equal(rowTime(make({ status: 'completed', nextDue: null }), 'completed', now, 'en').primary, 'Completed')
  const upcoming = rowTime(make({ nextDue: at(11, 30, 14) }), 'ok', now, 'zh')
  assert.equal(upcoming.primary, '今天 14:00')
  assert.equal(upcoming.secondary, '还有 4 小时')
  assert.equal(upcoming.tone, 'idle')
})

test('dueLabel says today, tomorrow, yesterday, then the calendar date', () => {
  const now = at(11, 30, 10)
  assert.equal(dueLabel(at(11, 30, 14), now, 'zh'), '今天 14:00')
  assert.equal(dueLabel(at(11, 30, 14), now, 'en'), 'Today 14:00')
  assert.equal(dueLabel(at(12, 1, 9), now, 'zh'), '明天 09:00')
  assert.equal(dueLabel(at(12, 1, 9), now, 'en'), 'Tomorrow 09:00')
  assert.equal(dueLabel(at(11, 29, 9), now, 'zh'), '昨天 09:00')
  assert.equal(dueLabel(at(12, 3, 9), now, 'zh'), '12月3日 09:00')
  assert.equal(dueLabel(at(12, 3, 9), now, 'en'), 'Dec 3 09:00')
})

test('relativeFuture and relativePast round to a readable unit', () => {
  const now = at(11, 30, 10)
  assert.equal(relativeFuture(now + 30, now, 'zh'), '即将')
  assert.equal(relativeFuture(now + 90, now, 'en'), 'in 1m')
  assert.equal(relativeFuture(now + 3_600 * 3, now, 'zh'), '还有 3 小时')
  assert.equal(relativeFuture(now + 86_400 * 2, now, 'en'), 'in 2d')
  assert.equal(relativePast(now - 30, now, 'en'), 'just now')
  assert.equal(relativePast(now - 300, now, 'zh'), '5 分钟前')
  assert.equal(relativePast(now - 3_600 * 2, now, 'en'), '2h ago')
  assert.equal(relativePast(now - 86_400 * 3, now, 'zh'), '3 天前')
  // Older than a week falls back to the calendar date, never a huge day count.
  assert.equal(relativePast(at(11, 10, 9), now, 'zh'), '11月10日')
})

test('elapsedClock and durationText keep one shape per span', () => {
  assert.equal(elapsedClock(100, 292), '3:12')
  assert.equal(elapsedClock(0, 3_723), '1:02:03')
  assert.equal(elapsedClock(100, 90), '0:00')
  assert.equal(durationText(1_000, 'zh'), '1 秒')
  assert.equal(durationText(80_000, 'en'), '1m 20s')
  assert.equal(durationText(60_000, 'zh'), '1 分')
  assert.equal(durationText(null, 'zh'), '—')
})

test('nextDueTask skips paused, finished and live tasks', () => {
  const now = at(11, 30, 10)
  const live = make({
    id: 'live',
    current: { run: { ...RUN_ROW, startedAt: now - 10, endedAt: null, status: 'running' }, queued: false, reason: '' },
    nextDue: now + 10,
  })
  const paused = make({ id: 'paused', status: 'paused', nextDue: now + 20 })
  const queued = make({
    id: 'queued',
    current: { run: null, queued: true, reason: '' },
    nextDue: now + 30,
  })
  const later = make({ id: 'later', nextDue: now + 600 })
  const sooner = make({ id: 'sooner', nextDue: now + 60 })
  const done = make({ id: 'done', status: 'completed', nextDue: null })
  assert.equal(nextDueTask([live, paused, queued, later, sooner, done], now)?.id, 'sooner')
  assert.equal(nextDueTask([live, paused, queued, done], now), null)
})

test('scheduleRail positions markers, keeps live at now, and respects the span', () => {
  const now = at(11, 30, 10)
  const live = make({
    id: 'live',
    title: '在跑',
    current: { run: { ...RUN_ROW, startedAt: now - 10, endedAt: null, status: 'running' }, queued: false, reason: '' },
  })
  const inSix = make({ id: 'six', title: '六小时后', nextDue: now + 21_600 })
  const tomorrow = make({ id: 'tomorrow', title: '明天', nextDue: now + 86_400 })
  const beyond = make({ id: 'beyond', title: '超出', nextDue: now + 86_401 })
  const paused = make({ id: 'paused', title: '暂停', status: 'paused', nextDue: now + 1_000 })
  const entries = scheduleRail([live, tomorrow, inSix, beyond, paused], now)
  assert.deepEqual(entries.map((entry) => entry.taskId), ['live', 'six', 'tomorrow'])
  assert.equal(entries[0]?.live, true)
  assert.equal(entries[0]?.pct, 0)
  assert.equal(entries[1]?.pct, 25)
  assert.equal(entries[2]?.pct, 100)
  assert.deepEqual(railLegend(entries, 2).map((entry) => entry.taskId), ['live', 'six'])
  assert.deepEqual(railLegend(entries, 10).map((entry) => entry.taskId), ['live', 'six', 'tomorrow'])
})

test('failureNote and lastRunNote surface the reason, not a mood', () => {
  const failed = make({ lastRun: { ...RUN_ROW, status: 'failed', error: 'npm audit timeout' } })
  assert.equal(failureNote(failed, 'failed'), 'npm audit timeout')
  assert.equal(failureNote(make(), 'ok'), '')
  assert.deepEqual(lastRunNote(failed), { kind: 'error', text: 'npm audit timeout' })
  assert.deepEqual(
    lastRunNote(make({ lastRun: { ...RUN_ROW, summary: '没有异常。' } })),
    { kind: 'summary', text: '没有异常。' },
  )
  assert.deepEqual(lastRunNote(make()), { kind: 'none', text: '' })
})

test('clockLabel pads to a wall clock', () => {
  assert.equal(clockLabel(at(11, 30, 9, 5)), '09:05')
  assert.equal(clockLabel(at(11, 30, 23, 59)), '23:59')
})

test('schedulerActionsEnabled is false when another instance schedules', () => {
  assert.equal(schedulerActionsEnabled(true), true)
  assert.equal(schedulerActionsEnabled(false), false)
})

test('scheduleText in both locales', () => {
  assert.equal(scheduleText({ kind: 'daily', at: '09:00' }, 'zh'), '每天 09:00')
  assert.equal(scheduleText({ kind: 'daily', at: '09:00' }, 'en'), 'daily at 09:00')
  assert.equal(scheduleText({ kind: 'interval', every: 5, unit: 'minute' }, 'zh'), '每 5 分钟')
  assert.equal(scheduleText({ kind: 'interval', every: 2, unit: 'hour', at_minute: 30 }, 'en'), 'every 2h at :30')
  assert.equal(scheduleText({ kind: 'weekly', days: [1, 5], at: '09:00' }, 'zh'), '每周 一,五 09:00')
  assert.equal(scheduleText({ kind: 'monthly', day: 1, at: '10:00' }, 'en'), 'monthly on day 1 at 10:00')
  assert.equal(scheduleText({ kind: 'once', on: '2026-12-01 09:00' }, 'zh'), '一次 2026-12-01 09:00')
  assert.equal(scheduleText({ kind: 'cron', expr: '0 9 * * 1-5' }, 'en'), 'cron 0 9 * * 1-5')
})

test('tzLabel', () => {
  assert.equal(tzLabel(480), 'GMT+8')
  assert.equal(tzLabel(-300), 'GMT-5')
  assert.equal(tzLabel(0), 'GMT+0')
})
