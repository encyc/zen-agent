import { test } from 'node:test'
import assert from 'node:assert/strict'

import { deriveTimeline, focusIndexes } from '../src/trace/timeline.ts'
import type { TrajectoryCell, TrajectoryTurn } from '../src/trace/project.ts'

function cell(index: number, startedAt: number | null, durationMs: number | null): TrajectoryCell {
  return {
    index,
    kind: 'tool',
    id: `v${index}`,
    text: '',
    startedAt,
    durationMs,
    isError: false,
    ttftMs: null,
    decodingMs: null,
    turn: 1,
    usage: null,
    callId: `c${index}`,
    toolName: 'bash',
  }
}

function turns(cells: TrajectoryCell[]): TrajectoryTurn[] {
  return [{ turn: 1, groups: [{ turn: 1, cells }] }]
}

test('an empty ledger has no timeline', () => {
  assert.equal(deriveTimeline([], 'sequence'), null)
})

test('sequence mode gives every record an equal slot', () => {
  const model = deriveTimeline(turns([cell(0, 1_000, 10), cell(1, 2_000, 999)]), 'sequence')
  assert.ok(model !== null)
  assert.equal(model.spans.length, 2)
  assert.equal(model.spans[0].end - model.spans[0].start, 1)
  assert.equal(model.spans[1].end - model.spans[1].start, 1)
})

test('duration mode makes width follow the recorded duration', () => {
  const model = deriveTimeline(turns([cell(0, 1_000, 10), cell(1, 2_000, 100)]), 'duration')
  assert.ok(model !== null)
  const [short, long] = model.spans
  assert.ok(long.end - long.start > short.end - short.start)
})

test('actual mode keeps the recorded clock and its idle gaps', () => {
  const model = deriveTimeline(turns([cell(0, 1_000, 100), cell(1, 5_000, 100)]), 'actual')
  assert.ok(model !== null)
  assert.equal(model.spans[0].start, 1_000)
  assert.equal(model.spans[1].start, 5_000)
})

test('time mode closes the idle gaps between records', () => {
  const model = deriveTimeline(turns([cell(0, 1_000, 100), cell(1, 5_000, 100)]), 'time')
  assert.ok(model !== null)
  // The 3900ms pause is removed, so the second span starts where the first ended.
  assert.equal(model.spans[1].start, 1_100)
})

test('a record with no start has no span in a timed mode', () => {
  assert.equal(deriveTimeline(turns([cell(0, null, 50)]), 'time'), null)
})

test('sequence mode still shows a record with no clock', () => {
  const model = deriveTimeline(turns([cell(0, null, 50)]), 'sequence')
  assert.ok(model !== null)
  assert.equal(model.spans.length, 1)
})

test('error spans are flagged', () => {
  const bad = { ...cell(0, 1_000, 10), isError: true }
  const model = deriveTimeline(turns([bad]), 'time')
  assert.ok(model !== null)
  assert.equal(model.spans[0].isError, true)
})

test('focus selects the records overlapping the range', () => {
  const ledger = turns([cell(0, 1_000, 100), cell(1, 5_000, 100)])
  const model = deriveTimeline(ledger, 'time')
  assert.ok(model !== null)
  const picked = focusIndexes(ledger, { start: 1_000, end: 1_050 }, 'time')
  assert.deepEqual([...picked], [0])
})

test('focus on an empty range selects nothing', () => {
  const ledger = turns([cell(0, 1_000, 10)])
  assert.deepEqual([...focusIndexes(ledger, { start: 9_000, end: 9_100 }, 'time')], [])
})
