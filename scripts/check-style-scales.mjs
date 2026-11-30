#!/usr/bin/env node
/**
 * Scale guard for the desktop renderer.
 *
 * The colour, motion and radius guards each stop one kind of literal. This one
 * covers the three ladders that had no guard at all, and the numbers say why:
 * 1,019 raw spacing lengths, 93 raw font sizes and 23 raw z-index values, each
 * a decision the shared vocabulary could not see.
 *
 * Four concerns, one pass:
 *   spacing  `padding`/`margin`/`gap` and their long-hands   -> --ds-space-<px>
 *   type     `font-size`                                     -> --ds-font-<px>
 *   leading  `line-height`                                   -> --ds-leading-<role>
 *   layer    `z-index`                                       -> --ds-z-<role>
 *
 * Deliberately not violations:
 *  - `0` and `0px` — a flush edge has no length;
 *  - `auto`, percentages and keywords — not a rung's business;
 *  - a unitless line-height — the factor is the target for `leading`, not drift;
 *  - a px literal inside `var(...)` — only the fallback of a token;
 *  - the palette stylesheets, which own the ladders.
 *
 * Known violations go into `BASELINE`, pinned to file/line/concern/value with
 * the reason, printed as skipped on every run; an entry that stops matching
 * fails the run so the list cannot rot — the same contract as the siblings.
 *
 * Usage: `pnpm lint:scales` (from desktop/) or `node scripts/check-style-scales.mjs`.
 */
import { readdirSync, readFileSync } from 'node:fs'
import { dirname, join, relative, resolve, sep } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
export const REPO_ROOT = resolve(here, '..')
export const SCAN_ROOT = join(REPO_ROOT, 'desktop', 'src')

/** The stylesheets that define the ladders; a number belongs there. */
export const EXEMPT_FILES = new Set(['tokens.css', 'themes.css', 'base.css'])

/**
 * Known violations accepted for now, each with the decision it answers to.
 * @type {{file: string, line: number, concern: string, value: string, reason: string}[]}
 */
export const BASELINE = [
  {
    file: 'desktop/src/ui/rightbar/FileTypeBadge.module.css',
    line: 11,
    concern: 'type',
    value: '8px',
    reason:
      'one glyph in a 16x14 box is pictogram geometry rather than text; --ds-font-11 overflows the box',
  },
  {
    file: 'desktop/src/ui/automations/AutomationsPage.module.css',
    line: 90,
    concern: 'type',
    value: '9px',
    reason: 'a status dot sized as a glyph, not a text rung',
  },
  {
    file: 'desktop/src/ui/chat/ToolRowView.module.css',
    line: 251,
    concern: 'leading',
    value: '16px',
    reason: 'line-height for a code block whose font-size comes from the code context, not this rule',
  },
  {
    file: 'desktop/src/ui/chat/ToolRowView.module.css',
    line: 313,
    concern: 'leading',
    value: '16px',
    reason: 'line-height for a code block whose font-size comes from the code context, not this rule',
  },
  {
    file: 'desktop/src/ui/chat/AssistantNodeView.module.css',
    line: 141,
    concern: 'leading',
    value: '17px',
    reason: 'line-height for a code block whose font-size comes from the code context, not this rule',
  },
  {
    file: 'desktop/src/ui/chat/AssistantNodeView.module.css',
    line: 207,
    concern: 'leading',
    value: '19px',
    reason: 'line-height for a code block whose font-size comes from the code context, not this rule',
  },
  {
    file: 'desktop/src/ui/rightbar/FilesPanel.module.css',
    line: 208,
    concern: 'leading',
    value: '19px',
    reason: 'line-height for a code block whose font-size comes from the code context, not this rule',
  },
  {
    file: 'desktop/src/ui/rightbar/DiffBlock.module.css',
    line: 26,
    concern: 'leading',
    value: '17px',
    reason: 'line-height for a code block whose font-size comes from the code context, not this rule',
  },
  {
    file: 'desktop/src/ui/chat/ConversationMinimap.module.css',
    line: 16,
    concern: 'spacing',
    value: 'clamp(0px, calc(var(--ds-space-4) - var(--dash-count, 1) * 0.05px), var(--ds-space-2))',
    reason: 'a sub-pixel step inside clamp(); the gap shrinks per dash, so 0.05px is arithmetic, not rhythm',
  },
  {
    file: 'desktop/src/ui/composer/ComposerPlate.module.css',
    line: 32,
    concern: 'leading',
    value: 'calc(24px + var(--dsh-content-font-delta, 0px))',
    reason:
      'prose leading derived from the content-font delta: 24px is the base of a calc, and at the default 14px body it lands at 1.71 — looser than any interface rung on purpose',
  },
]

/** The spacing long-hands, including the logical block/inline axes. */
const SPACING_PROPERTY =
  /^(?:padding|margin|gap|row-gap|column-gap)(?:-(?:top|right|bottom|left|block|inline)(?:-(?:start|end))?)?$/

/**
 * @typedef {{name: string, ladder: string, property: RegExp, raw: RegExp}} Concern
 */

/** The four scales, each with the ladder it points at and what counts as raw. */
export const CONCERNS = [
  { name: 'spacing', ladder: '--ds-space-', property: SPACING_PROPERTY, raw: /(?<![\w.-])\d+(?:\.\d+)?px/ },
  { name: 'type', ladder: '--ds-font-', property: /^font-size$/, raw: /(?<![\w.-])\d+(?:\.\d+)?px/ },
  { name: 'leading', ladder: '--ds-leading-', property: /^line-height$/, raw: /(?<![\w.-])\d+(?:\.\d+)?px/ },
  { name: 'layer', ladder: '--ds-z-', property: /^z-index$/, raw: /(?<![\w.-])-?\d+(?![\w.%)])/ },
]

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
 * Drop every `var(...)` span, walking parentheses so the close that ends a call
 * is the one balancing its open — a fallback can itself hold a calc or a var.
 */
function stripVar(value) {
  let out = ''
  let rest = value
  for (;;) {
    const at = rest.toLowerCase().indexOf('var(')
    if (at === -1) return out + rest
    out += rest.slice(0, at)
    let depth = 0
    let index = at + 3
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

/** True when the value still carries a length a rung should have named. */
function hasRaw(concern, value) {
  if (concern.name === 'layer') {
    if (/^\s*(?:auto|0)\s*$/.test(value)) return false
    return concern.raw.test(stripVar(value))
  }
  // `0` and `0px` are a flush edge, not a length.
  const rest = stripVar(value).replace(/(?<![\w.-])0px\b/g, ' ')
  if (/^\s*(?:auto|none|normal)\s*$/.test(rest)) return false
  return concern.raw.test(rest)
}

/**
 * Report off-ladder values in one stylesheet.
 *
 * @param {string} source css text
 * @param {{file?: string, baseline?: {file: string, line: number, concern: string, value: string, reason: string}[]}} options
 * @returns {{violations: {line: number, concern: string, property: string, value: string}[],
 *   skipped: {line: number, concern: string, value: string, reason: string}[],
 *   stale: {file: string, line: number, concern: string, value: string, reason: string}[]}}
 */
export function scanScalesCss(source, { file = '', baseline = [] } = {}) {
  const result = { violations: [], skipped: [], stale: [] }
  const wanted = normalizePath(file)
  const entries = baseline.filter((entry) => normalizePath(entry.file) === wanted)
  if (isExemptFile(file)) {
    result.stale = entries
    return result
  }

  const matched = new Set()
  // Keep newlines so diagnostics carry the source line number.
  const css = source.replace(/\/\*[\s\S]*?\*\//g, (comment) => comment.replace(/[^\n]/g, ' '))

  for (const rule of css.matchAll(RULE)) {
    for (const declaration of rule[2].matchAll(DECLARATION)) {
      const [, property, raw] = declaration
      const concern = CONCERNS.find((candidate) => candidate.property.test(property))
      if (concern === undefined) continue
      const value = raw.trim().replace(/\s+/g, ' ')
      if (!hasRaw(concern, value)) continue
      const offset = rule.index + rule[1].length + 1 + declaration.index
      const line = css.slice(0, offset).split('\n').length
      const known = entries.find(
        (entry) =>
          entry.line === line &&
          entry.concern === concern.name &&
          entry.value === value &&
          !matched.has(entry),
      )
      if (known !== undefined) {
        matched.add(known)
        result.skipped.push({ line, concern: concern.name, value, reason: known.reason })
      } else {
        result.violations.push({ line, concern: concern.name, property, value })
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
    const result = scanScalesCss(readFileSync(absolute, 'utf8'), { file, baseline: BASELINE })
    violations.push(...result.violations.map((entry) => ({ file, ...entry })))
    skipped.push(...result.skipped.map((entry) => ({ file, ...entry })))
    stale.push(...result.stale)
  }

  if (skipped.length > 0) {
    console.log('Baseline violations skipped:')
    for (const entry of skipped) {
      console.log(`  ${entry.file}:${entry.line} ${entry.concern} ${entry.value} — ${entry.reason}`)
    }
  }
  if (stale.length > 0) {
    console.error('Stale baseline entries (the violation is fixed or the line moved):')
    for (const entry of stale) {
      console.error(`  ${entry.file}:${entry.line} ${entry.concern} ${entry.value} — ${entry.reason}`)
    }
    console.error('\nRemove or re-point these entries in scripts/check-style-scales.mjs BASELINE.')
    process.exit(1)
  }
  if (violations.length > 0) {
    console.error('Scale violations:')
    for (const entry of violations) {
      const ladder = CONCERNS.find((concern) => concern.name === entry.concern)?.ladder ?? ''
      console.error(
        `  ${entry.file}:${entry.line} raw ${entry.property} "${entry.value}" — use a ${entry.concern} rung (${ladder}*)`,
      )
    }
    console.error(`\n${violations.length} violation(s). The ladders live in desktop/src/styles/tokens.css.`)
    process.exit(1)
  }
  console.log(
    `style scales OK — ${files.length} stylesheets, ${skipped.length} baselined, 0 violations`,
  )
}

const invokedDirectly =
  process.argv[1] !== undefined && pathToFileURL(resolve(process.argv[1])).href === import.meta.url
if (invokedDirectly) main()
