import assert from 'node:assert/strict'
import { beforeEach, test } from 'node:test'
import { useAutomationsSelection } from '../src/state/automationsSelection.ts'

beforeEach(() => {
  useAutomationsSelection.getState().close()
})

test('a row pick names a task, and the create key names the form', () => {
  useAutomationsSelection.getState().openTask('a_1')
  assert.deepEqual(useAutomationsSelection.getState().selection, {
    kind: 'task',
    taskId: 'a_1',
  })

  useAutomationsSelection.getState().startCreate('standup')
  assert.deepEqual(useAutomationsSelection.getState().selection, {
    kind: 'new',
    templateId: 'standup',
  })
})

test('a blank create carries no template, and close empties the center', () => {
  useAutomationsSelection.getState().startCreate()
  assert.deepEqual(useAutomationsSelection.getState().selection, {
    kind: 'new',
    templateId: undefined,
  })

  useAutomationsSelection.getState().close()
  assert.equal(useAutomationsSelection.getState().selection, null)
})
