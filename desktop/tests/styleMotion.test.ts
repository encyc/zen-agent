/** The motion guard's matcher: a raw duration or a bare easing in a component
 * stylesheet is reported, token-driven declarations pass, and a looping
 * animation may keep its timing keyword while its duration must still be a
 * token. Three budgets ride along: a transition animates only what the
 * compositor can move; a spring settles only geometry; and a keyframes run
 * `infinite` moves only light — opacity, transform, background-position — and
 * never turns. */

import assert from 'node:assert/strict'
import { test } from 'node:test'
// @ts-expect-error -- plain-node guard script, no type declarations
import { motionBudget, scanMotionCss } from '../../scripts/check-style-motion.mjs'

const file = 'desktop/src/ui/a.module.css'

test('a raw duration or a bare easing keyword is a violation', () => {
  const css = '.a { transition: opacity 120ms ease; }'
  assert.deepEqual(
    scanMotionCss(css, { file }).violations.map((entry) => entry.value),
    ['opacity 120ms ease'],
  )
})

test('token-driven declarations pass', () => {
  const css = '.a { transition: opacity var(--ds-motion-fast) var(--ds-ease-out); }'
  assert.deepEqual(scanMotionCss(css, { file }).violations, [])
})

test('a looping animation may keep its easing keyword but not a raw duration', () => {
  const raw = '.a { animation: spin 1.1s linear infinite; }'
  const violations = scanMotionCss(raw, { file }).violations
  assert.deepEqual(violations.map((entry) => entry.property), ['animation'])
  assert.deepEqual(violations.map((entry) => entry.value), ['spin 1.1s linear infinite'])

  const fine = '.a { animation: spin var(--ds-motion-loop) linear infinite; }'
  assert.deepEqual(scanMotionCss(fine, { file }).violations, [])
})

test('the palette stylesheets are exempt and a zero duration is allowed', () => {
  assert.deepEqual(
    scanMotionCss('.a { transition: opacity 120ms ease; }', { file: 'desktop/src/styles/tokens.css' })
      .violations,
    [],
  )
  assert.deepEqual(scanMotionCss('.a { transition: opacity 0s; }', { file }).violations, [])
})

test('a multi-declaration block reports each bad line once, with its line number', () => {
  const css = ['.a {', '  transition: opacity 120ms ease;', '  color: red;', '  animation: spin 2.6s linear infinite;', '}'].join('\n')
  assert.deepEqual(
    scanMotionCss(css, { file }).violations.map((entry) => [entry.line, entry.property]),
    [
      [2, 'transition'],
      [4, 'animation'],
    ],
  )
})

test('a transition may animate opacity, geometry and colour', () => {
  const ok = [
    'opacity var(--ds-motion-fast) var(--ds-ease-out)',
    'transform var(--ds-motion-fast) var(--ds-ease-out)',
    'background-color var(--ds-motion-fast) var(--ds-ease-out)',
    'border-inline-start-color var(--ds-motion-fast) var(--ds-ease-out)',
    'color var(--ds-motion-fast) var(--ds-ease-out), background var(--ds-motion-fast) var(--ds-ease-out)',
  ]
  for (const value of ok) assert.deepEqual(motionBudget('transition', value), [], value)
  assert.deepEqual(motionBudget('transition', 'none'), [])
  assert.deepEqual(motionBudget('transition-property', 'opacity, transform'), [])
  // The other longhands only time what `transition-property` named.
  assert.deepEqual(motionBudget('transition-delay', 'var(--d, 0s)'), [])
  assert.deepEqual(motionBudget('animation', 'spin var(--ds-motion-loop) linear infinite'), [])
})

test('a transition may not animate layout, a re-rasterise, or everything at once', () => {
  for (const [value, reason] of [
    ['box-shadow var(--ds-motion-slow) var(--ds-ease-out)', 'box-shadow is not composable'],
    ['width var(--ds-motion-glide) var(--ds-ease-out)', 'width is not composable'],
    ['margin-left var(--ds-motion-glide) var(--ds-ease-spring-soft)', 'margin-left is not composable'],
    ['filter var(--ds-motion-fast) var(--ds-ease-out)', 'filter is not composable'],
    ['border-radius var(--ds-motion-fast) var(--ds-ease-out)', 'border-radius is not composable'],
    ['all var(--ds-motion-fast) var(--ds-ease-out)', 'transition: all'],
  ] as const) {
    assert.deepEqual(motionBudget('transition', value), [reason], value)
  }
})

test('a spring is spent only on geometry that settles', () => {
  assert.deepEqual(motionBudget('transition', 'transform var(--ds-motion-slow) var(--ds-ease-spring-soft)'), [])
  assert.deepEqual(motionBudget('transition', 'translate var(--ds-motion-slow) var(--ds-ease-spring)'), [])
  // A layout property is still off the compositor, spring or not: the pane
  // glide is the one exception, and it sits in the guard's baseline.
  assert.deepEqual(
    motionBudget('transition', 'background-color var(--ds-motion-fast) var(--ds-ease-spring-soft)'),
    ['a spring on background-color'],
  )
  assert.deepEqual(
    motionBudget('transition', 'opacity var(--ds-motion-fast) var(--ds-ease-spring)'),
    ['a spring on opacity'],
  )
})

test('a broken budget is reported like a raw value, carries its reason, and can be baselined', () => {
  const css = '.a {\n  transition: box-shadow var(--ds-motion-slow) var(--ds-ease-out);\n}'
  const found = scanMotionCss(css, { file }).violations
  assert.equal(found.length, 1)
  assert.deepEqual(found[0].budget, ['box-shadow is not composable'])

  const entry = {
    file,
    line: 2,
    value: 'box-shadow var(--ds-motion-slow) var(--ds-ease-out)',
    reason: 'a decision',
  }
  const kept = scanMotionCss(css, { file, baseline: [entry] })
  assert.deepEqual(kept.violations, [])
  assert.equal(kept.stale.length, 0)
})

test('an infinite loop may move only light: opacity, transform, a shimmer sweep', () => {
  const loop = (body: string) =>
    scanMotionCss(`@keyframes go { ${body} } .a { animation: go var(--ds-motion-loop) linear infinite; }`, { file })
      .violations.filter((entry) => entry.property.startsWith('@keyframes'))
  // A breathing light and a travelling one are the two shapes a run takes.
  assert.deepEqual(loop('from { opacity: 0.35; } to { opacity: 1; }'), [])
  assert.deepEqual(loop('from { transform: translateX(-100%); } to { transform: translateX(500%); }'), [])
  assert.deepEqual(loop('from { background-position: 200% 0; } to { background-position: -200% 0; }'), [])

  // Anything that repaints forever is out; a loop that turns most of all.
  assert.deepEqual(
    loop('from { width: 0; } to { width: 8px; }').map((entry) => entry.budget),
    [['a loop animates width']],
  )
  assert.deepEqual(
    loop('from { transform: rotate(0deg); } to { transform: rotate(360deg); }').map((entry) => entry.budget),
    [['a loop turns: rotate(0deg)']],
  )
})

test('a one-shot animation is not loop-budgeted', () => {
  // The same turning keyframes, run once: a card arriving, a ring on press.
  const css =
    '@keyframes spin-in { from { transform: rotate(-30deg); opacity: 0; } } .a { animation: spin-in var(--ds-motion-slow) var(--ds-ease-out) both; }'
  assert.deepEqual(scanMotionCss(css, { file }).violations, [])
})

test('the loop budget sees through the shorthand to the keyframes it runs', () => {
  // The name may sit behind tokens in the shorthand; the guard still binds
  // the block to its run.
  const css =
    '@keyframes drift { from { transform: rotate(1turn); } to { transform: rotate(0turn); } } .a { animation: drift var(--ds-motion-loop-slow) var(--ds-ease-out) infinite alternate; }'
  const found = scanMotionCss(css, { file }).violations
  assert.equal(found.length, 1)
  assert.equal(found[0].property, '@keyframes drift')
  assert.deepEqual(found[0].budget, ['a loop turns: rotate(1turn)'])
})
