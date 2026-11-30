#!/usr/bin/env node
/**
 * Style-reference guard for the desktop renderer.
 *
 * The colour guard forbids a raw colour, the motion guard a raw duration, the
 * radius guard a raw corner: each stops a literal from hard-coding a value the
 * vocabulary cannot reach. This one covers the opposite failure — a `var(--x)`
 * that resolves to nothing.
 *
 * CSS treats a custom property with no definition as invalid at computed-value
 * time: the declaration that used it is thrown away and the property falls back
 * to its inherited or initial value. Nothing is logged, nothing fails the
 * build, and the surface simply renders wrong. Four such names were live in this
 * renderer (`--dsw-alias-stroke-subtle`, `--dsw-alias-stroke-strong`,
 * `--dsw-alias-state-warning-primary`, `--dsw-alias-label-quaternary`): a
 * pending badge lost its amber tint and a settings panel lost its border.
 *
 * Deliberately not violations:
 *  - a reference carrying a fallback — `var(--x, #333)` degrades on purpose, so
 *    an undefined name there is a choice rather than a break;
 *  - a custom property the renderer writes at runtime (`--ds-font-scale` and
 *    friends). Those are discovered by reading the TypeScript sources for
 *    `setProperty('--x', …)` and `'--x': …` style objects, so the allowlist
 *    cannot rot the way a hand-kept one would.
 *
 * Usage: `pnpm lint:refs` (from desktop/) or `node scripts/check-style-refs.mjs`.
 */
import { readdirSync, readFileSync } from 'node:fs'
import { dirname, join, relative, resolve, sep } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
export const REPO_ROOT = resolve(here, '..')
export const SCAN_ROOT = join(REPO_ROOT, 'desktop', 'src')

/** A custom property being defined, at the start of a declaration. */
const DEFINITION = /(?:^|[{;\s])(--[\w-]+)\s*:/gm

/** A `var(--name)` reference, capturing whether it carries a fallback. */
const REFERENCE = /var\(\s*(--[\w-]+)\s*(,)?/g

/** `el.style.setProperty('--x', …)` or `style={{ '--x': … }}`. */
const RUNTIME_PROPERTY = /(?:setProperty\(\s*['"](--[\w-]+)['"]|['"](--[\w-]+)['"]\s*:)/g

function normalizePath(file) {
  return file.split(sep).join('/')
}

/** Blank comments but keep every newline, so diagnostics keep their line. */
function stripComments(source) {
  return source.replace(/\/\*[\s\S]*?\*\//g, (comment) => comment.replace(/[^\n]/g, ' '))
}

/**
 * Every custom property the stylesheets define, mapped to the file that
 * defines it. Pass every stylesheet of the app: a token is global even when it
 * is declared in one file and read in another.
 *
 * @param {{file: string, source: string}[]} entries
 * @returns {Map<string, string>}
 */
export function collectDefinitions(entries) {
  const definitions = new Map()
  for (const { file, source } of entries) {
    for (const match of stripComments(source).matchAll(DEFINITION)) {
      if (!definitions.has(match[1])) definitions.set(match[1], file)
    }
  }
  return definitions
}

/**
 * Custom properties written by the renderer at runtime, which no stylesheet
 * can define.
 *
 * @param {{file: string, source: string}[]} entries TypeScript sources
 * @returns {Set<string>}
 */
export function collectRuntimeProps(entries) {
  const props = new Set()
  for (const { source } of entries) {
    for (const match of source.matchAll(RUNTIME_PROPERTY)) {
      const name = match[1] ?? match[2]
      if (name !== undefined) props.add(name)
    }
  }
  return props
}

/**
 * Report dangling `var()` references across a set of stylesheets.
 *
 * @param {{file: string, source: string}[]} entries
 * @param {{runtimeAllowlist?: Iterable<string>}} options
 * @returns {{violations: {file: string, line: number, name: string}[],
 *   defined: number}}
 */
export function scanRefs(entries, { runtimeAllowlist = [] } = {}) {
  const definitions = collectDefinitions(entries)
  const known = new Set([...definitions.keys(), ...runtimeAllowlist])
  const violations = []
  for (const { file, source } of entries) {
    const css = stripComments(source)
    for (const match of css.matchAll(REFERENCE)) {
      if (match[2] === ',') continue // a fallback is a deliberate choice
      if (known.has(match[1])) continue
      violations.push({ file, line: css.slice(0, match.index).split('\n').length, name: match[1] })
    }
  }
  return { violations, defined: definitions.size }
}

function walk(dir, extensions) {
  return readdirSync(dir, { withFileTypes: true })
    .flatMap((entry) => {
      const path = join(dir, entry.name)
      if (entry.isDirectory()) return walk(path, extensions)
      return extensions.some((extension) => entry.name.endsWith(extension)) ? [path] : []
    })
    .sort()
}

function read(absolute) {
  return { file: normalizePath(relative(REPO_ROOT, absolute)), source: readFileSync(absolute, 'utf8') }
}

function main() {
  const sheets = walk(SCAN_ROOT, ['.css']).map(read)
  const scripts = walk(SCAN_ROOT, ['.ts', '.tsx']).map(read)
  const runtimeAllowlist = collectRuntimeProps(scripts)
  const { violations, defined } = scanRefs(sheets, { runtimeAllowlist })

  if (violations.length > 0) {
    console.error('Dangling style token references:')
    for (const entry of violations) {
      console.error(
        `  ${entry.file}:${entry.line} var(${entry.name}) — no stylesheet defines it and the renderer does not set it`,
      )
    }
    console.error(
      `\n${violations.length} reference(s) resolve to nothing. Define the token in desktop/src/styles/tokens.css or fix the name.`,
    )
    process.exit(1)
  }
  console.log(
    `style refs OK — ${sheets.length} stylesheets, ${defined} custom properties defined, ${runtimeAllowlist.size} runtime, 0 dangling`,
  )
}

const invokedDirectly =
  process.argv[1] !== undefined && pathToFileURL(resolve(process.argv[1])).href === import.meta.url
if (invokedDirectly) main()
