#!/usr/bin/env node
/**
 * Colour-mix guard for the desktop renderer.
 *
 * Every colour the renderer derives is a `color-mix()`, and a mix is only
 * predictable if it names its interpolation space. Left to itself the renderer
 * used two: 166 mixes in srgb and 113 in oklab, so a "10% tint" read at one
 * strength on one line and another on the next, with nothing to say which was
 * intended.
 *
 * This scans every stylesheet — the palette files included, because that is
 * where most mixes live — and requires one space: `color-mix(in oklab, …)`.
 *
 * Why oklab, and not the polar space a palette generator would reach for: a
 * near-neutral colour has no stable hue, so `oklch` carries `none` for it and
 * the mix renders at hue 0. Tried once on this palette, a dark surface came
 * out brown. OKLab is rectangular — lightness, and two opponent axes — so a
 * neutral steps through neutrals, and a tint of the same ratio reads with the
 * same strength everywhere. (A mix with `transparent` is the same colour at
 * that alpha in any space; the space only matters when two colours meet.)
 *
 * There is no BASELINE: the rename is mechanical, so a violation is always a
 * typo or a paste, never a decision.
 *
 * Usage: `pnpm lint:mix` (from desktop/) or `node scripts/check-style-mix.mjs`.
 */
import { readdirSync, readFileSync } from 'node:fs'
import { dirname, join, relative, resolve, sep } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
export const REPO_ROOT = resolve(here, '..')
export const SCAN_ROOT = join(REPO_ROOT, 'desktop', 'src')

/** The one interpolation space a mix may name. */
export const SPACE = 'oklab'

/** `color-mix(`, then whatever the author wrote before the first operand. */
const MIX = /color-mix\(\s*([^;{}]*)/gi

function normalizePath(file) {
  return file.split(sep).join('/')
}

/**
 * Report mixes that do not name the house space.
 * @param {string} source css text
 * @returns {{line: number, space: string}[]}
 */
export function scanMixCss(source) {
  const violations = []
  // Keep newlines so diagnostics carry the source line number.
  const css = source.replace(/\/\*[\s\S]*?\*\//g, (comment) => comment.replace(/[^\n]/g, ' '))
  for (const match of css.matchAll(MIX)) {
    const space = /^\s*in\s+([\w-]+)\s*,/.exec(match[1])
    if (space !== null && space[1].toLowerCase() === SPACE) continue
    violations.push({
      line: css.slice(0, match.index).split('\n').length,
      space: space === null ? '(none)' : space[1],
    })
  }
  return violations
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
  let mixes = 0
  const violations = []
  for (const absolute of files) {
    const source = readFileSync(absolute, 'utf8')
    const found = scanMixCss(source)
    mixes += source.match(/color-mix\(/gi)?.length ?? 0
    for (const entry of found) {
      violations.push({ file: normalizePath(relative(REPO_ROOT, absolute)), ...entry })
    }
  }

  if (violations.length > 0) {
    console.error('Colour-mix violations:')
    for (const entry of violations) {
      console.error(
        `  ${entry.file}:${entry.line} color-mix(in ${entry.space}, …) — mix in ${SPACE}`,
      )
    }
    console.error(`\n${violations.length} violation(s). One space: color-mix(in ${SPACE}, …).`)
    process.exit(1)
  }
  console.log(`style mix OK — ${files.length} stylesheets, ${mixes} mixes, all in ${SPACE}`)
}

const invokedDirectly =
  process.argv[1] !== undefined && pathToFileURL(resolve(process.argv[1])).href === import.meta.url
if (invokedDirectly) main()
