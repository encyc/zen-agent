import assert from 'node:assert/strict'
import { test } from 'node:test'

import { summaryFor } from '../src/ui/chat/toolSummary.ts'

test('subagent_control summary uses action and id', () => {
  assert.equal(
    summaryFor({
      name: 'subagent_control',
      args: { action: 'steer', id: 'sub_3', message: 'focus' },
      argsPreview: '...',
    }),
    'steer · sub_3',
  )
  assert.equal(
    summaryFor({
      name: 'subagent_control',
      args: { action: 'list' },
      argsPreview: '...',
    }),
    'list',
  )
})
