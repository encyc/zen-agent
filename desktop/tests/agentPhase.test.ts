/** The agent's phases: read from the active tool, never inferred from timing. */

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { activeTool, agentPhase } from '../src/ui/agentPhase.ts'

test('a phase names the kind of thing the active tool does', () => {
  assert.equal(agentPhase({ name: 'read_file' }), 'gathering')
  assert.equal(agentPhase({ name: 'grep' }), 'gathering')
  assert.equal(agentPhase({ name: 'web_search' }), 'gathering')
  assert.equal(agentPhase({ name: 'edit_file' }), 'editing')
  assert.equal(agentPhase({ name: 'write_file' }), 'editing')
  assert.equal(agentPhase({ name: 'bash' }), 'executing')
  assert.equal(agentPhase({ name: 'wait' }), 'executing')
})

test('between tools the agent is thinking, and the task list is thinking too', () => {
  assert.equal(agentPhase(null), 'thinking')
  assert.equal(agentPhase(undefined), 'thinking')
  assert.equal(agentPhase({ name: 'todo' }), 'thinking')
})

test('a tool nobody here knows is something executing, which is all that is true of it', () => {
  assert.equal(agentPhase({ name: 'mcp__docs__search' }), 'executing')
  // A helper at work is executing from the outside, whatever it does inside.
  assert.equal(agentPhase({ name: 'subagent' }), 'executing')
})

test('the active tool is the first call still running, in request order', () => {
  const done = { name: 'grep', state: 'ok' }
  const slow = { name: 'bash', state: 'running' }
  const later = { name: 'edit_file', state: 'running' }
  assert.equal(activeTool([]), undefined)
  assert.equal(activeTool([done]), undefined)
  assert.equal(activeTool([done, slow, later]), slow)
})
