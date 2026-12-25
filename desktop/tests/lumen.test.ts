/** Lumen, held in place: the light stands somewhere and burns from a core,
 * what floats is lit along its rim, material is painted rather than blurred
 * into being, and the first frame is already in the right canvas and type. */

import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { test } from 'node:test'
// @ts-expect-error -- plain-node guard script, no type declarations
import { classifyLayer, splitLayers } from '../../scripts/check-style-elevation.mjs'

const read = (path: string) => readFileSync(new URL(path, import.meta.url), 'utf8')
const count = (text: string, pattern: RegExp) => (text.match(pattern) ?? []).length
const tokens = read('../src/styles/tokens.css')
const themes = read('../src/styles/themes.css')

/** The declared value of a custom property: every climate that declares it. */
const declared = (css: string, name: string) =>
  [...css.matchAll(new RegExp(`${name}:([^;]*);`, 'g'))].map((match) => match[1].trim())

test('the Latin voice ships with the app: four weights, woff2 only, licence beside them', () => {
  const fonts = read('../src/styles/fonts.css')
  const faces = [
    ...fonts.matchAll(
      /font-family: 'Onest';\s*font-style: normal;\s*font-weight: (\d+);[^}]*?src: url\('([^']+)'\) format\('woff2'\)/g,
    ),
  ]
  // 400 prose, 500 and 600 chrome, 700 the few places that shout.
  assert.deepEqual(
    faces.map((face) => face[1]),
    ['400', '500', '600', '700'],
  )
  for (const [, , file] of faces) {
    assert.ok(existsSync(new URL(`../src/styles/${file}`, import.meta.url)), `${file} is missing`)
  }
  assert.match(tokens, /--ds-font-family-sans:\s*'Onest', /)
  // The weights the first frame is set in are fetched before the bundle.
  const index = read('../index.html')
  for (const weight of ['400', '500', '600']) {
    assert.ok(index.includes(`href="/src/assets/fonts/onest-latin-${weight}-normal.woff2"`))
  }
  assert.ok(existsSync(new URL('../public/licenses/Onest-OFL.txt', import.meta.url)))
  // The candidates compared against it were dev dependencies for one review;
  // the chosen face is a file in the repo, and none of them ships.
  assert.equal(read('../package.json').includes('@fontsource'), false)
})

test('the boot canvas table is the palettes own table', () => {
  const index = read('../index.html')
  const table = /const canvas = \{([\s\S]*?)\}/.exec(index)?.[1] ?? ''
  const boot = new Map(
    [...table.matchAll(/(\w+): \['(#[\da-f]+)', '(#[\da-f]+)'\]/g)].map((match) => [
      match[1],
      [match[2].toLowerCase(), match[3].toLowerCase()],
    ]),
  )
  // Every named palette is in the table, or its first frame is the house
  // canvas and a dark palette flashes paper.
  const ids = [...new Set([...themes.matchAll(/body\[data-ds-theme='([\w-]+)'\] \{/g)].map((m) => m[1]))]
  assert.ok(ids.length >= 4)
  const canvasOf = (selector: string) => {
    for (let at = themes.indexOf(selector); at !== -1; at = themes.indexOf(selector, at + 1)) {
      const block = themes.slice(at, themes.indexOf('}', at))
      const value = /--dsw-alias-bg-base:\s*(#[\da-f]{6})/.exec(block)
      if (value !== null) return value[1].toLowerCase()
    }
    return undefined
  }
  for (const id of ids) {
    assert.deepEqual(
      boot.get(id),
      [
        canvasOf(`body[data-ds-theme='${id}'] {`),
        canvasOf(`body[data-ds-theme='${id}'][data-ds-dark-theme] {`),
      ],
      id,
    )
  }
  // The house palette has no block of its own: its night canvas lives in three
  // places that have to move together or the window flashes on boot.
  assert.match(tokens, /--dsw-alias-bg-base:\s*rgb\(18, 19, 23\);/)
  assert.deepEqual(boot.get('zen'), ['#ffffff', '#121317'])
  assert.match(index, /prefers-color-scheme: dark\) \{\s*html \{\s*background-color: #121317;/)
})

test('the light stands somewhere and burns from a core, in both climates', () => {
  // Place: once per climate, so a named palette — which brings only a colour —
  // inherits the house position.
  assert.equal(count(tokens, /--ds-light-x:/g), 2)
  assert.equal(count(tokens, /--ds-light-y:/g), 2)
  // Temperature: derived from the light itself, so a palette's own light
  // brings its own temperature.
  assert.match(
    tokens,
    /--ds-light-core:\s*color-mix\(in oklab, var\(--ds-light\) [\d.]+%, var\(--dsw-static-neutral-00\)\);/,
  )
  assert.match(
    tokens,
    /--ds-light-tail:\s*color-mix\(in oklab, var\(--ds-light\) [\d.]+%, var\(--ds-shadow-ink\)\);/,
  )
  for (const name of ['--ds-emissive-core', '--ds-emissive', '--ds-emissive-halo']) {
    assert.equal(declared(tokens, name).length, 1, name)
  }
})

test('a glint is the light at its brightest, in both climates', () => {
  // Day: the sheet is already white, so the brightest a light can be on it is
  // the light itself. Night: the surface is dark, so the glint is the light's
  // near-white core. Both glow from the same family, never a foreign colour.
  assert.match(tokens, /--ds-glint:\s*var\(--ds-light\);/)
  assert.match(tokens, /--ds-glint-glow:\s*color-mix\(in oklab, var\(--ds-light\) [\d.]+%, transparent\);/)
  const dark = tokens.slice(tokens.indexOf('body[data-ds-dark-theme]'))
  assert.match(dark, /--ds-glint:\s*var\(--ds-light-core\);/)
  assert.match(dark, /--ds-glint-glow:\s*color-mix\(in oklab, var\(--ds-light-core\) [\d.]+%, transparent\);/)
})

test('every depth but the thumb carries its lit rim', () => {
  for (const role of ['soft', 'raised', 'canvas', 'knob']) {
    const values = declared(tokens, `--ds-shadow-${role}`)
    assert.equal(values.length, 2, `${role} is declared for day and for night`)
    for (const value of values) assert.match(value, /var\(--ds-rim-lit\)$/)
  }
  // A thumb is a convex part in a track: it takes the metal bevel, not a rim.
  for (const value of declared(tokens, '--ds-shadow-thumb')) assert.doesNotMatch(value, /rim/)
})

test('material is painted, never blurred into being', () => {
  for (const name of [
    '--ds-sheen-top',
    '--ds-sheen-foot',
    '--ds-bloom-key',
    '--ds-bloom-fill',
    '--ds-bloom-pane',
    '--ds-halo',
  ]) {
    assert.match(declared(tokens, name)[0] ?? '', /^(?:linear|radial)-gradient\(/, name)
  }
  // A convex part's bevel is two flat inset rules: no blur, so it offsets no
  // darkness and a shadow keeps meaning exactly one thing.
  const [metal] = declared(tokens, '--ds-rim-metal')
  assert.ok(metal !== undefined)
  for (const layer of splitLayers(metal)) assert.equal(classifyLayer(layer), 'flat', layer)
})

test('a pane carries its own light, dithered at night and plain by day', () => {
  // The window's bloom sits behind the panes; this is the wash the
  // conversation is read on.
  const [day, night] = declared(tokens, '--ds-pane-light')
  assert.equal(day, 'var(--ds-bloom-pane)')
  assert.ok(night !== undefined)
  for (const layer of ['var(--ds-sheen-top)', 'var(--ds-bloom-pane)', 'var(--ds-grain)']) {
    assert.ok(night.includes(layer), `${layer} is in the pane's night light`)
  }
  // Each image has its repeat: the washes lie once, the grain tiles.
  const repeats = declared(tokens, '--ds-pane-light-repeat')
  assert.deepEqual(repeats, ['no-repeat', 'no-repeat, no-repeat, repeat'])
  // Grain is a dither, not a texture: about one level, and none by day where
  // one level of 240 is not a step.
  const grain = declared(tokens, '--ds-grain')
  assert.equal(grain[0], 'none')
  assert.match(grain[1] ?? '', /^url\("data:image\/svg\+xml,.*feTurbulence/s)
})

test('a well is the one place light is taken away', () => {
  for (const name of ['--ds-surface-well', '--ds-well-shade']) {
    // Once per climate, and mixed from the climate's ink so a palette is not
    // left sitting in a brown groove.
    const values = declared(tokens, name)
    assert.equal(values.length, 2, name)
    for (const value of values) assert.match(value, /^color-mix\(in oklab, var\(--ds-shadow-ink\)/)
  }
})

test('the English hero keeps a word space around the project switcher', () => {
  // The switcher is a button between the two halves of the sentence with a 3px
  // margin on each side — a breath in Chinese, less than a word space in
  // English. Read on screen, "with ZenAgent inzen-agent?" was one word.
  const messages = read('../src/i18n/messages.ts')
  assert.match(messages, /'home\.titleInProjectBefore': 'What can we build with \{app\} in ',/)
  assert.match(messages, /'home\.titleIdleBefore': 'Open a folder with \{app\} and ',/)
  assert.match(messages, /'home\.titleIdleAfter': ' start a new task\.',/)
})

test('night sets its type with subpixel smoothing', () => {
  assert.match(
    read('../src/styles/base.css'),
    /body\[data-ds-dark-theme\] \{\s*-webkit-font-smoothing: auto;\s*\}/,
  )
})
