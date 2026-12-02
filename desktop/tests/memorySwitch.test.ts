/** The memory switch, GUI side: the panel reflects the server's resolved state
 * including its provenance, and the off state is explained rather than shown
 * as an empty library (an existing project keeps its notes on disk).
 * Run with `node --test tests/memorySwitch.test.ts`. */

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { describeMemoryState } from '../src/state/memorySwitch.ts'

test('a project config that enables memory reads as on, with config provenance', () => {
  const view = describeMemoryState({ enabled: true, source: 'project', entries: 3 })
  assert.equal(view.on, true)
  assert.equal(view.sourceKey, 'settings.memorySource.project')
  assert.equal(view.entries, 3)
  assert.equal(view.notice, null)
})

test('a local override is labelled as such, not as the project default', () => {
  const view = describeMemoryState({ enabled: false, source: 'pref', entries: 22 })
  assert.equal(view.on, false)
  assert.equal(view.sourceKey, 'settings.memorySource.pref')
  assert.equal(view.notice, 'settings.memoryOffWithEntries')
})

test('an untouched project needs no notice', () => {
  const view = describeMemoryState({ enabled: false, source: 'default', entries: 0 })
  assert.equal(view.notice, null)
  assert.equal(view.sourceKey, 'settings.memorySource.default')
})

test('an unknown source falls back to the default label instead of a raw key', () => {
  const view = describeMemoryState({ enabled: true, source: 'future-layer', entries: 1 })
  assert.equal(view.sourceKey, 'settings.memorySource.default')
})

test('the side panel asks for its own wording, so the notice can name the source', () => {
  const view = describeMemoryState(
    { enabled: false, source: 'pref', entries: 4 },
    'panel.memory.offNotice',
  )
  assert.equal(view.notice, 'panel.memory.offNotice')
})
