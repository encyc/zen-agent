/** Streaming delta coalescer: batches consecutive text_delta / thinking_delta
 * frames per target until the next animation frame while preserving strict
 * ordering ahead of every non-delta boundary. */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createDeltaCoalescer } from '../src/state/deltaCoalescer.ts'
import type { AgentEventFrame } from '../src/rpc/types.ts'

function deltaEvent(kind: 'text_delta' | 'thinking_delta', delta: string): AgentEventFrame {
  return { type: 'message_update', assistant_event: { type: kind, delta } }
}

function manualScheduler() {
  const queue: (() => void)[] = []
  return {
    schedule(cb: () => void) {
      queue.push(cb)
    },
    tick() {
      const pending = queue.splice(0, queue.length)
      for (const cb of pending) cb()
    },
    pendingCount() {
      return queue.length
    },
  }
}

test('batches consecutive text_delta events into one delivery per frame', () => {
  const delivered: [string, AgentEventFrame][] = []
  const sched = manualScheduler()
  const coalescer = createDeltaCoalescer((target, event) => delivered.push([target, event]), sched.schedule)

  coalescer.enqueue('primary', deltaEvent('text_delta', 'Hel'))
  coalescer.enqueue('primary', deltaEvent('text_delta', 'lo '))
  coalescer.enqueue('primary', deltaEvent('text_delta', 'world'))

  assert.equal(delivered.length, 0)
  assert.equal(sched.pendingCount(), 1)

  sched.tick()
  assert.equal(delivered.length, 1)
  assert.equal(delivered[0]?.[0], 'primary')
  assert.equal(delivered[0]?.[1].assistant_event?.delta, 'Hello world')
})

test('flushes buffered deltas synchronously before any non-delta event or kind switch', () => {
  const delivered: [string, AgentEventFrame][] = []
  const sched = manualScheduler()
  const coalescer = createDeltaCoalescer((target, event) => delivered.push([target, event]), sched.schedule)

  coalescer.enqueue('primary', deltaEvent('thinking_delta', 'plan '))
  coalescer.enqueue('primary', deltaEvent('thinking_delta', 'step 1'))
  // Switching from thinking_delta to text_delta flushes thinking first.
  coalescer.enqueue('primary', deltaEvent('text_delta', 'answer'))
  assert.equal(delivered.length, 1)
  assert.equal(delivered[0]?.[1].assistant_event?.type, 'thinking_delta')
  assert.equal(delivered[0]?.[1].assistant_event?.delta, 'plan step 1')

  // A non-delta event flushes the pending text_delta immediately before itself.
  coalescer.enqueue('primary', { type: 'message_end', message: { role: 'assistant', text: 'answer' } })
  assert.equal(delivered.length, 3)
  assert.equal(delivered[1]?.[1].assistant_event?.type, 'text_delta')
  assert.equal(delivered[1]?.[1].assistant_event?.delta, 'answer')
  assert.equal(delivered[2]?.[1].type, 'message_end')
})

test('isolates buffered deltas across primary and pane targets', () => {
  const delivered: [string, AgentEventFrame][] = []
  const sched = manualScheduler()
  const coalescer = createDeltaCoalescer((target, event) => delivered.push([target, event]), sched.schedule)

  coalescer.enqueue('primary', deltaEvent('text_delta', 'A1'))
  coalescer.enqueue('/work/pane.jsonl', deltaEvent('text_delta', 'B1'))
  coalescer.enqueue('primary', deltaEvent('text_delta', 'A2'))
  coalescer.enqueue('/work/pane.jsonl', deltaEvent('text_delta', 'B2'))

  sched.tick()
  assert.deepEqual(
    delivered.map(([target, event]) => [target, event.assistant_event?.delta]),
    [
      ['primary', 'A1A2'],
      ['/work/pane.jsonl', 'B1B2'],
    ],
  )
})

test('delivers synchronously when scheduler is null (headless/Node test default)', () => {
  const delivered: [string, AgentEventFrame][] = []
  const coalescer = createDeltaCoalescer((target, event) => delivered.push([target, event]), null)

  coalescer.enqueue('primary', deltaEvent('text_delta', 'now'))
  assert.equal(delivered.length, 1)
  assert.equal(delivered[0]?.[1].assistant_event?.delta, 'now')
})

test('clear(target) drops buffered deltas for one target without affecting siblings', () => {
  const delivered: [string, AgentEventFrame][] = []
  const sched = manualScheduler()
  const coalescer = createDeltaCoalescer((target, event) => delivered.push([target, event]), sched.schedule)

  coalescer.enqueue('primary', deltaEvent('text_delta', 'stale-session-A'))
  coalescer.enqueue('pane-B', deltaEvent('text_delta', 'keep-pane-B'))
  assert.equal(coalescer.hasPending('primary'), true)

  coalescer.clear('primary')
  assert.equal(coalescer.hasPending('primary'), false)
  assert.equal(coalescer.hasPending('pane-B'), true)

  sched.tick()
  assert.deepEqual(
    delivered.map(([target, event]) => [target, event.assistant_event?.delta]),
    [['pane-B', 'keep-pane-B']],
  )
})
