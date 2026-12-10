/** A compaction is not a turn: the composer must say so instead of showing
 * the ordinary "running" line, and it must stay cancellable. */

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const here = dirname(fileURLToPath(import.meta.url))
const read = (rel: string) => readFileSync(join(here, '..', 'src', rel), 'utf8')

test('the composer reads status.compacting', () => {
  const bar = read('ui/composer/InputBar.tsx')
  assert.match(bar, /status\?\.compacting === true/)
})

test('a compaction gets its own placeholder, not the running one', () => {
  const bar = read('ui/composer/InputBar.tsx')
  assert.match(bar, /composer\.placeholder\.compacting/)
})

test('a compaction counts as busy, so Esc still cancels it', () => {
  const bar = read('ui/composer/InputBar.tsx')
  // The busy flag must be derived from the compaction too, not only from
  // the store: the stop affordance and Esc both hang off it.
  assert.match(bar, /const busy = [^;]*compacting/)
})

test('the command card says it is compacting while pending', () => {
  const aux = read('ui/chat/AuxRows.tsx')
  assert.match(aux, /pending/)
  assert.match(aux, /composer\.placeholder\.compacting/)
})
