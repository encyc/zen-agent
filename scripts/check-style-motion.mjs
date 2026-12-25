#!/usr/bin/env node
/**
 * Motion-token guard for the desktop renderer.
 *
 * The style-token guard forbids raw colours in a component stylesheet because a
 * literal hard-codes one palette into a surface. The same argument holds for
 * time: `transition: opacity 120ms ease` hard-codes one beat, so a change to the
 * motion ladder cannot reach it, and every component invents its own feel. This
 * scans the `transition` / `animation` declarations in the module stylesheets
 * and reports a raw duration or a bare easing.
 *
 * Deliberately not violations:
 *  - a token inside `var(...)` — that is the point of the guard;
 *  - a zero duration (`0s` / `0ms`) — an explicitly instant change is a
 *    decision, not a drift;
 *  - the timing keyword of an `animation` — a looping spinner's rhythm is
 *    expressed lexically (`linear`, `ease-in-out`, `steps(...)`) and has no
 *    counterpart on the interaction ladder. Its DURATION is still checked.
 *  - the palette stylesheets (`styles/tokens.css`, `themes.css`, `base.css`),
 *    which own the ladder itself and must write literals.
 *
 * Two budgets say what may move at all, beyond "use the ladder":
 *
 *  composable  a transition may animate opacity, a transform, and colour.
 *              Anything else is layout (width, margin, grid tracks) or a
 *              re-rasterise per frame (box-shadow, filter, border-radius):
 *              the compositor cannot move it, and on a blurred surface the
 *              dropped frames show. A pane gliding open is geometry arriving
 *              and is the one deliberate exception — it sits in BASELINE with
 *              its reason.
 *  spring      the overshoot curves (--ds-ease-spring*) are for geometry that
 *              settles: a pane landing, a switch locking, a dial reassembling.
 *              On a colour or an opacity there is nothing to overshoot into,
 *              and on a hover the overshoot announces a state that did not
 *              change.
 *  loop        a keyframes block that runs `infinite` is a thing that never
 *              stops moving, so it carries the strictest budget: opacity, a
 *              transform, and a background-position sweep (a shimmer is a
 *              gradient translated across text). And a transform in a loop
 *              may not TURN — a shape that spins drags the eye and, for some
 *              people, the stomach with it; light travels through a still
 *              field instead (a lattice, a rim). A one-shot animation (a card
 *              arriving, a pulse on press) is not budgeted here.
 *
 * Known violations go into `BASELINE` pinned to file/line/value with a reason,
 * printed as skipped on every run; an entry that stops matching fails the run so
 * the list cannot rot — the same contract as the colour guard.
 *
 * Usage: `pnpm lint:motion` (from desktop/) or `node scripts/check-style-motion.mjs`.
 */
import { readdirSync, readFileSync } from 'node:fs'
import { dirname, join, relative, resolve, sep } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
export const REPO_ROOT = resolve(here, '..')
export const SCAN_ROOT = join(REPO_ROOT, 'desktop', 'src')

/** The stylesheets that define the ladder; literals are the point there. */
export const EXEMPT_FILES = new Set(['tokens.css', 'themes.css', 'base.css'])

/** Known violations accepted for now, each with the decision it answers to. */
export const BASELINE = [
  {
    file: 'desktop/src/ui/AppFrame.module.css',
    line: 21,
    value: 'grid-template-columns var(--ds-motion-glide) var(--ds-ease-settle), background-color var(--ds-motion-calm) var(--ds-ease-out)',
    reason:
      'the pane glide: the column tracks hand width to each other as a panel opens. Layout on purpose, and the one place the shell animates geometry it owns',
  },
  {
    file: 'desktop/src/ui/AppFrame.module.css',
    line: 110,
    value: 'background-color var(--ds-motion-calm) var(--ds-ease-out), margin-left var(--ds-motion-glide) var(--ds-ease-spring-soft)',
    reason:
      'rides the pane glide: the pane edge follows the column track it sits in',
  },
  {
    file: 'desktop/src/ui/AppFrame.module.css',
    line: 144,
    value: 'margin-left var(--ds-motion-glide) var(--ds-ease-spring-soft)',
    reason:
      'rides the pane glide: the pane edge follows the column track it sits in',
  },
  {
    file: 'desktop/src/ui/ConversationTopbar.module.css',
    line: 23,
    value: 'width var(--ds-motion-glide) var(--ds-ease-settle)',
    reason:
      "rides the pane glide: the topbar seat is the left track under it, on the frame's own curve",
  },
  {
    file: 'desktop/src/ui/ask/AskCard.module.css',
    line: 33,
    value: 'padding-block-end var(--ds-transition-duration) var(--ds-ease-in-out)',
    reason:
      'an option group unfolding to its content height',
  },
  {
    file: 'desktop/src/ui/ask/AskCard.module.css',
    line: 96,
    value: 'grid-template-rows var(--ds-transition-duration) var(--ds-ease-in-out)',
    reason:
      'an option group unfolding: grid-template-rows 0fr to 1fr is the only way to animate to an auto height',
  },
  {
    file: 'desktop/src/ui/ask/AskCard.module.css',
    line: 102,
    value: 'grid-template-rows var(--ds-transition-duration) var(--ds-ease-in-out), visibility 0s var(--ds-transition-duration)',
    reason:
      'an option group unfolding: grid-template-rows 0fr to 1fr is the only way to animate to an auto height; visibility is switched at the end of the fold so the hidden options stop taking focus',
  },
  {
    file: 'desktop/src/ui/chat/RetryRow.module.css',
    line: 82,
    value: 'grid-template-rows var(--ds-motion) var(--ds-ease-out), padding-bottom var(--ds-motion) var(--ds-ease-out), opacity var(--ds-motion) var(--ds-ease-out)',
    reason:
      'a retried turn unfolding to its content height',
  },
  {
    file: 'desktop/src/ui/composer/Docks.module.css',
    line: 133,
    value: 'grid-template-rows var(--ds-transition-duration) var(--ds-ease-in-out), opacity var(--ds-transition-duration-fast) var(--ds-ease-in-out), transform var(--ds-transition-duration) var(--ds-ease-in-out)',
    reason:
      'a dock section unfolding to its content height',
  },
  {
    file: 'desktop/src/ui/composer/Docks.module.css',
    line: 473,
    value: 'stroke-dashoffset var(--ds-transition-duration) var(--ds-ease-in-out)',
    reason:
      'a progress arc drawing itself: SVG paint, with no transform equivalent',
  },
]

/** A duration literal: `120ms`, `1.1s`, `.5s`. */
const RAW_TIME = /(?:^|[\s,(])(?:\d*\.)?\d+m?s\b/i

/** An easing function written inline: `ease`, `ease-in-out`, `cubic-bezier(…)`,
 * `steps(…)`. `linear` is matched here too and then exempted for `animation`. */
const RAW_EASING = /\b(?:ease(?:-in-out|-in|-out)?|linear|cubic-bezier|steps)\b/i

const ZERO_TIME = /(?:^|[\s,(])0(?:\.0+)?m?s\b/gi

/** `transition`, `transition-*`, `animation`, `animation-duration`. */
const MOTION_PROPERTY = /^(?:transition|animation)(?:-[\w-]+)?$/

/** A colon-free rule body, then the declarations inside it. */
const RULE = /([^{}]+)\{([^{}]*)\}/g
const DECLARATION = /([-\w]+)\s*:\s*([^;{}]+)/g

/** Drop every `fn(…)` occurrence, so a var() reference and a steps() call stop
 * contributing their inner text to the raw-value scan. */
function stripCalls(value, name) {
  let rest = value
  for (;;) {
    const start = rest.toLowerCase().indexOf(`${name.toLowerCase()}(`)
    if (start < 0) return rest
    let index = start + name.length + 1
    let depth = 1
    for (; index < rest.length; index += 1) {
      const char = rest[index]
      if (char === '(') {
        depth += 1
      } else if (char === ')') {
        depth -= 1
        if (depth === 0) {
          index += 1
          break
        }
      }
    }
    rest = rest.slice(0, start) + ' ' + rest.slice(index)
  }
}

export function isExemptFile(file) {
  const base = file.split('/').pop() ?? file
  return file.split(/[\\/]/).includes('styles') && EXEMPT_FILES.has(base)
}

function normalizePath(file) {
  return file.split(sep).join('/')
}

/** What a transition may animate without leaving the compositor's fast path:
 * opacity, geometry, and colour. */
const COMPOSABLE = new Set([
  'opacity',
  'transform',
  'translate',
  'rotate',
  'scale',
  'color',
  'background',
  'background-color',
  'border-color',
  'outline-color',
  'fill',
  'stroke',
  'caret-color',
  'text-decoration-color',
])
const EDGE_COLOUR = /^border-(?:top|right|bottom|left|inline|block)(?:-(?:start|end))?-color$/
/** Geometry: the only properties a spring may settle. */
const GEOMETRY =
  /^(?:transform|translate|rotate|scale|width|height|margin(?:-[\w]+)?|grid-template-columns|flex-basis)$/

/** What a loop that never stops may move: opacity (a breathing light), a
 * transform (a layer the compositor translates), and a background-position
 * sweep (a shimmer is a gradient travelling across text). Anything else
 * repaints forever, and a transform here may not turn. */
const LOOPABLE = new Set(['opacity', 'transform', 'background-position'])
const TURNS = /rotate|skew|matrix/i

/** The keywords an `animation` shorthand can lead with that are not the name. */
const ANIMATION_KEYWORDS = new Set([
  'normal', 'reverse', 'alternate', 'alternate-reverse', 'none', 'forwards',
  'backwards', 'both', 'running', 'paused', 'infinite', 'linear', 'ease',
  'ease-in', 'ease-out', 'ease-in-out', 'steps', 'cubic-bezier',
])

/** The name an animation shorthand points at: the first token that is neither
 * a timing function nor a state keyword. Every declaration in this tree writes
 * the name first, and the keyword test is the backstop. */
function animationName(value) {
  const token = value.trim().split(/[\s,]+/)[0] ?? ''
  if (token === '' || token.includes('(') || ANIMATION_KEYWORDS.has(token.toLowerCase())) return null
  return token
}

/** Pull the `@keyframes NAME { … }` blocks out of a comment-stripped sheet,
 * with balanced braces, as `{ name, body, index }` — `index` is where the
 * block starts, so a diagnostic can carry its source line. */
export function keyframesBlocks(css) {
  const blocks = []
  const head = /@keyframes\s+([-\w]+)\s*\{/g
  for (const match of css.matchAll(head)) {
    let depth = 1
    let index = match.index + match[0].length
    for (; index < css.length && depth > 0; index += 1) {
      if (css[index] === '{') depth += 1
      else if (css[index] === '}') depth -= 1
    }
    blocks.push({ name: match[1], body: css.slice(match.index + match[0].length, index - 1), index: match.index })
  }
  return blocks
}

/**
 * The loop budget for one keyframes block that an infinite animation runs:
 * only what can move forever without repainting the frame, and nothing turns.
 * @returns {string[]} one entry per broken rule, empty when the loop is within budget
 */
export function loopBudget(body) {
  const reasons = []
  let turnReported = false
  for (const inner of body.matchAll(RULE)) {
    for (const declaration of inner[2].matchAll(DECLARATION)) {
      const [, property, raw] = declaration
      if (property.startsWith('-webkit-')) continue
      if (!LOOPABLE.has(property)) {
        const reason = `a loop animates ${property}`
        if (!reasons.includes(reason)) reasons.push(reason)
        continue
      }
      // One finding for a turning loop, whatever the frames wrote.
      if (property === 'transform' && !turnReported && TURNS.test(raw)) {
        turnReported = true
        reasons.push(`a loop turns: ${raw.trim()}`)
      }
    }
  }
  return reasons
}

/** Split a transition on the commas that are not inside a function. */
function splitSegments(value) {
  const segments = []
  let depth = 0
  let current = ''
  for (const char of value) {
    if (char === '(') depth += 1
    if (char === ')') depth -= 1
    if (char === ',' && depth === 0) {
      segments.push(current)
      current = ''
      continue
    }
    current += char
  }
  segments.push(current)
  return segments.map((segment) => segment.trim().replace(/\s+/g, ' ')).filter(Boolean)
}

/**
 * The two budgets a transition has to keep: it animates only what the
 * compositor can move, and spends a spring only on geometry.
 * @returns {string[]} one entry per broken rule, empty when the transition is within budget
 */
export function motionBudget(property, value) {
  // `transition` and `transition-property` name what moves; the other
  // longhands only time it.
  if (property !== 'transition' && property !== 'transition-property') return []
  if (value.trim() === 'none') return []
  const reasons = []
  for (const segment of splitSegments(value)) {
    const [name = '', ...timing] = segment.split(' ')
    if (name === 'all') {
      reasons.push('transition: all')
      continue
    }
    if (!COMPOSABLE.has(name) && !EDGE_COLOUR.test(name)) {
      reasons.push(`${name} is not composable`)
    }
    if (timing.some((part) => part.includes('--ds-ease-spring')) && !GEOMETRY.test(name)) {
      reasons.push(`a spring on ${name}`)
    }
  }
  return reasons
}

/** True when a declaration value drifts from the ladder. */
export function hasRawMotion(property, value) {
  const withoutVars = stripCalls(value, 'var').replace(ZERO_TIME, ' ')
  if (RAW_TIME.test(withoutVars)) return true
  // A looping animation's timing keyword is its rhythm, not a UI beat. Its
  // duration was already checked above.
  if (property.startsWith('animation')) return false
  const withoutSteps = stripCalls(withoutVars, 'steps')
  return RAW_EASING.test(withoutSteps)
}

/**
 * Report raw motion literals in one stylesheet.
 *
 * @param {string} source css text
 * @param {{file?: string, baseline?: {file: string, line: number, value: string, reason: string}[]}} options
 * @returns {{violations: {line: number, property: string, value: string}[],
 *   skipped: {line: number, property: string, value: string, reason: string}[],
 *   stale: {file: string, line: number, value: string, reason: string}[]}}
 */
export function scanMotionCss(source, { file = '', baseline = [] } = {}) {
  const result = { violations: [], skipped: [], stale: [] }
  const wanted = normalizePath(file)
  const entries = baseline.filter((entry) => normalizePath(entry.file) === wanted)
  if (isExemptFile(file)) {
    // An exempt stylesheet can never carry a violation, so an entry pointing at
    // one is stale: report it instead of ignoring it behind the return.
    result.stale = entries
    return result
  }

  const matched = new Set()
  // Keep newlines so diagnostics carry the source line number.
  const css = source.replace(/\/\*[\s\S]*?\*\//g, (comment) => comment.replace(/[^\n]/g, ' '))

  for (const rule of css.matchAll(RULE)) {
    for (const declaration of rule[2].matchAll(DECLARATION)) {
      const [, property, raw] = declaration
      if (!MOTION_PROPERTY.test(property)) continue
      const value = raw.trim().replace(/\s+/g, ' ')
      const budget = motionBudget(property, value)
      if (!hasRawMotion(property, value) && budget.length === 0) continue
      const offset = rule.index + rule[1].length + 1 + declaration.index
      const line = css.slice(0, offset).split('\n').length
      const known = entries.find(
        (entry) => entry.line === line && entry.value === value && !matched.has(entry),
      )
      if (known !== undefined) {
        matched.add(known)
        result.skipped.push({ line, property, value, reason: known.reason })
      } else {
        result.violations.push({ line, property, value, budget })
      }
    }
  }

  // The loop budget: every keyframes block a never-ending animation runs has
  // to move within it, whatever rule declared the run.
  const looping = new Set()
  for (const rule of css.matchAll(RULE)) {
    for (const declaration of rule[2].matchAll(DECLARATION)) {
      const [, property, raw] = declaration
      if (property !== 'animation' && property !== 'animation-name') continue
      if (!/\binfinite\b/.test(raw)) continue
      const name = animationName(raw)
      if (name !== null) looping.add(name)
    }
  }
  for (const block of keyframesBlocks(css)) {
    if (!looping.has(block.name)) continue
    const budget = loopBudget(block.body)
    if (budget.length === 0) continue
    const line = css.slice(0, block.index).split('\n').length
    result.violations.push({ line, property: `@keyframes ${block.name}`, value: 'infinite', budget })
  }
  result.stale = entries.filter((entry) => !matched.has(entry))
  return result
}

function walk(dir) {
  return readdirSync(dir, { withFileTypes: true })
    .flatMap((entry) => {
      const path = join(dir, entry.name)
      if (entry.isDirectory()) return walk(path)
      return entry.name.endsWith('.module.css') ? [path] : []
    })
    .sort()
}

function main() {
  const files = walk(SCAN_ROOT)
  const violations = []
  const skipped = []
  const stale = []
  for (const absolute of files) {
    const file = normalizePath(relative(REPO_ROOT, absolute))
    const result = scanMotionCss(readFileSync(absolute, 'utf8'), { file, baseline: BASELINE })
    violations.push(...result.violations.map((entry) => ({ file, ...entry })))
    skipped.push(...result.skipped.map((entry) => ({ file, ...entry })))
    stale.push(...result.stale)
  }

  if (skipped.length > 0) {
    console.log('Baseline violations skipped:')
    for (const entry of skipped) {
      console.log(`  ${entry.file}:${entry.line} ${entry.property}: ${entry.value} — ${entry.reason}`)
    }
  }
  if (stale.length > 0) {
    console.error('Stale baseline entries (the violation is fixed or the line moved):')
    for (const entry of stale) {
      console.error(`  ${entry.file}:${entry.line} ${entry.value} — ${entry.reason}`)
    }
    console.error('\nRemove or re-point these entries in scripts/check-style-motion.mjs BASELINE.')
    process.exit(1)
  }
  if (violations.length > 0) {
    console.error('Motion token violations:')
    for (const entry of violations) {
      const budget = entry.budget.length === 0 ? '' : ` — ${entry.budget.join('; ')}`
      const hint = entry.property.startsWith('@keyframes')
        ? ' — a loop moves light (opacity, transform, background-position) and never turns'
        : ' — use a duration/easing token'
      console.error(`  ${entry.file}:${entry.line} ${entry.property} value "${entry.value}"${budget || hint}`)
    }
    console.error(
      `\n${violations.length} violation(s). Use the ladder in desktop/src/styles/tokens.css (--ds-motion*, --ds-ease-*).`,
    )
    process.exit(1)
  }
  console.log(
    `style motion OK — ${files.length} module stylesheets, ${skipped.length} baselined, 0 violations`,
  )
}

const invokedDirectly =
  process.argv[1] !== undefined && pathToFileURL(resolve(process.argv[1])).href === import.meta.url
if (invokedDirectly) main()
