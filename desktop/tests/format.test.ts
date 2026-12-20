import assert from 'node:assert/strict'
import { test } from 'node:test'
import { formatAgeCompact, formatCompactTokens } from '../src/ui/format.ts'

const NOW = Date.UTC(2026, 5, 15, 12, 0, 0)
const ago = (seconds: number) => Math.round(NOW / 1000) - seconds

test('the compact age never carries "ago", and stays short in both locales', () => {
  assert.equal(formatAgeCompact(ago(20), 'en', NOW), 'now')
  assert.equal(formatAgeCompact(ago(5 * 60), 'en', NOW), '5m')
  assert.equal(formatAgeCompact(ago(3 * 3600), 'en', NOW), '3h')
  assert.equal(formatAgeCompact(ago(2 * 86400), 'en', NOW), '2d')
  assert.equal(formatAgeCompact(ago(20), 'zh', NOW), '刚刚')
  assert.equal(formatAgeCompact(ago(5 * 60), 'zh', NOW), '5 分钟')
  assert.equal(formatAgeCompact(ago(3 * 3600), 'zh', NOW), '3 小时')
  assert.equal(formatAgeCompact(ago(2 * 86400), 'zh', NOW), '2 天')
})

test('a stamp within its first minute reads as now, never as zero', () => {
  assert.equal(formatAgeCompact(ago(1), 'en', NOW), 'now')
  assert.equal(formatAgeCompact(ago(61), 'en', NOW), '1m')
})

test('past a month the compact age becomes a short date', () => {
  // 2026-05-01 12:00 UTC is 44 days before NOW.
  const stamp = Math.round(Date.UTC(2026, 4, 1, 12, 0, 0) / 1000)
  assert.equal(formatAgeCompact(stamp, 'en', NOW), 'May 1')
  assert.match(formatAgeCompact(stamp, 'zh', NOW) as string, /^5\/1$/)
})

test('an unknown or future stamp is empty or clamps to now', () => {
  assert.equal(formatAgeCompact(undefined, 'en', NOW), '')
  assert.equal(formatAgeCompact(0, 'en', NOW), '')
  assert.equal(formatAgeCompact(ago(-5), 'en', NOW), 'now')
})

test('compact token counts promote instead of printing 1000K', () => {
  assert.equal(formatCompactTokens(999), '999')
  assert.equal(formatCompactTokens(12_300), '12.3K')
  assert.equal(formatCompactTokens(999_999), '1M')
})
