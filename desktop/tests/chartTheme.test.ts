import assert from 'node:assert/strict'
import test from 'node:test'
import { resolveChartTheme } from '../src/ui/charts/chartTheme.ts'

// Pre-flight ruling: these are the tokens.css variables that actually exist
// (the plan's draft used placeholder names like `--ds-text-primary`).
const VARS: Record<string, string> = {
  '--dsw-alias-label-primary': '#111111',
  '--dsw-alias-label-tertiary': '#888888',
  '--dsw-alias-border-l2': 'rgba(0,0,0,0.08)',
  '--dsw-alias-border-l3': 'rgba(0,0,0,0.14)',
  '--ds-surface-canvas': '#ffffff',
  '--ds-font-family-sans': 'Avenir Next, sans-serif',
  '--ds-accent': '#5a4633',
}

test('resolveChartTheme reads CSS variables with safe fallbacks', () => {
  const theme = resolveChartTheme((k) => VARS[k] ?? '')
  assert.equal(theme.text, '#111111')
  assert.equal(theme.textMuted, '#888888')
  assert.equal(theme.gridLine, 'rgba(0,0,0,0.08)')
  assert.equal(theme.surface, '#ffffff')
  assert.equal(theme.border, 'rgba(0,0,0,0.14)')
  assert.equal(theme.fontFamily, 'Avenir Next, sans-serif')
  assert.equal(theme.palette[0], '#5a4633')
  assert.ok(theme.palette.length >= 6)
})

test('resolveChartTheme falls back when every variable is missing', () => {
  const theme = resolveChartTheme(() => '')
  for (const key of ['text', 'textMuted', 'gridLine', 'surface', 'border', 'fontFamily'] as const) {
    assert.ok(theme[key].length > 0, `${key} needs a non-empty fallback`)
  }
  assert.ok(theme.palette.length >= 6)
})
