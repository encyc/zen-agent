/** The composer's automation run bar: replaces the send button while the
 * open session has a live round.
 * Run with `node --test tests/automationRunBar.test.ts`. */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { runBarState } from '../src/state/automationRunBar.ts'
import type { AutomationTaskView } from '../src/rpc/types.ts'

const make = (extra: Partial<AutomationTaskView> = {}): AutomationTaskView => ({
  id: 'a_1',
  title: '日报',
  prompt: '',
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
  anchor_at: 0,
  created_at: 0,
  updated_at: 0,
  nextDue: null,
  lastRun: null,
  current: null,
  ...extra,
})

const live = (session: string, startedAt: number) => ({
  run: {
    runId: 'r1', taskId: 'a_1', title: '日报', project: '/repo', session, runNumber: 3,
    trigger: 'schedule', missed: 0, anchor: 0, startedAt, endedAt: null,
    status: 'running', termination: null, error: null, summary: null, cost: 0, durationMs: null,
  },
  queued: false,
  reason: '',
})

test('runBarState is null unless the open session has a live run', () => {
  const tasks = [
    make({ current: live('/repo/other.jsonl', 900) }),
    make({ id: 'a_2', title: '闲' }),
  ]
  assert.equal(runBarState(tasks, '/repo/mine.jsonl', 1000), null)
  const onScreen = [make({ current: live('/repo/mine.jsonl', 900) })]
  const state = runBarState(onScreen, '/repo/mine.jsonl', 1000)
  assert.notEqual(state, null)
  assert.equal(state?.title, '日报')
  assert.equal(state?.runNumber, 3)
})

test('runBarState reports the elapsed seconds from startedAt', () => {
  const tasks = [make({ current: live('/repo/mine.jsonl', 900) })]
  const state = runBarState(tasks, '/repo/mine.jsonl', 1045)
  assert.equal(state?.elapsedS, 145)
})
