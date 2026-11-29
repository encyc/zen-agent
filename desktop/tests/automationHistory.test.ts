/** The run history table on the detail page.
 * Run with `node --test tests/automationHistory.test.ts`. */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { historyRows } from '../src/state/automationHistory.ts'
import type { AutomationRunView } from '../src/rpc/types.ts'

const make = (extra: Partial<AutomationRunView> = {}): AutomationRunView => ({
  runId: 'r',
  taskId: 'a_1',
  title: '',
  project: '',
  session: '/s.jsonl',
  runNumber: 1,
  trigger: 'schedule',
  missed: 0,
  anchor: 0,
  startedAt: 100,
  endedAt: 200,
  status: 'done',
  termination: null,
  error: null,
  summary: null,
  cost: 0.5,
  durationMs: 100,
  ...extra,
})

test('the live run is always first and the rest are newest first', () => {
  const live = make({ runId: 'r_live', runNumber: 4, startedAt: 500, endedAt: null, status: 'running' })
  const rows = historyRows(
    [
      make({ runId: 'r_old', runNumber: 1, startedAt: 100 }),
      make({ runId: 'r_new', runNumber: 3, startedAt: 400 }),
      make({ runId: 'r_mid', runNumber: 2, startedAt: 300 }),
    ],
    live,
    'zh',
    600,
  )
  assert.deepEqual(
    rows.map((row) => row.runId),
    ['r_live', 'r_new', 'r_mid', 'r_old'],
  )
  assert.equal(rows[0].live, true)
  assert.equal(rows[1].live, false)
})

test('trigger and status words in both locales', () => {
  const rows = historyRows(
    [
      make({ runId: 'a', trigger: 'schedule', status: 'done' }),
      make({ runId: 'b', trigger: 'catchup', status: 'stopped' }),
      make({ runId: 'c', trigger: 'manual', status: 'timeout' }),
      make({ runId: 'd', trigger: 'schedule', status: 'interrupted' }),
      make({ runId: 'e', trigger: 'schedule', status: 'failed', error: 'boom' }),
    ],
    null,
    'zh',
    600,
  )
  assert.deepEqual(
    rows.map((row) => row.trigger),
    ['计划', '补跑', '手动', '计划', '计划'],
  )
  assert.deepEqual(
    rows.map((row) => row.status),
    ['完成', '已停止', '超时', '已中断', '失败'],
  )
  assert.equal(rows.find((row) => row.runId === 'e')?.error, 'boom')
  const en = historyRows([make({ runId: 'a', trigger: 'catchup', status: 'done' })], null, 'en', 600)
  assert.equal(en[0].trigger, 'catch-up')
  assert.equal(en[0].status, 'done')
})
