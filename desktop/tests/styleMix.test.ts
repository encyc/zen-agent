/** The colour-mix guard's matcher: every mix names the one house space, in
 * the palette stylesheets as much as in a component, and the live stylesheets
 * are clean. */

import assert from 'node:assert/strict'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
// @ts-expect-error -- plain-node guard script, no type declarations
import { SPACE, scanMixCss } from '../../scripts/check-style-mix.mjs'

test('the house space is oklab, and only oklab passes', () => {
  assert.equal(SPACE, 'oklab')
  assert.deepEqual(scanMixCss('.a { color: color-mix(in oklab, red 10%, blue); }'), [])
  assert.deepEqual(scanMixCss('.a { color: color-mix(in OKLAB, red 10%, blue); }'), [])
  // Whitespace and a line break between the parenthesis and the space are style, not drift.
  assert.deepEqual(scanMixCss('.a {\n  color: color-mix(\n    in oklab,\n    red 10%,\n    blue\n  );\n}'), [])
})

test('every other space, and a mix with none, is reported with its line', () => {
  const css = [
    '.a { color: color-mix(in srgb, red 10%, blue); }',
    '.b { color: color-mix(in oklch, red 10%, blue); }',
    '.c { color: color-mix(in oklab, red 10%, blue); }',
    '.d { color: color-mix(red 10%, blue); }',
  ].join('\n')
  assert.deepEqual(scanMixCss(css), [
    { line: 1, space: 'srgb' },
    { line: 2, space: 'oklch' },
    { line: 4, space: '(none)' },
  ])
})

test('a comment may mention another space; only a mix is read', () => {
  const css = '/* tried color-mix(in oklch, …): a dark surface came out brown */\n.a { color: color-mix(in oklab, red 10%, blue); }'
  assert.deepEqual(scanMixCss(css), [])
})

test('the renderer mixes in one space, palette stylesheets included', () => {
  const root = new URL('../src', import.meta.url).pathname
  const walk = (dir: string): string[] =>
    readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
      const path = join(dir, entry.name)
      if (entry.isDirectory()) return walk(path)
      return entry.name.endsWith('.css') ? [path] : []
    })
  const violations = walk(root).flatMap((path) =>
    scanMixCss(readFileSync(path, 'utf8')).map((entry) => `${path.slice(root.length + 1)}:${entry.line} in ${entry.space}`),
  )
  assert.deepEqual(violations, [])
})
