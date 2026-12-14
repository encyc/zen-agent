import assert from 'node:assert/strict'
import { test } from 'node:test'
// Relative import with the extension, as tests/columns.test.ts does: the suite
// runs through node's type stripping, not the bundler.
import { backgroundIdOf, createChatStore, viewToNode } from '../src/state/chatStore.ts'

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

test('the live message_start maps a background result the same way', () => {
  const store = createChatStore()
  store.getState().applyEvent({
    type: 'message_start',
    message: {
      role: 'user',
      text: '<background-result job="bg_7" status="ok">…</background-result>',
      background: true,
      background_job: 'bg_7',
      background_status: 'ok',
      background_meta: 'exit 0 · 42.00s',
      background_body: 'hi',
    },
  } as never)

  const node = store.getState().nodes[0]
  assert.equal(node.kind, 'tool')
  assert.equal(node.name, 'background_result')
  assert.equal(node.args.job, 'bg_7')
})

test('a finished result folds into the card that dispatched the job', () => {
  const store = createChatStore()
  const dispatch = {
    kind: 'tool' as const,
    id: 't1',
    call_id: 'c1',
    name: 'bash',
    args_preview: '{"command":"npm test","async":true}',
    args: { command: 'npm test', async: true },
    status: 'ok' as const,
    result_text: '',
    details: { job_id: 'bg_7', status: 'running', async: true },
  }
  store.getState().loadSnapshot({
    transcript: [
      { kind: 'user', id: 'u1', text: 'go', timestamp: 1 },
      dispatch,
      { kind: 'assistant', id: 'a1', text: 'started', timestamp: 2 },
      {
        kind: 'user',
        id: 'u2',
        text: '<background-result job="bg_7"/>',
        timestamp: 3,
        background: true,
        background_job: 'bg_7',
        background_status: 'ok',
        background_meta: 'exit 0 · 42.00s',
        background_body: 'the payload',
      },
    ],
    notices: [],
    compactions: [],
  } as never)

  const nodes = store.getState().nodes
  // One card for one job: the dispatch row absorbed the outcome.
  assert.equal(nodes.filter((node) => node.kind === 'tool').length, 1)
  const card = nodes.find((node) => node.kind === 'tool')
  assert.equal(card?.resultText, 'the payload')
  assert.equal(card?.details.background_result, true)
  assert.equal(card?.details.background_meta, 'exit 0 · 42.00s')
})

test('backgroundIdOf reads subagent_id from async subagent dispatch cards', () => {
  const id = backgroundIdOf({
    kind: 'tool',
    id: 't_sub',
    callId: 'c_sub',
    name: 'subagent',
    argsPreview: '{"prompt":"go","async":true}',
    args: { prompt: 'go', async: true },
    state: 'running',
    resultText: '',
    diff: null,
    details: { subagent_id: 'sub_1', status: 'running', async: true },
  })
  assert.equal(id, 'sub_1')
})

test('a result with no dispatch on screen stays its own card', () => {
  const store = createChatStore()
  store.getState().loadSnapshot({
    transcript: [
      { kind: 'user', id: 'u1', text: 'go', timestamp: 1 },
      {
        kind: 'user',
        id: 'u2',
        text: '<background-result job="bg_9"/>',
        timestamp: 3,
        background: true,
        background_job: 'bg_9',
        background_status: 'ok',
        background_meta: '',
        background_body: 'orphan',
      },
    ],
    notices: [],
    compactions: [],
  } as never)

  const tools = store.getState().nodes.filter((node) => node.kind === 'tool')
  assert.equal(tools.length, 1)
  assert.equal(tools[0].name, 'background_result')
})
