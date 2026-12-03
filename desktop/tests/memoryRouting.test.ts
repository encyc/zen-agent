/** The memory switch must keep the project the caller named.
 *
 * `RpcClient.send` stamps every routed request with the active project so a
 * slot can serve it. That stamp silently retargeted the per-project memory
 * ops: the settings page asked for each project in turn and every answer was
 * the open project's, so the switch hung on "reading…".
 * Run with `node --test tests/memoryRouting.test.ts`. */

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { PROJECT_OVERRIDE_EXEMPT } from '../src/rpc/client.ts'

test('the memory switch is exempt from the active-project stamp', () => {
  assert.equal(PROJECT_OVERRIDE_EXEMPT.has('memory_state'), true)
  assert.equal(PROJECT_OVERRIDE_EXEMPT.has('memory_set'), true)
})

test('ordinary routed ops still get the active project', () => {
  assert.equal(PROJECT_OVERRIDE_EXEMPT.has('memory'), false)
  assert.equal(PROJECT_OVERRIDE_EXEMPT.has('fs_list'), false)
})
