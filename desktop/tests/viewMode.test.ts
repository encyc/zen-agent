import { test } from 'node:test'
import assert from 'node:assert/strict'

import { useViewModeStore } from '../src/state/viewMode.ts'

test('an unvisited session defaults to chat', () => {
  assert.equal(useViewModeStore.getState().mode('/a.jsonl'), 'chat')
})

test('the mode is remembered per session', () => {
  useViewModeStore.getState().setMode('/a.jsonl', 'trace')
  assert.equal(useViewModeStore.getState().mode('/a.jsonl'), 'trace')
  assert.equal(useViewModeStore.getState().mode('/b.jsonl'), 'chat')
})
