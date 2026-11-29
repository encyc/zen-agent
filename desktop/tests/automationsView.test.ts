/** Pure view logic for the automations page (no DOM, no stores).
 * Run with `node --test tests/automationsView.test.ts`. */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  cardLine,
  filterTasks,
  scheduleText,
  schedulerActionsEnabled,
  tzLabel,
} from '../src/state/automationsView.ts'
import type { AutomationTaskView } from '../src/rpc/types.ts'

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

test('filters: running, done, failed and the search box', () => {
  const running = make({ id: 'a_run', title: '在跑', current: { run: null, queued: true, reason: '' } })
  const done = make({
    id: 'a_done',
    title: '完成的',
    status: 'completed',
    nextDue: null,
    lastRun: { runId: 'r', taskId: 'a_done', title: '', project: '', session: '', runNumber: 1, trigger: 'schedule', missed: 0, anchor: 0, startedAt: 1, endedAt: 2, status: 'done', termination: null, error: null, summary: null, cost: 0, durationMs: null },
  })
  const failed = make({
    id: 'a_fail',
    title: '失败的',
    prompt: 'watch econnrefused',
    lastRun: { runId: 'r', taskId: 'a_fail', title: '', project: '', session: '', runNumber: 1, trigger: 'schedule', missed: 0, anchor: 0, startedAt: 1, endedAt: 2, status: 'failed', termination: null, error: '炸了', summary: null, cost: 0, durationMs: null },
  })
  const idle = make({ id: 'a_idle', title: '平常的', prompt: '巡检磁盘' })
  const tasks = [running, done, failed, idle]
  assert.deepEqual(filterTasks(tasks, 'running', '', 1000).map((t) => t.id), ['a_run'])
  assert.deepEqual(filterTasks(tasks, 'done', '', 1000).map((t) => t.id), ['a_done'])
  assert.deepEqual(filterTasks(tasks, 'failed', '', 1000).map((t) => t.id), ['a_fail'])
  assert.deepEqual(filterTasks(tasks, 'all', '磁盘', 1000).map((t) => t.id), ['a_idle'])
  assert.deepEqual(filterTasks(tasks, 'all', 'ECONNREFUSED', 1000).map((t) => t.id), ['a_fail'])
  assert.equal(filterTasks(tasks, 'all', '', 1000).length, 4)
})

test('cardLine: a live run shows the elapsed time and a view action', () => {
  const task = make({
    current: {
      run: { runId: 'r1', taskId: 'a_1', title: '', project: '', session: '/s.jsonl', runNumber: 3, trigger: 'schedule', missed: 0, anchor: 0, startedAt: 1000, endedAt: null, status: 'running', termination: null, error: null, summary: null, cost: 0, durationMs: null },
      queued: false,
      reason: '',
    },
  })
  const line = cardLine(task, 'running', 1005, 'zh')
  assert.equal(line.mark, 'running')
  assert.ok(line.text.includes('3'))
  assert.ok(line.text.includes('5'))
  assert.equal(line.view, true)
})

test('cardLine: a null nextDue on a completed task reads 已完成, never an invalid date', () => {
  const task = make({ status: 'completed', nextDue: null })
  const line = cardLine(task, 'completed', 1000, 'zh')
  assert.ok(line.text.includes('已完成'))
  assert.ok(!line.text.toLowerCase().includes('invalid'))
})

test('cardLine: a failed run shows the reason on the card', () => {
  const task = make({
    lastRun: { runId: 'r', taskId: 'a_1', title: '', project: '', session: '', runNumber: 1, trigger: 'schedule', missed: 0, anchor: 0, startedAt: 1, endedAt: 2, status: 'failed', termination: null, error: 'connect ECONNREFUSED', summary: null, cost: 0, durationMs: null },
  })
  const line = cardLine(task, 'failed', 1000, 'zh')
  assert.equal(line.mark, 'failed')
  assert.ok(line.text.includes('ECONNREFUSED'))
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
