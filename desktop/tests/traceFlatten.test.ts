import { test } from 'node:test'
import assert from 'node:assert/strict'

import { flattenTurns } from '../src/trace/flatten.ts'
import type { TrajectoryCell, TrajectoryTurn } from '../src/trace/project.ts'

function cell(index: number, turn: number | null = 1): TrajectoryCell {
  return {
    index,
    kind: 'tool',
    id: `v${index}`,
    text: 'x',
    startedAt: 1_000,
    durationMs: 10,
    isError: false,
    ttftMs: null,
    decodingMs: null,
    turn,
    usage: null,
    callId: `c${index}`,
    toolName: 'bash',
  }
}

function ledger(cells: TrajectoryCell[]): TrajectoryTurn[] {
  return [{ turn: 1, groups: [{ turn: 1, cells }] }]
}

test('an empty ledger flattens to no rows', () => {
  assert.deepEqual(flattenTurns([], { collapsedTurns: new Set(), collapsedCalls: new Set() }), [])
})

test('an expanded turn yields its header and every cell', () => {
  const rows = flattenTurns(ledger([cell(0), cell(1)]), {
    collapsedTurns: new Set(),
    collapsedCalls: new Set(),
  })
  assert.equal(rows.filter((row) => row.kind === 'header').length, 1)
  assert.equal(rows.filter((row) => row.kind === 'cell').length, 2)
})

test('a collapsed turn keeps its header and hides its cells', () => {
  const rows = flattenTurns(ledger([cell(0), cell(1)]), {
    collapsedTurns: new Set([1]),
    collapsedCalls: new Set(),
  })
  assert.equal(rows.filter((row) => row.kind === 'header').length, 1)
  assert.equal(rows.filter((row) => row.kind === 'cell').length, 0)
})

test('rows carry their snapshot index so the view can select them', () => {
  const rows = flattenTurns(ledger([cell(0), cell(1)]), {
    collapsedTurns: new Set(),
    collapsedCalls: new Set(),
  })
  const indexes = rows.flatMap((row) => (row.kind === 'cell' ? [row.cell.index] : []))
  assert.deepEqual(indexes, [0, 1])
})

test('a session with no run records still yields a flat list', () => {
  const turns: TrajectoryTurn[] = [
    { turn: null, groups: [{ turn: null, cells: [cell(0, null), cell(1, null)] }] },
  ]
  const rows = flattenTurns(turns, { collapsedTurns: new Set(), collapsedCalls: new Set() })
  assert.equal(rows.filter((row) => row.kind === 'cell').length, 2)
  assert.equal(rows.filter((row) => row.kind === 'header').length, 1)
})
