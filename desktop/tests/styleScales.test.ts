/** The scale guard: spacing, type and stacking each have a ladder in
 * tokens.css, and a stylesheet must reach for a rung instead of a number. The
 * three ladders encode the inventory the renderer already used, so an off-ladder
 * value is not "wrong" so much as a new decision taken in the dark — which is
 * how 1,019 raw spacing lengths, 93 raw font sizes and 23 raw z-index values
 * accumulated in the first place. */

import assert from 'node:assert/strict'
import { test } from 'node:test'
// @ts-expect-error -- plain-node guard script, no type declarations
import { CONCERNS, scanScalesCss } from '../../scripts/check-style-scales.mjs'

const file = 'desktop/src/ui/a.module.css'

test('a raw spacing length is reported, a token is not', () => {
  const css = ['.a {', '  padding: 12px 0;', '  margin: var(--ds-space-8);', '}'].join('\n')
  const { violations } = scanScalesCss(css, { file })
  assert.deepEqual(
    violations.map((entry) => [entry.line, entry.concern, entry.value]),
    [[2, 'spacing', '12px 0']],
  )
})

test('zero, auto, percentages and keyword values are not lengths', () => {
  const css = [
    '.a {',
    '  padding: 0;',
    '  margin: 0 auto;',
    '  gap: 50%;',
    '  padding-inline: 0 0;',
    '}',
  ].join('\n')
  assert.deepEqual(scanScalesCss(css, { file }).violations, [])
})

test('a px literal inside a token fallback is only the fallback', () => {
  const css = '.a { padding: calc(var(--composer-dock-height, 168px) + var(--ds-space-16)); }'
  assert.deepEqual(scanScalesCss(css, { file }).violations, [])
})

test('a raw font size is reported, a rung is not', () => {
  const css = ['.a {', '  font-size: 12px;', '}', '.b {', '  font-size: var(--ds-font-12);', '}'].join('\n')
  const { violations } = scanScalesCss(css, { file })
  assert.deepEqual(
    violations.map((entry) => [entry.concern, entry.value]),
    [['type', '12px']],
  )
})

test('a unitless line-height is the target, a px one is the drift', () => {
  const css = [
    '.a {',
    '  line-height: 1.45;',
    '}',
    '.b {',
    '  line-height: 18px;',
    '}',
    '.c {',
    '  line-height: var(--ds-leading-text);',
    '}',
  ].join('\n')
  const { violations } = scanScalesCss(css, { file })
  assert.deepEqual(
    violations.map((entry) => [entry.concern, entry.value]),
    [['leading', '18px']],
  )
})

test('a raw z-index is reported, a role is not', () => {
  const css = [
    '.a {',
    '  z-index: 30;',
    '}',
    '.b {',
    '  z-index: var(--ds-z-menu);',
    '}',
    '.c {',
    '  z-index: auto;',
    '}',
  ].join('\n')
  const { violations } = scanScalesCss(css, { file })
  assert.deepEqual(
    violations.map((entry) => [entry.concern, entry.value]),
    [['layer', '30']],
  )
})

test('a baseline entry suppresses one known value and reports itself', () => {
  const css = '.a { font-size: 8px; }'
  const baseline = [{ file, line: 1, concern: 'type', value: '8px', reason: 'pictogram geometry' }]
  const result = scanScalesCss(css, { file, baseline })
  assert.deepEqual(result.violations, [])
  assert.deepEqual(result.skipped.map((entry) => entry.reason), ['pictogram geometry'])
  assert.deepEqual(result.stale, [])
})

test('a baseline entry that no longer matches is stale, not silently dropped', () => {
  const baseline = [{ file, line: 1, concern: 'type', value: '9px', reason: 'gone' }]
  const result = scanScalesCss('.a { font-size: 10px; }', { file, baseline })
  assert.equal(result.stale.length, 1)
})

test('the palette files own the ladders and are exempt', () => {
  for (const name of ['desktop/src/styles/tokens.css', 'desktop/src/styles/themes.css']) {
    assert.deepEqual(scanScalesCss('.a { padding: 12px; }', { file: name }).violations, [])
  }
})

test('every concern names the ladder it points at', () => {
  assert.deepEqual(
    CONCERNS.map((concern) => concern.name),
    ['spacing', 'type', 'leading', 'layer'],
  )
})
