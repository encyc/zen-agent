/** The style-reference guard: a `var(--x)` with no fallback that no stylesheet
 * ever defines resolves to nothing, and CSS says nothing about it — the
 * declaration silently drops to its inherited or initial value. Four tokens
 * were referenced under names that never existed (`--dsw-alias-stroke-subtle`,
 * `--dsw-alias-state-warning-primary`, `--dsw-alias-label-quaternary`, …), so a
 * pending badge lost its tint and a settings panel lost its border without a
 * single build failing. */

import assert from 'node:assert/strict'
import { test } from 'node:test'
// @ts-expect-error -- plain-node guard script, no type declarations
import { collectDefinitions, scanRefs } from '../../scripts/check-style-refs.mjs'

const ALLOW = ['--ds-font-scale', '--ds-chat-content-width']

test('a reference with no fallback that nothing defines is a violation', () => {
  const entries = [{ file: 'a.module.css', source: '.a { color: var(--ds-missing); }' }]
  const { violations } = scanRefs(entries, { runtimeAllowlist: ALLOW })
  assert.deepEqual(
    violations.map((entry) => [entry.file, entry.line, entry.name]),
    [['a.module.css', 1, '--ds-missing']],
  )
})

test('a reference that resolves lands with a line number', () => {
  const entries = [
    { file: 'tokens.css', source: ':root {\n  --ds-ink: #000;\n}' },
    { file: 'a.module.css', source: '.a {\n  color: var(--ds-ink);\n}' },
  ]
  assert.deepEqual(scanRefs(entries, { runtimeAllowlist: ALLOW }).violations, [])
})

test('a fallback makes the reference optional, not broken', () => {
  const entries = [{ file: 'a.module.css', source: '.a { color: var(--ds-missing, #333); }' }]
  assert.deepEqual(scanRefs(entries, { runtimeAllowlist: ALLOW }).violations, [])
})

test('properties the renderer writes at runtime are known, not missing', () => {
  const entries = [{ file: 'a.module.css', source: '.a { font-size: var(--ds-font-scale); }' }]
  assert.deepEqual(scanRefs(entries, { runtimeAllowlist: ALLOW }).violations, [])
})

test('a component may define its own local custom property', () => {
  const entries = [
    { file: 'a.module.css', source: '.a {\n  --local-accent: var(--ds-ink);\n  color: var(--local-accent);\n}' },
    { file: 'tokens.css', source: ':root { --ds-ink: #000; }' },
  ]
  assert.deepEqual(scanRefs(entries, { runtimeAllowlist: ALLOW }).violations, [])
})

test('definitions inside a comment do not count', () => {
  const entries = [
    { file: 'tokens.css', source: '/* --ds-ink: #000; */' },
    { file: 'a.module.css', source: '.a { color: var(--ds-ink); }' },
  ]
  const { violations } = scanRefs(entries, { runtimeAllowlist: ALLOW })
  assert.deepEqual(
    violations.map((entry) => entry.name),
    ['--ds-ink'],
  )
})

test('collectDefinitions returns every name with its source file', () => {
  const entries = [
    { file: 'tokens.css', source: ':root { --ds-a: 1px; --ds-b: 2px; }' },
    { file: 'b.css', source: '.b { --ds-c: 3px; }' },
  ]
  const definitions = collectDefinitions(entries)
  assert.deepEqual([...definitions.keys()].sort(), ['--ds-a', '--ds-b', '--ds-c'])
  assert.equal(definitions.get('--ds-c'), 'b.css')
})
