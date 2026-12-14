import assert from 'node:assert/strict'
import { test } from 'node:test'
import { installBridge, initialState, type BridgeState } from '../src/dev/bridge.ts'
import { PROTOCOL_VERSION } from '../src/rpc/types.ts'

/** The slice of the scripted Tauri surface this harness drives. */
interface ScriptedInternals {
  invoke(command: string, args?: Record<string, unknown>): Promise<unknown>
}

/** Headless bridge harness: install the scripted Tauri surface and drive it
 * through the same `rpc_send` invoke the real shell uses, with no Rust side.
 * T9 extends this to cover the default→error and limits paths. */
function bootBridge(overrides: Partial<BridgeState> = {}) {
  const state = initialState(overrides)
  ;(globalThis as { window?: unknown }).window = {}
  installBridge(state)
  const internals = (globalThis as { window: { __TAURI_INTERNALS__: ScriptedInternals } }).window
    .__TAURI_INTERNALS__
  return {
    state,
    internals,
    invoke: (payload: Record<string, unknown>) =>
      internals.invoke('rpc_send', { payload }) as Promise<Record<string, unknown>>,
  }
}

test('a transcript names its session and says whether a slot holds it', async () => {
  const { internals, invoke } = bootBridge({
    sessionTranscripts: {
      '/sessions/b.jsonl': [{ kind: 'user', id: 'b1', text: 'b 的行', timestamp: 1 }],
    },
  })
  // The child's boot pins the session its slot holds, the way --resume does.
  await internals.invoke('rpc_start', { options: { cwd: '/work/p', args: [] } })

  const held = await invoke({ type: 'transcript', id: 't1', project: '/work/p', session: '/sessions/a.jsonl' })
  assert.equal(held.session, '/sessions/a.jsonl')
  assert.equal(held.resident, true)

  const other = await invoke({ type: 'transcript', id: 't2', project: '/work/p', session: '/sessions/b.jsonl' })
  assert.equal(other.resident, false)
  assert.deepEqual((other.transcript as { id: string }[]).map((row) => row.id), ['b1'])

  const untagged = await invoke({ type: 'transcript', id: 't3', project: '/work/p' })
  assert.equal(untagged.session, '/sessions/a.jsonl')
  assert.equal(untagged.resident, true)
})

test('bridge hello reports the pinned protocol version', async () => {
  const { invoke } = bootBridge()
  const frame = await invoke({ type: 'hello', id: 'h1' })
  assert.equal(frame.protocol_version, PROTOCOL_VERSION)
  assert.equal(frame.ok, true)
})

test('unknown request kind returns an error frame, not fake success', async () => {
  const { invoke } = bootBridge()
  const frame = await invoke({ type: 'no_such_kind', id: 'x' })
  assert.equal(frame.type, 'error')
  assert.equal(frame.ok, undefined)
})

test('limits get carries the registry tables with their choices', async () => {
  const { invoke } = bootBridge()
  const frame = await invoke({ type: 'limits', op: 'get', id: 'l1' })
  const knobs = frame.knobs as { key: string; default?: unknown }[]
  const byKey = new Map(knobs.map((knob) => [knob.key, knob]))

  assert.equal(byKey.get('limits.skills.max_index_bytes')?.default, 16384)
  assert.equal(byKey.get('limits.skills.description_chars')?.default, 90)
  assert.equal(byKey.get('subagent.idle_timeout_s')?.table, 'subagent')
  assert.equal(byKey.get('subagent.idle_timeout_s')?.default, 300)
  assert.equal(byKey.get('subagent.timeout_s')?.table, 'subagent')
  // Off by default since 0.16.8: kill replaced the wall-clock fuse.
  assert.equal(byKey.get('subagent.timeout_s')?.value, 0)
  assert.equal(byKey.get('subagent.wind_down_grace_s')?.table, 'subagent')
  assert.equal(byKey.get('subagent.wind_down_grace_s')?.default, 60)
  assert.equal(byKey.get('subagent.retries')?.table, 'subagent')
  assert.equal(byKey.get('subagent.retries')?.default, 2)
})
