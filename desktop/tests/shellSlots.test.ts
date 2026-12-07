import assert from 'node:assert/strict'
import { test } from 'node:test'
import { _useBridge, RpcClient, type Bridge } from '../src/rpc/client.ts'
import {
  filterBuiltinIds,
  mergeExtensionItems,
  resolveText,
} from '../src/shell/filter.ts'

test('filterBuiltinIds trims coding tabs when allowlist is given', () => {
  const builtins = [
    { kind: 'git' },
    { kind: 'files' },
    { kind: 'memory' },
    { kind: 'terminal' },
    { kind: 'browser' },
  ]
  assert.deepEqual(filterBuiltinIds(builtins, undefined), builtins)
  assert.deepEqual(
    filterBuiltinIds(builtins, ['files', 'memory']).map((t) => t.kind),
    ['files', 'memory'],
  )
})

test('mergeExtensionItems appends new items and overrides same-id builtins', () => {
  const builtins = [
    { id: 'appearance', label: 'Appearance' },
    { id: 'models', label: 'Models' },
  ]
  const extensions = [
    { id: 'models', label: 'Cloud & BYOK' },
    { id: 'account', label: 'Lingqi Account' },
  ]
  assert.deepEqual(mergeExtensionItems(builtins, extensions), [
    { id: 'appearance', label: 'Appearance' },
    { id: 'models', label: 'Cloud & BYOK' },
    { id: 'account', label: 'Lingqi Account' },
  ])
})

test('resolveText evaluates string or getter', () => {
  assert.equal(resolveText('Static'), 'Static')
  assert.equal(resolveText(() => 'Dynamic'), 'Dynamic')
  assert.equal(resolveText(undefined, 'Fallback'), 'Fallback')
})

test('RpcClient.ext sends ext payload, respects explicit target, and throws on error', async () => {
  const sent: Record<string, unknown>[] = []
  const listeners = new Map<string, (event: { payload: unknown }) => void>()
  let nextMode: 'ok' | 'err' = 'ok'

  const fakeBridge: Bridge = {
    async invoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T> {
      if (cmd === 'rpc_send') {
        const payload = (args?.payload ?? {}) as Record<string, unknown>
        sent.push(payload)
        if (nextMode === 'err') {
          return {
            type: 'error',
            id: payload.id,
            ok: false,
            code: 'doc_locked',
            message: 'locked',
            params: { doc: 'ch1' },
          } as T
        }
        return {
          type: 'result',
          id: payload.id,
          ok: true,
          data: { count: 3 },
        } as T
      }
      return undefined as T
    },
    async listen<T>(event: string, handler: (event: { payload: T }) => void) {
      listeners.set(event, handler as (event: { payload: unknown }) => void)
      return () => listeners.delete(event)
    },
  }

  _useBridge(fakeBridge)
  const client = new RpcClient()
  client.setProject('/default/proj')
  client.setSessionProvider(() => '/default/session.jsonl')

  const data = await client.ext<{ count: number }>(
    'lingqi.doc',
    'tree',
    { depth: 2 },
    { project: '/override/proj' },
  )
  assert.deepEqual(data, { count: 3 })
  assert.equal(sent[0]?.type, 'ext')
  assert.equal(sent[0]?.ns, 'lingqi.doc')
  assert.equal(sent[0]?.op, 'tree')
  assert.deepEqual(sent[0]?.params, { depth: 2 })
  assert.equal(sent[0]?.project, '/override/proj')
  assert.equal(sent[0]?.session, undefined)

  await client.ext('lingqi.doc', 'tree', { depth: 1 })
  assert.equal(sent[1]?.project, '/default/proj')
  assert.equal(sent[1]?.session, '/default/session.jsonl')

  nextMode = 'err'
  await assert.rejects(
    () => client.ext('lingqi.doc', 'tree'),
    (err: Error & { code?: string; params?: Record<string, unknown> }) => {
      assert.equal(err.code, 'doc_locked')
      assert.deepEqual(err.params, { doc: 'ch1' })
      return true
    },
  )
})

test('RpcClient.onExtEvent filters by ns/op and unsubscribes cleanly', async () => {
  const listeners = new Map<string, (event: { payload: unknown }) => void>()
  const fakeBridge: Bridge = {
    async invoke<T>(): Promise<T> {
      return undefined as T
    },
    async listen<T>(event: string, handler: (event: { payload: T }) => void) {
      listeners.set(event, handler as (event: { payload: unknown }) => void)
      return () => listeners.delete(event)
    },
  }

  _useBridge(fakeBridge)
  const client = new RpcClient()
  await client.ensureListening()

  const received: { ns: string; op: string; data: Record<string, unknown>; project?: string }[] = []
  const unsub = client.onExtEvent('lingqi.sync', 'updated', (ev) => {
    received.push(ev)
  })

  const emit = listeners.get('rpc:frame')
  assert.ok(emit)

  emit({
    payload: {
      frame: {
        type: 'event',
        project: '/book',
        event: { type: 'ext_event', ns: 'lingqi.sync', event: 'other', data: { x: 1 } },
      },
    },
  })
  emit({
    payload: {
      frame: {
        type: 'event',
        project: '/book',
        event: { type: 'ext_event', ns: 'lingqi.sync', event: 'updated', data: { rev: 7 } },
      },
    },
  })
  assert.deepEqual(received, [
    { ns: 'lingqi.sync', op: 'updated', data: { rev: 7 }, project: '/book' },
  ])

  unsub()
  emit({
    payload: {
      frame: {
        type: 'event',
        event: { type: 'ext_event', ns: 'lingqi.sync', event: 'updated', data: { rev: 8 } },
      },
    },
  })
  assert.equal(received.length, 1)
})
