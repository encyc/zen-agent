#!/usr/bin/env node
/**
 * Elevation guard for the desktop renderer.
 *
 * The colour, motion and radius guards each stop one kind of literal. This one
 * stops a shadow that is not a shadow. `box-shadow` is where a "lift this a
 * little" instinct lands: before this guard the renderer carried 189 of them —
 * a five-layer glow on every button, a thumb shadow on every selected row —
 * with nothing naming which surfaces actually float.
 *
 * A shadow means one thing here: this surface floats above another. The ladder
 * in tokens.css is closed (--ds-shadow-soft/thumb/raised/canvas/knob) and a
 * component may write only two kinds of box-shadow layer:
 *
 *   elevation  a layer with an offset or a blur — it must be a ladder token:
 *              a depth (`var(--ds-shadow-<role>)`), or one of the rim family
 *              (`var(--ds-rim…)` — the ring, the lit edge of a floating
 *              surface, the bevel of a convex part);
 *   flat       a layer with no blur that is inset or centred — a hairline
 *              ring, a focus halo, a rule, an accent bar. It offsets no
 *              darkness, so it may name any colour.
 *
 * Anything else — a literal drop shadow, a raw blur — is elevation the ladder
 * cannot see, and is reported. `tokens.css` owns the ladder and is exempt.
 *
 * Material is not elevation. A sheen, a bloom or a halo is a gradient painted
 * as a background, and a specular line is a flat inset rule — none of them is
 * a blurred box-shadow — so "this floats" stays the only thing a shadow says.
 *
 * Not in scope, on purpose: `filter: drop-shadow()` and `text-shadow`. The
 * first is the blooms' blur, which is light rather than depth; the second is
 * not used in the renderer.
 *
 * Known violations go into `BASELINE`, pinned to file/line/value with the
 * reason. They print as skipped on every run, and an entry that stops matching
 * fails the run so the list cannot rot — the same contract as the siblings.
 *
 * Usage: `pnpm lint:elevation` (from desktop/) or `node scripts/check-style-elevation.mjs`.
 */
import { readdirSync, readFileSync } from 'node:fs'
import { dirname, join, relative, resolve, sep } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
export const REPO_ROOT = resolve(here, '..')
export const SCAN_ROOT = join(REPO_ROOT, 'desktop', 'src')

/** The stylesheet that defines the ladder; a blurred layer is the point there. */
export const EXEMPT_FILES = new Set(['tokens.css'])

/** Known violations accepted for now, each with the decision it answers to.
 * @type {{file: string, line: number, value: string, reason: string}[]}
 */
export const BASELINE = []

/** One whole layer that is a ladder token: a depth, or one of the closed rim
 * family — the ring, its strong step, the lit edge, the convex part's bevel. */
const TOKEN_LAYER = /^var\(--(?:ds-shadow-[\w-]+|ds-rim(?:-lit|-strong|-metal)?)\)$/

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

/** Split a shadow into layers on the commas that are not inside a function. */
export function splitLayers(value) {
  const layers = []
  let depth = 0
  let current = ''
  for (const char of value) {
    if (char === '(') depth += 1
    if (char === ')') depth -= 1
    if (char === ',' && depth === 0) {
      layers.push(current)
      current = ''
      continue
    }
    current += char
  }
  layers.push(current)
  return layers.map((layer) => layer.trim()).filter(Boolean)
}

/**
 * Classify one box-shadow layer.
 * @returns {'none'|'token'|'flat'|'literal'} 'literal' is elevation the ladder cannot see.
 */
export function classifyLayer(layer) {
  const text = layer.trim().replace(/\s+/g, ' ')
  if (text === 'none') return 'none'
  if (TOKEN_LAYER.test(text)) return 'token'
  let rest = text
  let inset = false
  if (/^inset\b/.test(rest)) {
    inset = true
    rest = rest.replace(/^inset\s+/, '')
  }
  const lengths = /^(-?[\d.]+(?:px)?(?:\s+-?[\d.]+(?:px)?){0,3})(?:\s|$)/.exec(rest)
  if (lengths === null) return 'literal'
  const [offsetX, offsetY, blur] = lengths[1].trim().split(/\s+/).map(Number)
  // Two lengths are the offsets, three add the blur, four add a spread: a
  // missing blur is no blur.
  if ((blur ?? 0) !== 0) return 'literal'
  if (inset || (offsetX === 0 && offsetY === 0)) return 'flat'
  return 'literal'
}

/**
 * Report off-ladder shadows in one stylesheet.
 *
 * @param {string} source css text
 * @param {{file?: string, baseline?: {file: string, line: number, value: string, reason: string}[]}} options
 * @returns {{violations: {line: number, property: string, value: string}[],
 *   skipped: {line: number, property: string, value: string, reason: string}[],
 *   stale: {file: string, line: number, value: string, reason: string}[]}}
 */
export function scanElevationCss(source, { file = '', baseline = [] } = {}) {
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
      if (property !== 'box-shadow') continue
      const value = raw.trim().replace(/\s+/g, ' ')
      if (splitLayers(value).every((layer) => classifyLayer(layer) !== 'literal')) continue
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
    const result = scanElevationCss(readFileSync(absolute, 'utf8'), { file, baseline: BASELINE })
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
    console.error('\nRemove or re-point these entries in scripts/check-style-elevation.mjs BASELINE.')
    process.exit(1)
  }
  if (violations.length > 0) {
    console.error('Elevation violations:')
    for (const entry of violations) {
      console.error(
        `  ${entry.file}:${entry.line} box-shadow value "${entry.value}" — a layer with an offset or a blur must be a ladder token (--ds-shadow-*)`,
      )
    }
    console.error(
      `\n${violations.length} violation(s). Only what floats casts: pick a role in desktop/src/styles/tokens.css, or draw a flat ring/rule with no blur.`,
    )
    process.exit(1)
  }
  console.log(
    `style elevation OK — ${files.length} module stylesheets, ${skipped.length} baselined, 0 violations`,
  )
}

const invokedDirectly =
  process.argv[1] !== undefined && pathToFileURL(resolve(process.argv[1])).href === import.meta.url
if (invokedDirectly) main()
