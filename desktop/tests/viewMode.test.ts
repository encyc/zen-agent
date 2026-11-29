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


test('a session is composable only while it is on the chat tab', () => {
  const store = useViewModeStore.getState()
  store.setMode('/c.jsonl', 'trace')
  // The trace tab is a read-only surface: an input that cannot send anything
  // must not sit under it pretending to.
  assert.equal(useViewModeStore.getState().composable('/c.jsonl'), false)
  store.setMode('/c.jsonl', 'chat')
  assert.equal(useViewModeStore.getState().composable('/c.jsonl'), true)
  assert.equal(useViewModeStore.getState().composable('/unknown.jsonl'), true)
})
