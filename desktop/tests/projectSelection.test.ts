/** Master/detail selection for the settings project page. Run with
 * `node --test tests/projectSelection.test.ts`. */

import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  defaultSelection,
  resolveBrowse,
  resolveSelection,
} from '../src/state/projectSelection.ts'
import type { ProjectRowData } from '../src/state/projectRows.ts'

const row = (path: string, root: string): ProjectRowData => ({
  path,
  root,
  name: path.split('/').pop() ?? path,
  registered: false,
  stat: { sessions: 0, last: 0 },
  archived: 0,
})

const ROWS = [row('/w/a', '/w/a'), row('/w/b', '/w/b'), row('/w/c', '/w/c')]

test('nothing to select when there are no projects', () => {
  assert.equal(defaultSelection([], '/w/a'), null)
})

test('the open project is selected first, by path or by root', () => {
  assert.equal(defaultSelection(ROWS, '/w/b'), '/w/b')
  assert.equal(defaultSelection(ROWS, null), '/w/a')
})

test('a registered subfolder selects by its own path, not its root', () => {
  const rows = [row('/w/a', '/w/a'), row('/w/a/src', '/w/a')]
  assert.equal(defaultSelection(rows, '/w/a/src'), '/w/a/src')
})

test('a picked row survives a re-render', () => {
  assert.equal(resolveSelection(ROWS, '/w/c', '/w/a'), '/w/c')
})

test('a deleted row falls back instead of leaving an empty pane', () => {
  assert.equal(resolveSelection(ROWS, '/w/gone', '/w/b'), '/w/b')
  assert.equal(resolveSelection([], '/w/a', '/w/a'), null)
})

test('backing out of the detail shows the index again', () => {
  const { selected, showIndex } = resolveBrowse(ROWS, { kind: 'index' }, '/w/b')
  assert.equal(showIndex, true)
  assert.equal(selected, '/w/b', 'the open project stays highlighted')
})

test('picking a row hides the index on the narrow layout', () => {
  const { selected, showIndex } = resolveBrowse(
    ROWS,
    { kind: 'row', path: '/w/c' },
    '/w/b',
  )
  assert.equal(showIndex, false)
  assert.equal(selected, '/w/c')
})

test('a row picked then deleted resolves back to the default', () => {
  const { selected } = resolveBrowse(
    ROWS,
    { kind: 'row', path: '/w/gone' },
    '/w/b',
  )
  assert.equal(selected, '/w/b')
})
