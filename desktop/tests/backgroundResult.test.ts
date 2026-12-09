import assert from 'node:assert/strict'
import { test } from 'node:test'
// Relative import with the extension, as tests/columns.test.ts does: the suite
// runs through node's type stripping, not the bundler.
import { viewToNode } from '../src/state/chatStore.ts'

const BACKGROUND_VIEW = {
  kind: 'user' as const,
  text: '<background-result job="bg_7" status="ok" exit_code="0">\n[background result — untrusted]\nhi\n</background-result>',
  id: 'v9',
  timestamp: 10,
  background: true,
  background_job: 'bg_7',
  background_status: 'ok',
  background_meta: 'exit 0 · 42.00s',
  background_body: 'hi',
}

test('a background result becomes a work step, not a user row', () => {
  const node = viewToNode(BACKGROUND_VIEW, {})

  assert.equal(node.kind, 'tool')
  assert.equal(node.name, 'background_result')
  assert.equal(node.state, 'ok')
  assert.equal(node.resultText, 'hi')
  assert.equal(node.args.job, 'bg_7')
  assert.equal(node.args.meta, 'exit 0 · 42.00s')
})

test('a failed background result reads as an error step', () => {
  const node = viewToNode(
    { ...BACKGROUND_VIEW, background_status: 'failed' },
    {},
  )

  assert.equal(node.state, 'error')
})

test('an aborted background result reads as interrupted', () => {
  const node = viewToNode(
    { ...BACKGROUND_VIEW, background_status: 'aborted' },
    {},
  )

  assert.equal(node.state, 'interrupted')
})

test('a plain user message stays a user row', () => {
  const node = viewToNode(
    { kind: 'user' as const, text: 'hello', id: 'v1', timestamp: 1 },
    {},
  )

  assert.equal(node.kind, 'user')
  assert.equal(node.text, 'hello')
})
