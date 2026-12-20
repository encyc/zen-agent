#!/usr/bin/env node
/**
 * Radius guard for the desktop renderer.
 *
 * The colour guard forbids a raw colour because a literal hard-codes one
 * palette into a surface; the motion guard forbids a raw duration for the same
 * reason. A raw corner has the same failure: `border-radius: 9px` hard-codes a
 * value the radius vocabulary cannot reach, so the next surface written next to
 * it picks 10 and the two read as "almost the same corner" — which is exactly
 * how the renderer ended up with 4/5/6/7/8/9/10/12/14/18/24 all in use.
 *
 * This scans every component stylesheet for a `border…-radius` declaration and
 * reports any length that is not a radius token. `0` is allowed: a square
 * corner is a decision, not a drift.
 *
 * Deliberately not violations:
 *  - `var(--ds-radius-…)` — the one vocabulary; the dsh parity aliases it used
 *    to accept were retired, so a corner has a single name again;
 *  - `0` in any position of a shorthand (a flush edge, a folded corner);
 *  - `inherit` — a pseudo-element that carries its parent's corner (a shadow
 *    layer, a focus halo) names no length of its own;
 *  - the vocabulary itself: `styles/tokens.css` owns the ladder and is the one
 *    file where a length belongs.
 *
 * Known violations go into `BASELINE`, pinned to file/line/value with the
 * reason. They print as skipped on every run, and an entry that stops matching
 * fails the run so the list cannot rot — the same contract as the sibling
 * guards.
 *
 * Usage: `pnpm lint:radius` (from desktop/) or `node scripts/check-style-radius.mjs`.
 */
import { readdirSync, readFileSync } from 'node:fs'
import { dirname, join, relative, resolve, sep } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
export const REPO_ROOT = resolve(here, '..')
export const SCAN_ROOT = join(REPO_ROOT, 'desktop', 'src')

/** The stylesheet that defines the vocabulary; a length is the point there. */
export const EXEMPT_FILES = new Set(['tokens.css'])

/** Known violations accepted for now, each with the decision it answers to. */
export const BASELINE = []

/** `border-radius`, plus the per-corner and per-edge long-hands. */
const RADIUS_PROPERTY = /^border(?:-(?:top|right|bottom|left)(?:-(?:left|right))?)?-radius$/

/** A token this guard accepts: the radius vocabulary. */
const RADIUS_TOKEN = /^var\(\s*--ds-radius-[\w-]+\s*(?:,[^)]*)?\)$/

/** A colon-free rule body, then the declarations inside it. */
const RULE = /([^{}]+)\{([^{}]*)\}/g
const DECLARATION = /([-\w]+)\s*:\s*([^;{}]+)/g

function normalizePath(file) {
  return file.split(sep).join('/')
}

export function isExemptFile(file) {
  const base = normalizePath(file).split('/').at(-1)
  return base !== undefined && EXEMPT_FILES.has(base)
}

/**
 * Drop every `name(...)` span, walking parentheses so the close that ends a
 * call is the one balancing its open: a token fallback can itself hold a
 * `var(...)` or a colour function.
 */
function stripCalls(value, name) {
  const opener = `${name}(`
  let out = ''
  let rest = value
  for (;;) {
    const at = rest.toLowerCase().indexOf(opener)
    if (at === -1) return out + rest
    out += rest.slice(0, at)
    let depth = 0
    let index = at + name.length // the opening paren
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
    rest = rest.slice(index)
  }
}

/** Split a shorthand into its components without breaking on `var(1px, 2px)`. */
function components(value) {
  const parts = []
  let depth = 0
  let current = ''
  for (const char of value) {
    if (char === '(') depth += 1
    if (char === ')') depth -= 1
    if (char === '/' && depth === 0) return [] // elliptical form: reject whole
    if (/\s/.test(char) && depth === 0) {
      if (current !== '') parts.push(current)
      current = ''
      continue
    }
    current += char
  }
  if (current !== '') parts.push(current)
  return parts
}

function rawComponents(value) {
  const parts = components(value.trim())
  if (parts.length === 0) return [value.trim()]
  return parts.filter((part) => part !== '0' && part !== 'inherit' && !RADIUS_TOKEN.test(part))
}

/**
 * Report raw corner lengths in one stylesheet.
 *
 * @param {string} source css text
 * @param {{file?: string, baseline?: {file: string, line: number, value: string, reason: string}[]}} options
 * @returns {{violations: {line: number, property: string, value: string}[],
 *   skipped: {line: number, property: string, value: string, reason: string}[],
 *   stale: {file: string, line: number, value: string, reason: string}[]}}
 */
export function scanRadiusCss(source, { file = '', baseline = [] } = {}) {
  const result = { violations: [], skipped: [], stale: [] }
  const wanted = normalizePath(file)
  const entries = baseline.filter((entry) => normalizePath(entry.file) === wanted)
  if (isExemptFile(file)) {
    // An exempt stylesheet can never carry a violation, so an entry pointing
    // at one is stale: report it instead of ignoring it behind the return.
    result.stale = entries
    return result
  }

  const matched = new Set()
  // Keep newlines so diagnostics carry the source line number.
  const css = source.replace(/\/\*[\s\S]*?\*\//g, (comment) => comment.replace(/[^\n]/g, ' '))

  for (const rule of css.matchAll(RULE)) {
    for (const declaration of rule[2].matchAll(DECLARATION)) {
      const [, property, raw] = declaration
      if (!RADIUS_PROPERTY.test(property)) continue
      const value = raw.trim().replace(/\s+/g, ' ')
      const offenders = rawComponents(value)
      if (offenders.length === 0) continue
      const offset = rule.index + rule[1].length + 1 + declaration.index
      const line = css.slice(0, offset).split('\n').length
      const known = entries.find(
        (entry) => entry.line === line && entry.value === value && !matched.has(entry),
      )
      if (known !== undefined) {
        matched.add(known)
        result.skipped.push({ line, property, value, reason: known.reason })
      } else {
        result.violations.push({ line, property, value })
      }
    }
  }
  result.stale = entries.filter((entry) => !matched.has(entry))
  return result
}

function walk(dir) {
  return readdirSync(dir, { withFileTypes: true })
    .flatMap((entry) => {
      const path = join(dir, entry.name)
      if (entry.isDirectory()) return walk(path)
      return entry.name.endsWith('.css') ? [path] : []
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
    const result = scanRadiusCss(readFileSync(absolute, 'utf8'), { file, baseline: BASELINE })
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
    console.error('\nRemove or re-point these entries in scripts/check-style-radius.mjs BASELINE.')
    process.exit(1)
  }
  if (violations.length > 0) {
    console.error('Radius token violations:')
    for (const entry of violations) {
      console.error(
        `  ${entry.file}:${entry.line} raw ${entry.property} value "${entry.value}" — use a radius token`,
      )
    }
    console.error(
      `\n${violations.length} violation(s). Use the vocabulary in desktop/src/styles/tokens.css (--ds-radius-micro/small/control/card/surface/full).`,
    )
    process.exit(1)
  }
  console.log(
    `style radius OK — ${files.length} stylesheets, ${skipped.length} baselined, 0 violations`,
  )
}

const invokedDirectly =
  process.argv[1] !== undefined && pathToFileURL(resolve(process.argv[1])).href === import.meta.url
if (invokedDirectly) main()
