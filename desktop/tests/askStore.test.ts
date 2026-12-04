import assert from 'node:assert/strict'
import { test } from 'node:test'
import { emptyAskDraft } from '../src/state/askDraft.ts'
import { useAskStore } from '../src/state/stores.ts'

test('clear empties the queue and the drafts', () => {
  const ask = { requestId: 'r1', questions: [] }
  useAskStore.getState().push(ask)
  useAskStore.getState().setDraft('r1', emptyAskDraft([]))
  useAskStore.getState().clear()
  const state = useAskStore.getState()
  assert.deepEqual(state.queue, [])
  assert.deepEqual(state.drafts, {})
})
