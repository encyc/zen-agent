/** Code-point clipping: a preview budget must never split a surrogate pair,
 * because an orphan half renders as `◆` (the reason a `bash` card once showed
 * `=== ◆◆ ping.pe`). Run with `node --test tests/clipText.test.ts`. */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { clip, clipTail, textLength } from '../src/shared/text.ts'

/** A string is well formed when every surrogate is paired. */
function wellFormed(text: string): boolean {
  return !/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(text)
}

test('a budget landing inside a surrogate pair keeps the character whole', () => {
  // Four code points; a 3-unit cut would keep 👍👍 plus half of the third.
  const text = '👍👍👍👍'
  assert.equal(clip(text, 3), '👍👍…')
  assert.equal(textLength(clip(text, 3)), 3) // budget is code points, marker included
  assert.ok(wellFormed(clip(text, 3)))
})

test('short text passes through untouched, exactly at the budget too', () => {
  assert.equal(clip('abc', 5), 'abc')
  assert.equal(clip('abcde', 5), 'abcde')
  assert.equal(clip('', 5), '')
})

test('the ellipsis is charged against the same budget', () => {
  const clipped = clip('x'.repeat(200), 96)
  assert.equal(textLength(clipped), 96)
  assert.ok(clipped.endsWith('…'))
  assert.equal(clip('x'.repeat(200), 10, '...').length, 10)
})

test('an empty ellipsis clips silently, without a stray separator', () => {
  assert.equal(clip('abcdef', 3, ''), 'abc')
  assert.equal(clip('👍👍👍👍', 2, ''), '👍👍')
})

test('CJK text is clipped on a character boundary', () => {
  // BMP CJK is 1 UTF-16 unit each, so the arithmetic is exercised by the
  // budget, not by surrogates: 4 units of budget leave 3 characters + marker.
  assert.equal(clip('默认网关路由器', 4), '默认网…')
  assert.equal(clip('默认网关路由器', 5), '默认网关…')
  assert.equal(textLength('默认网关'), 4)
})

test('the tail keeps the newest characters and still lands on a boundary', () => {
  assert.equal(clipTail('abcdef', 3), 'def')
  assert.equal(clipTail('ab👍👍', 2), '👍👍')
  assert.equal(clipTail('short', 10), 'short')
  assert.ok(wellFormed(clipTail('x👍👍', 3)))
})

test('a limit of zero yields just the marker', () => {
  assert.equal(clip('abc', 0), '…')
  assert.equal(clip('abc', 0, ''), '')
})
