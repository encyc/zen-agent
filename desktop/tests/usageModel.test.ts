import assert from 'node:assert/strict'
import test from 'node:test'
import {
  aggregateModelBreakdown,
  buildHeatmapGrid,
  buildTrendSeries,
  formatCompactTokens,
  weekdayOf,
} from '../src/ui/pages/usageModel.ts'

test('weekdayOf maps an ISO date to 0=Sunday..6=Saturday', () => {
  assert.equal(weekdayOf('2026-12-06'), 0) // Sunday
  assert.equal(weekdayOf('2026-12-07'), 1) // Monday
  assert.equal(weekdayOf('2026-12-09'), 3) // Wednesday
  assert.equal(weekdayOf('2026-12-12'), 6) // Saturday
})

test('formatCompactTokens formats zh and en scales cleanly', () => {
  assert.equal(formatCompactTokens(0, 'zh'), '0')
  assert.equal(formatCompactTokens(12_500, 'zh'), '1.3 万')
  assert.equal(formatCompactTokens(6_410_000_000, 'zh'), '64.1 亿')
  assert.equal(formatCompactTokens(1_500_000, 'en'), '1.5M')
})

test('buildTrendSeries zero-fills missing days and groups overflow models into Other', () => {
  const rows = [
    { date: '2026-12-07', model: 'm1', input: 100, output: 0, cache_read: 0, cache_write: 0, total: 100, calls: 1 },
    { date: '2026-12-07', model: 'm2', input: 80, output: 0, cache_read: 0, cache_write: 0, total: 80, calls: 1 },
    { date: '2026-12-07', model: 'm3', input: 20, output: 0, cache_read: 0, cache_write: 0, total: 20, calls: 1 },
  ]
  const trend = buildTrendSeries(rows, 7, '2026-12-08', 2)
  assert.equal(trend.dates.length, 7)
  assert.equal(trend.dates[0], '2026-12-02')
  assert.equal(trend.dates[6], '2026-12-08')
  assert.deepEqual(trend.series.map((s) => s.model), ['m1', 'm2', 'Other'])
  assert.equal(trend.series[0].values[5], 100)
  assert.equal(trend.series[0].values[6], 0)
})

test('buildHeatmapGrid computes weekly and cumulative levels without crashing on empty input', () => {
  const empty = buildHeatmapGrid([], 'daily')
  assert.equal(empty.weeks.length, 0)
  const activity = [
    { date: '2026-12-01', tokens: 0, calls: 0 },
    { date: '2026-12-02', tokens: 100, calls: 1 },
    { date: '2026-12-03', tokens: 400, calls: 2 },
  ]
  const cum = buildHeatmapGrid(activity, 'cumulative')
  const cells = cum.weeks.flat().filter((c) => c.date !== '')
  assert.equal(cells[cells.length - 1].displayValue, 500)
})

test('buildHeatmapGrid weekly mode shares the week total across its cells', () => {
  const activity = [
    { date: '2026-12-01', tokens: 0, calls: 0 },
    { date: '2026-12-02', tokens: 100, calls: 1 },
    { date: '2026-12-03', tokens: 400, calls: 2 },
  ]
  const weekly = buildHeatmapGrid(activity, 'weekly')
  const weekCells = weekly.weeks.flat().filter((c) => c.date !== '')
  assert.equal(weekCells.length, 3)
  assert.ok(weekCells.every((c) => c.displayValue === 500))
  assert.ok(weekCells.every((c) => c.level >= 1))
})

test('aggregateModelBreakdown filters by window and sorts descending', () => {
  const rows = [
    { date: '2026-11-20', model: 'old', input: 999, output: 0, cache_read: 0, cache_write: 0, total: 999, calls: 1 },
    { date: '2026-12-06', model: 'a', input: 100, output: 50, cache_read: 10, cache_write: 0, total: 160, calls: 2 },
    { date: '2026-12-08', model: 'b', input: 300, output: 0, cache_read: 0, cache_write: 0, total: 300, calls: 1 },
  ]
  const breakdown = aggregateModelBreakdown(rows, 7, '2026-12-08')
  assert.deepEqual(breakdown.map((r) => r.model), ['b', 'a'])
  assert.equal(breakdown[0].share, 300 / 460)
})
