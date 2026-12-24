/** The elevation guard's matcher: a blurred or offset box-shadow layer has to
 * be a ladder token, a flat ring or rule may name any colour, and the ladder in
 * tokens.css stays closed at five roles. */

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
// @ts-expect-error -- plain-node guard script, no type declarations
import { classifyLayer, scanElevationCss, splitLayers } from '../../scripts/check-style-elevation.mjs'

const file = 'desktop/src/ui/a.module.css'
const tint = 'color-mix(in oklab, var(--dsw-alias-state-business-primary) 30%, transparent)'

test('a layer is classified by its shape, not by what it is for', () => {
  assert.equal(classifyLayer('none'), 'none')
  assert.equal(classifyLayer('var(--ds-shadow-raised)'), 'token')
  assert.equal(classifyLayer('var(--ds-rim-lit)'), 'token')
  assert.equal(classifyLayer('var(--ds-rim-strong)'), 'token')
  assert.equal(classifyLayer('var(--ds-rim-metal)'), 'token')
  // The rim family is closed too: a name it does not know is not a token.
  assert.equal(classifyLayer('var(--ds-rim-glow)'), 'literal')
  // Flat: no blur, and either inset or centred. These offset no darkness.
  assert.equal(classifyLayer(`0 0 0 4px ${tint}`), 'flat')
  assert.equal(classifyLayer(`inset 0 0 0 1px ${tint}`), 'flat')
  assert.equal(classifyLayer('inset 2px 0 0 0 var(--dsw-alias-state-business-primary)'), 'flat')
  assert.equal(classifyLayer('inset 0 -1px 0 var(--ds-hairline)'), 'flat')
  assert.equal(classifyLayer('inset 0 0 0 1.5px var(--ds-hairline-strong)'), 'flat')
  // Elevation: a blur, or an offset that is not an inset rule.
  assert.equal(classifyLayer('0 1px 2px rgb(0 0 0 / 14%)'), 'literal')
  assert.equal(classifyLayer(`0 10px 24px -18px ${tint}`), 'literal')
  assert.equal(classifyLayer('0 1px 0 var(--ds-hairline)'), 'literal')
  assert.equal(classifyLayer('inset 0 1px 2px var(--ds-hairline)'), 'literal')
  assert.equal(classifyLayer('0 var(--ds-space-2) var(--ds-space-8) rgb(0 0 0 / 14%)'), 'literal')
})

test('layers split on the commas that are not inside a function', () => {
  assert.deepEqual(splitLayers(`var(--ds-rim), inset 0 1px 0 var(--ds-edge-top)`), [
    'var(--ds-rim)',
    'inset 0 1px 0 var(--ds-edge-top)',
  ])
  assert.deepEqual(splitLayers(`0 0 0 0 ${tint}`), [`0 0 0 0 ${tint}`])
})

test('a literal drop shadow is reported once, with its line', () => {
  const css = ['.a {', '  box-shadow: var(--ds-rim), inset 0 1px 0 var(--ds-edge-top);', '}', '.b {', `  box-shadow: var(--ds-rim), 0 10px 24px -18px ${tint};`, '}'].join('\n')
  const { violations } = scanElevationCss(css, { file })
  assert.deepEqual(
    violations.map((entry) => [entry.line, entry.property]),
    [[5, 'box-shadow']],
  )
  assert.equal(scanElevationCss('.a { box-shadow: 0 0 0 2px ' + tint + '; }', { file }).violations.length, 0)
})

test('the ladder stylesheet is exempt, and a baseline entry is visible until it rots', () => {
  const raw = '.a { box-shadow: 0 1px 2px rgb(0 0 0 / 14%); }'
  assert.deepEqual(scanElevationCss(raw, { file: 'desktop/src/styles/tokens.css' }).violations, [])

  const entry = { file, line: 1, value: '0 1px 2px rgb(0 0 0 / 14%)', reason: 'a decision' }
  const kept = scanElevationCss(raw, { file, baseline: [entry] })
  assert.deepEqual(kept.violations, [])
  assert.deepEqual(kept.skipped.map((skip) => skip.reason), ['a decision'])

  const moved = scanElevationCss('.a { color: red; }\n' + raw, { file, baseline: [entry] })
  assert.equal(moved.violations.length, 1)
  assert.equal(moved.stale.length, 1)
})

test('the ladder in tokens.css is closed: five depths, and the retired material never comes back', () => {
  const css = readFileSync(new URL('../src/styles/tokens.css', import.meta.url), 'utf8')
  const names = [...css.matchAll(/(--ds-shadow-[\w-]+)\s*:/g)].map((match) => match[1])
  const roles = [...new Set(names)].filter((name) => !/--ds-shadow-(ink|ambient)$/.test(name)).sort()
  assert.deepEqual(roles, [
    '--ds-shadow-canvas',
    '--ds-shadow-knob',
    '--ds-shadow-raised',
    '--ds-shadow-soft',
    '--ds-shadow-thumb',
  ])
  // The button and key material carried five layers per state on every control;
  // the dsh composites were declared on every element. Both are gone for good.
  for (const retired of ['--ds-shadow-button', '--ds-shadow-key', '--ds-shadow-panel', '--ds-shadow-composer', '--ds-btn-inner-light', '--dsw-elevation-']) {
    assert.equal(css.includes(retired), false, `${retired} stays retired`)
  }
})
