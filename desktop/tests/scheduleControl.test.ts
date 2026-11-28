/** The schedule form's pure control logic: round-trips between the wire
 * shape and the six input kinds. Run with
 * `node --test tests/scheduleControl.test.ts`. */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  controlFromSchedule,
  emptyControl,
  scheduleFromControl,
  weekdayLabel,
} from '../src/state/scheduleControl.ts'

test('controlFromSchedule and scheduleFromControl round-trip all six kinds', () => {
  const cases: Array<Record<string, unknown>> = [
    { kind: 'interval', every: 5, unit: 'minute', at_minute: 0 },
    { kind: 'interval', every: 2, unit: 'hour', at_minute: 30 },
    { kind: 'daily', at: '09:00' },
    { kind: 'weekly', days: [1, 3, 5], at: '08:30' },
    { kind: 'monthly', day: 15, at: '10:00' },
    { kind: 'monthly', day: 'last', at: '22:00' },
    { kind: 'once', on: '2026-12-01 09:00' },
    { kind: 'cron', expr: '0 9 * * 1-5' },
  ]
  for (const schedule of cases) {
    const control = controlFromSchedule(schedule)
    assert.equal(control.kind, schedule.kind, String(schedule.kind))
    const back = scheduleFromControl(control)
    assert.deepEqual(back, schedule, JSON.stringify(schedule))
  }
})

test('scheduleFromControl returns null until the required fields are filled', () => {
  assert.equal(scheduleFromControl({ ...emptyControl(), at: '' }), null)
  assert.equal(scheduleFromControl({ ...emptyControl(), kind: 'interval', every: '' }), null)
  assert.equal(
    scheduleFromControl({ ...emptyControl(), kind: 'weekly', days: [], at: '09:00' }),
    null,
  )
  assert.equal(
    scheduleFromControl({ ...emptyControl(), kind: 'once', on: '2026-12-01' }),
    null,
  )
  assert.equal(scheduleFromControl({ ...emptyControl(), kind: 'cron', expr: '' }), null)
  // A half-typed daily time is null too.
  assert.equal(scheduleFromControl({ ...emptyControl(), at: '9:' }), null)
})

test('weekdayLabel', () => {
  assert.equal(weekdayLabel(1, 'zh'), '一')
  assert.equal(weekdayLabel(7, 'zh'), '日')
  assert.equal(weekdayLabel(1, 'en'), 'Mon')
  assert.equal(weekdayLabel(7, 'en'), 'Sun')
})
