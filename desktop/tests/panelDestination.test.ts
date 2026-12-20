import assert from 'node:assert/strict'
import { test } from 'node:test'
import { panelDestination } from '../src/ui/panelDestination.ts'

test('the panel follows the rail: each destination names its own list', () => {
  assert.equal(panelDestination('automations'), 'automations')
  assert.equal(panelDestination('bot'), 'bot')
})

test('a view that is not a destination leaves the panel on the sessions', () => {
  // The conversation is the sessions' own view.
  assert.equal(panelDestination('chat'), 'chat')
  // Settings is opened from the rail's foot; the panel does not follow it.
  assert.equal(panelDestination('settings'), 'chat')
  assert.equal(panelDestination(''), 'chat')
})
