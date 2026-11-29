import { test } from 'node:test'
import assert from 'node:assert/strict'

import { MILLISECOND_THRESHOLD, normalizeMs } from '../src/rpc/clock.ts'
import { projectTrajectory } from '../src/trace/project.ts'
import type { TracePayload } from '../src/rpc/wire.gen.ts'

const EMPTY_TRACE: TracePayload = { runs: [], retries: [], branches: [] }

function user(timestamp: number, text = 'hi') {
  return { kind: 'user' as const, id: 'v1', text, timestamp }
}

test('normalizeMs passes milliseconds through', () => {
  assert.equal(normalizeMs(1_764_300_000_123), 1_764_300_000_123)
})

test('normalizeMs scales whole seconds', () => {
  assert.equal(normalizeMs(1_764_300_000), 1_764_300_000_000)
})

test('normalizeMs keeps null and zero', () => {
  assert.equal(normalizeMs(null), null)
  assert.equal(normalizeMs(undefined), null)
  assert.equal(normalizeMs(0), 0)
})

test('normalizeMs threshold sits between the two units', () => {
  assert.ok(1_764_300_000 < MILLISECOND_THRESHOLD)
  assert.ok(1_764_300_000_123 > MILLISECOND_THRESHOLD)
})

test('an empty session projects to no turns', () => {
  assert.deepEqual(projectTrajectory({ views: [], trace: EMPTY_TRACE }), [])
})

test('each record becomes one cell in index order', () => {
  const turns = projectTrajectory({
    views: [
      user(1_764_300_000_000),
      {
        kind: 'tool',
        id: 'v2',
        call_id: 'c1',
        name: 'bash',
        args_preview: 'ls',
        args: {},
        status: 'ok',
        progress: '',
        result_text: '',
        is_error: false,
        duration_ms: 40,
        diff: null,
        details: {},
        started_at: 1_764_300_000_500,
      },
    ],
    trace: EMPTY_TRACE,
  })

  const cells = turns.flatMap((turn) => turn.groups.flatMap((group) => group.cells))
  assert.deepEqual(cells.map((cell) => cell.index), [0, 1])
  assert.equal(cells[0].kind, 'user')
  assert.equal(cells[1].kind, 'tool')
})

test('a tool cell keeps its wall clock start and duration', () => {
  const cells = projectTrajectory({
    views: [
      {
        kind: 'tool',
        id: 'v1',
        call_id: 'c1',
        name: 'bash',
        args_preview: 'ls',
        args: {},
        status: 'ok',
        progress: '',
        result_text: '',
        is_error: false,
        duration_ms: 40,
        diff: null,
        details: {},
        started_at: 1_764_300_000_500,
      },
    ],
    trace: EMPTY_TRACE,
  }).flatMap((turn) => turn.groups.flatMap((group) => group.cells))

  assert.equal(cells[0].startedAt, 1_764_300_000_500)
  assert.equal(cells[0].durationMs, 40)
})

test('a tool cell without a start keeps a null start but its duration', () => {
  const cells = projectTrajectory({
    views: [
      {
        kind: 'tool',
        id: 'v1',
        call_id: 'c1',
        name: 'bash',
        args_preview: 'ls',
        args: {},
        status: 'ok',
        progress: '',
        result_text: '',
        is_error: false,
        duration_ms: 40,
        diff: null,
        details: {},
        started_at: null,
      },
    ],
    trace: EMPTY_TRACE,
  }).flatMap((turn) => turn.groups.flatMap((group) => group.cells))

  assert.equal(cells[0].startedAt, null)
  assert.equal(cells[0].durationMs, 40)
})

test('TTFT splits from decoding when a run and a first token are both known', () => {
  const cells = projectTrajectory({
    views: [
      {
        kind: 'assistant',
        id: 'v1',
        text: 'yo',
        skill_args: null,
        skill_body: null,
        thinking: null,
        thinking_started_at: null,
        thinking_seconds: null,
        timestamp: 1_764_300_001_000,
        steering: false,
        goal: false,
        model: 'm',
        provider: 'p',
        usage: null,
        duration_ms: 800,
        first_token_at: 1_764_300_000_200,
      },
    ],
    trace: {
      runs: [{ started_at: 1_764_300_000_000 }],
      retries: [],
      branches: [],
    },
  }).flatMap((turn) => turn.groups.flatMap((group) => group.cells))

  assert.equal(cells[0].ttftMs, 200)
  assert.equal(cells[0].decodingMs, 600)
})

test('no first token means no TTFT rather than a fake zero', () => {
  const cells = projectTrajectory({
    views: [
      {
        kind: 'assistant',
        id: 'v1',
        text: 'yo',
        skill_args: null,
        skill_body: null,
        thinking: null,
        thinking_started_at: null,
        thinking_seconds: null,
        timestamp: 1_764_300_001_000,
        steering: false,
        goal: false,
        model: 'm',
        provider: 'p',
        usage: null,
        duration_ms: 800,
        first_token_at: null,
      },
    ],
    trace: EMPTY_TRACE,
  }).flatMap((turn) => turn.groups.flatMap((group) => group.cells))

  assert.equal(cells[0].ttftMs, null)
  assert.equal(cells[0].decodingMs, 800)
})

test('a rewritten session without run records still projects flat', () => {
  const turns = projectTrajectory({
    views: [user(1_764_300_000_000), user(1_764_300_001_000, 'again')],
    trace: EMPTY_TRACE,
  })

  assert.equal(turns.length, 1)
  assert.equal(turns[0].turn, null)
  assert.equal(turns[0].groups[0].cells.length, 2)
})
