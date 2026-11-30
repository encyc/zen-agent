/** The live subagent row store: pushed patches, the snapshot they land on,
 * and the buffer that keeps the two from stepping on each other. */

import assert from 'node:assert/strict'
import { beforeEach, test } from 'node:test'
import type { SubagentEventFrame, SubagentPatch } from '../src/rpc/types.ts'
import {
  abandonSubagentSnapshot,
  applySubagentFrame,
  commitSubagentSnapshot,
  openSubagent,
  resetSubagentLive,
  setSubagentRows,
  subagentEnded,
  subagentRevision,
  subagentRows,
} from '../src/state/subagentLive.ts'

beforeEach(() => {
  resetSubagentLive()
})

function frame(callId: string, seq: number, patch: SubagentPatch): SubagentEventFrame {
  return { type: 'subagent_event', call_id: callId, seq, patch }
}

const assistant = (id: string, text: string) => ({ kind: 'assistant' as const, id, text })
const user = (id: string, text: string) => ({ kind: 'user' as const, id, text })

test('a snapshot seeds the rows a panel paints', () => {
  openSubagent('c1')
  assert.equal(subagentRows('c1'), null, 'nothing until the snapshot lands')
  commitSubagentSnapshot('c1', { transcript: [user('v1', 'go'), assistant('v2', '')] })
  assert.deepEqual(subagentRows('c1'), [user('v1', 'go'), assistant('v2', '')])
})

test('a pushed delta patches the row it names', () => {
  openSubagent('c1')
  commitSubagentSnapshot('c1', { transcript: [assistant('v1', 'he')] })
  applySubagentFrame(frame('c1', 1, { op: 'delta', id: 'v1', field: 'text', delta: 'llo' }))
  assert.deepEqual(subagentRows('c1'), [assistant('v1', 'hello')])
  assert.equal(subagentRevision('c1'), 1)
})

test('thinking deltas land in the thinking field', () => {
  openSubagent('c1')
  commitSubagentSnapshot('c1', { transcript: [assistant('v1', '')] })
  applySubagentFrame(
    frame('c1', 1, { op: 'delta', id: 'v1', field: 'thinking', delta: 'why' }),
  )
  assert.deepEqual(subagentRows('c1'), [{ ...assistant('v1', ''), thinking: 'why' }])
})

test('append, replace and drop address rows by id', () => {
  openSubagent('c1')
  commitSubagentSnapshot('c1', { transcript: [user('v1', 'go')] })
  applySubagentFrame(frame('c1', 1, { op: 'append', view: assistant('v2', '') }))
  applySubagentFrame(
    frame('c1', 2, { op: 'replace', view: assistant('v2', 'settled') }),
  )
  assert.deepEqual(subagentRows('c1'), [user('v1', 'go'), assistant('v2', 'settled')])
  applySubagentFrame(frame('c1', 3, { op: 'drop', id: 'v2' }))
  assert.deepEqual(subagentRows('c1'), [user('v1', 'go')])
})

test('patches that race a snapshot wait for it, then the snapshot wins', () => {
  openSubagent('c1')
  // In flight: the delta is newer than anything the snapshot can carry.
  applySubagentFrame(frame('c1', 2, { op: 'delta', id: 'v1', field: 'text', delta: 'llo' }))
  assert.equal(subagentRows('c1'), null)
  assert.equal(subagentRevision('c1'), 0, 'buffered patches do not count yet')
  commitSubagentSnapshot('c1', { transcript: [assistant('v1', 'he')] }, 1)
  assert.deepEqual(subagentRows('c1'), [assistant('v1', 'hello')])
})

test('a buffered patch the snapshot already contains is dropped', () => {
  openSubagent('c1')
  applySubagentFrame(frame('c1', 1, { op: 'append', view: assistant('v1', 'x') }))
  // patch_seq 1: the snapshot was taken after that patch, so replaying it
  // would stack a duplicate row.
  commitSubagentSnapshot('c1', { transcript: [assistant('v1', 'x')] }, 1)
  assert.deepEqual(subagentRows('c1'), [assistant('v1', 'x')])
})

test('a replayed append for a held row patches it instead of stacking it', () => {
  openSubagent('c1')
  applySubagentFrame(frame('c1', 2, { op: 'append', view: assistant('v1', 'settled') }))
  commitSubagentSnapshot('c1', { transcript: [assistant('v1', 'part')] }, 1)
  assert.deepEqual(subagentRows('c1'), [assistant('v1', 'settled')])
})

test('a reconcile page does not overwrite a snapshot in flight', () => {
  openSubagent('c1')
  setSubagentRows('c1', [user('v9', 'stale page')])
  assert.equal(subagentRows('c1'), null)
  commitSubagentSnapshot('c1', { transcript: [user('v1', 'go')] })
  assert.deepEqual(subagentRows('c1'), [user('v1', 'go')])
})

test('a failed snapshot keeps what the buffered patches built', () => {
  openSubagent('c1')
  applySubagentFrame(frame('c1', 1, { op: 'append', view: user('v1', 'go') }))
  abandonSubagentSnapshot('c1')
  assert.deepEqual(subagentRows('c1'), [user('v1', 'go')])
})

test('a settled child is flagged once', () => {
  openSubagent('c1')
  commitSubagentSnapshot('c1', { transcript: [user('v1', 'go')] })
  assert.equal(subagentEnded('c1'), false)
  applySubagentFrame(frame('c1', 1, { op: 'end' }))
  assert.equal(subagentEnded('c1'), true)
  openSubagent('c1')
  assert.equal(subagentEnded('c1'), false, 're-opening resets the settled flag')
})

test('closed panels do not accumulate: the oldest entry is evicted', () => {
  for (let index = 0; index < 9; index += 1) {
    const id = `c${index}`
    openSubagent(id)
    commitSubagentSnapshot(id, { transcript: [user(`v${index}`, id)] })
  }
  assert.equal(subagentRows('c0'), null)
  assert.deepEqual(subagentRows('c8'), [user('v8', 'c8')])
})

test('patches for a call id no panel opened are ignored', () => {
  applySubagentFrame(frame('ghost', 1, { op: 'end' }))
  assert.equal(subagentRows('ghost'), null)
  assert.equal(subagentEnded('ghost'), false)
})
