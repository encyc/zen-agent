import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { CHAT_GUTTER, RAIL_WIDTH } from '../src/ui/columns.ts'

const css = readFileSync(new URL('../src/styles/tokens.css', import.meta.url), 'utf8')

test('the parity layer carries the shell font stack, ramp, radii and the 760px band', () => {
  // Onest is the Latin voice, shipped with the app (styles/fonts.css); the
  // platform CJK face sits directly behind it so a Chinese sentence never
  // renders in a fallback Latin face first.
  assert.match(css, /--ds-font-family-sans:\s*'Onest', -apple-system, BlinkMacSystemFont,/)
  assert.match(css, /'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei',/)
  assert.match(css, /system-ui, sans-serif;/)
  assert.match(css, /--ds-font-32:\s*calc\(/)
  // Nothing is set below 11: the 10px rung only ever served panels that had
  // drifted into their own dialect, so the rung is gone rather than unused.
  assert.doesNotMatch(css, /--ds-font-\d+-\d+:/)
  assert.doesNotMatch(css, /--ds-font-10:/)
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
    ['card', '10px'],
    ['surface', '10px'],
    ['panel', '10px'],
    ['window', '10px'],
  ]) {
    assert.match(css, new RegExp(`--ds-radius-${name}:\\s*${px};`))
  }
  assert.match(css, /--ds-radius-full:\s*999px;/)
  assert.doesNotMatch(css, /--ds-radius-\d+:/)
  // A bubble is a surface in the conversation flow. The composer is the
  // shell's knob, so it takes the panel corner: the switch this language was
  // drawn after is a pill, and a 18px slab reads as a card, not a control.
  assert.match(css, /--ds-radius-bubble:\s*var\(--ds-radius-surface\);/)
  assert.match(css, /--ds-radius-composer:\s*var\(--ds-radius-panel\);/)
  assert.match(css, /--ds-radius-knob:\s*var\(--ds-radius-panel\);/)
  assert.doesNotMatch(css, /--ds-composer-radius:/)
  // The band is measured at runtime by its host (useChatBand), so the
  // stylesheet only carries the pre-measure default; the gutters it is
  // measured with are the layout constant.
  assert.match(css, /--ds-chat-content-width:\s*760px;/)
  assert.equal(CHAT_GUTTER, 24)
  // Prose has no narrower measure of its own any more: paragraphs share the
  // band's right edge with tool rows and thinking cards.
  assert.doesNotMatch(css, /--ds-chat-prose-width/)
  assert.match(css, /--ds-toolbar-height:\s*46px;/)
  assert.match(css, /--ds-topbar-height:\s*var\(--ds-toolbar-height\);/)
  assert.match(css, /--ds-sidebar-footer-height:\s*44px;/)
  // The rail's width is a token for the stylesheet and a constant for the
  // column solve; if the two part ways the tint and the track it sits in do
  // too.
  assert.match(css, /--ds-rail-width:\s*48px;/)
  assert.equal(RAIL_WIDTH, 48)
  // Elevation is a closed ladder of five roles (styleElevation.test.ts holds
  // it closed); the unused composer composite is not one of them.
  assert.doesNotMatch(css, /--ds-shadow-composer:/)
  // One light token names the climate's light; every emissive surface reads it,
  // so a flip re-lights the instrument instead of repainting it.
  assert.match(css, /--ds-light:\s*var\(--dsw-static-sun-500\);/)
  assert.match(css, /--ds-light:\s*var\(--dsw-static-moon-500\);/)
  // The dsh radius aliases (xs/sm/md/lg/xl/panel) were retired once every call
  // site moved onto the named ladder — a second name for one corner is how the
  // vocabulary drifted in the first place, so the alias may not come back.
  // Match a declaration, not the prose in the file's header comment.
  assert.doesNotMatch(css, /--dsw-radius-[\w-]+\s*:/)
})

test('the existing text stack is re-pointed at the parity stack', () => {
  assert.match(css, /--dsh-font-family-text-default:\s*var\(--ds-font-family-sans\);/)
})

test('the accent is the climate light and primary buttons invert safely', () => {
  // The accent is no longer monochrome: day prints in umber, night emits moon
  // light. What must hold is that primary fills, links and focus all agree with
  // it, and that a filled control inverts its label rather than tinting it.
  assert.match(css, /--ds-accent:\s*var\(--dsw-static-umber-700\);/)
  assert.match(css, /--ds-accent-hover:\s*var\(--dsw-static-umber-800\);/)
  assert.match(css, /--ds-accent:\s*var\(--dsw-static-moon-500\);/)
  assert.match(css, /--ds-accent-hover:\s*var\(--dsw-static-moon-400\);/)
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
