import test from 'node:test'
import assert from 'node:assert/strict'
import type { RpcClient } from '../src/rpc/client.ts'
import {
  applyRestore,
  fetchMetrics,
  fetchRestoreList,
  fetchRewind,
  fetchRunDetail,
  fetchRuns,
  fetchTools,
  fetchUsage,
} from '../src/state/historyOps.ts'
import { slashEntries } from '../src/state/slashMenu.ts'

test('historyOps routes runs, usage, tools, metrics, rewind, and restore with exact wire payloads', async () => {
  const sent: Array<Record<string, unknown>> = []
  const client = {
    send: async (payload: Record<string, unknown>) => {
      sent.push(payload)
      return { ok: true }
    },
  } as unknown as RpcClient

  await fetchRuns(client, { limit: 10, source: 'chat' })
  await fetchRunDetail(client, 'run-1')
  await fetchUsage(client)
  await fetchTools(client)
  await fetchMetrics(client, 'history', 5)
  await fetchRewind(client, 'branches')
  await fetchRestoreList(client)
  await applyRestore(client, 'run-2')

  assert.deepEqual(sent, [
    { type: 'runs', op: 'list', limit: 10, source: 'chat' },
    { type: 'runs', op: 'get', run_id: 'run-1' },
    { type: 'usage' },
    { type: 'tools' },
    { type: 'metrics', op: 'history', limit: 5 },
    { type: 'rewind', op: 'branches' },
    { type: 'restore', op: 'list' },
    { type: 'restore', op: 'apply', run_id: 'run-2' },
  ])
})

test('slashEntries completes argument values from RPC commands[].args', () => {
  const commands = [
    { name: 'sandbox', description: 'OS sandbox', args: ['status', 'auto', 'on', 'off'] },
    { name: 'mode', description: 'Approval mode', args: ['plan', 'ask', 'auto'] },
  ]
  const allArgs = slashEntries(commands, [], '/sandbox ')
  assert.deepEqual(
    allArgs.map((e) => e.name),
    ['sandbox status', 'sandbox auto', 'sandbox on', 'sandbox off'],
  )
  const filtered = slashEntries(commands, [], '/sandbox o')
  assert.deepEqual(
    filtered.map((e) => e.name),
    ['sandbox on', 'sandbox off'],
  )
})
