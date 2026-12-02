/** The rail bookkeeping behind deleting a project: which entries a delete
 * drops, and which project the shell switches to first when the doomed
 * project is the one on screen. */

import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  nextProjectTarget,
  projectEntriesToForget,
} from '../src/state/projectOpsSlice.ts'

test('forgetting a project drops its entry, the root and sub-registrations', () => {
  const entries = [{ path: '/w/p' }, { path: '/w/p/src' }, { path: '/w/q' }]
  assert.deepEqual(projectEntriesToForget(entries, '/w/p/src', '/w/p'), ['/w/p', '/w/p/src'])
})

test('a sibling sharing a prefix is kept', () => {
  assert.deepEqual(projectEntriesToForget([{ path: '/w/p2' }], '/w/p', '/w/p'), [])
})

test('the switch target is the first rail entry that is not this project', () => {
  const entries = [{ path: '/w/p' }, { path: '/w/p/src' }, { path: '/w/q' }]
  assert.equal(nextProjectTarget(entries, '/w/p/src', '/w/p'), '/w/q')
  assert.equal(nextProjectTarget([{ path: '/w/p' }], '/w/p', '/w/p'), null)
})
