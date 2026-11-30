import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'

const css = readFileSync(new URL('../src/styles/tokens.css', import.meta.url), 'utf8')

test('the parity layer carries the pi font stack, ramp, radii and the 760px band', () => {
  assert.match(
    css,
    /--ds-font-family-sans:\s*-apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, sans-serif;/,
  )
  assert.match(css, /--ds-font-scale:\s*1;/)
  // Whole-pixel rungs only: the half-pixel steps (10.5/11.5/12.5/13.5) rendered
  // CJK chrome muddy and rounded to nothing, so their usages were retargeted.
  for (const size of ['11', '12', '13', '14', '16', '28']) {
    assert.match(css, new RegExp(`--ds-font-${size}:\\s*calc\\(`))
  }
  assert.doesNotMatch(css, /--ds-font-\d+-\d+:/)
  // One radius vocabulary: five named rounded steps plus the pill, and no
  // numeric rungs. A stylesheet picks a name, so a corner cannot drift two
  // pixels off the ladder (10/14/18/20/24 used to do exactly that).
  for (const [name, px] of [
    ['micro', '4px'],
    ['small', '6px'],
    ['control', '8px'],
    ['card', '12px'],
    ['surface', '16px'],
  ]) {
    assert.match(css, new RegExp(`--ds-radius-${name}:\\s*${px};`))
  }
  assert.match(css, /--ds-radius-full:\s*999px;/)
  assert.doesNotMatch(css, /--ds-radius-\d+:/)
  // A bubble and the composer are surfaces in the same conversation flow, so
  // they resolve to the surface step instead of carrying their own sizes.
  assert.match(css, /--ds-radius-bubble:\s*var\(--ds-radius-surface\);/)
  assert.match(css, /--ds-radius-composer:\s*var\(--ds-radius-surface\);/)
  assert.doesNotMatch(css, /--ds-composer-radius:/)
  assert.match(css, /--ds-chat-content-width:\s*760px;/)
  assert.match(css, /--ds-toolbar-height:\s*46px;/)
  assert.match(css, /--ds-topbar-height:\s*var\(--ds-toolbar-height\);/)
  assert.match(css, /--ds-sidebar-footer-height:\s*40px;/)
  assert.match(css, /--ds-chat-composer-width:\s*768px;/)
  assert.match(css, /--ds-shadow-composer:/)
  assert.match(css, /--dsh-chat-content-width:\s*var\(--ds-chat-content-width\);/)
  assert.match(css, /--dsh-composer-card-max-width:\s*var\(--ds-chat-content-width\);/)
  // The dsh radius aliases (xs/sm/md/lg/xl/panel) were retired once every call
  // site moved onto the named ladder — a second name for one corner is how the
  // vocabulary drifted in the first place, so the alias may not come back.
  // Match a declaration, not the prose in the file's header comment.
  assert.doesNotMatch(css, /--dsw-radius-[\w-]+\s*:/)
})

test('the existing text stack is re-pointed at the parity stack', () => {
  assert.match(css, /--dsh-font-family-text-default:\s*var\(--ds-font-family-sans\);/)
})

test('accent aliases stay monochrome and primary buttons invert safely', () => {
  assert.match(css, /--ds-accent:\s*var\(--dsw-static-neutral-bluish-1000\);/)
  assert.match(css, /--ds-accent-hover:\s*var\(--dsw-static-neutral-bluish-800\);/)
  assert.match(css, /--dsw-alias-state-business-primary:\s*var\(--ds-accent\);/)
  assert.match(css, /--dsw-alias-button-info-fill:\s*var\(--ds-accent\);/)
  assert.match(css, /--dsw-alias-button-info-hover:\s*var\(--ds-accent-hover\);/)
  // The primary send button belongs to the shared plate, so every mode
  // inherits the same inverted foreground.
  const plate = readFileSync(
    new URL('../src/ui/composer/ComposerPlate.module.css', import.meta.url),
    'utf8',
  )
  const boundary = readFileSync(new URL('../src/ErrorBoundary.tsx', import.meta.url), 'utf8')
  assert.match(plate, /\.primary\s*\{[^}]*color:\s*var\(--dsw-alias-label-primary-foreground\)/)
  assert.match(boundary, /color:\s*'var\(--dsw-alias-label-primary-foreground\)'/)
})
