import test from 'node:test'
import assert from 'node:assert/strict'
import {
  MODE_KEY,
  MODEL_KEY,
  THINKING_KEY,
  loadPrefs,
  replayFrames,
  savePref,
  spawnArgs,
} from '../src/state/prefs.ts'
import { setSpawnConfig } from '../src/shell/spawn.ts'

/** A minimal localStorage over a Map, installed for the duration. */
function withStorage(body: (store: Map<string, string>) => void): void {
  const store = new Map<string, string>()
  const fake = {
    getItem: (key: string) => (store.has(key) ? store.get(key)! : null),
    setItem: (key: string, value: string) => void store.set(key, value),
    removeItem: (key: string) => void store.delete(key),
  }
  const saved = (globalThis as { localStorage?: unknown }).localStorage
  ;(globalThis as { localStorage?: unknown }).localStorage = fake
  try {
    body(store)
  } finally {
    ;(globalThis as { localStorage?: unknown }).localStorage = saved
  }
}

test('loadPrefs returns nulls when storage is empty', () => {
  withStorage((store) => {
    store.clear()
    assert.deepEqual(loadPrefs(), { mode: null, model: null, thinking: null })
  })
})

test('savePref writes and loadPrefs reads back', () => {
  withStorage((store) => {
    savePref('mode', 'auto')
    savePref('model', 'opencode-go/glm-5.3')
    savePref('thinking', 'high')
    assert.deepEqual(loadPrefs(), {
      mode: 'auto',
      model: 'opencode-go/glm-5.3',
      thinking: 'high',
    })
    assert.equal(store.get(MODE_KEY), 'auto')
    assert.equal(store.get(MODEL_KEY), 'opencode-go/glm-5.3')
    assert.equal(store.get(THINKING_KEY), 'high')
  })
})

test('a retired zen mode pref is not a mode and loads as null', () => {
  withStorage((store) => {
    store.set(MODE_KEY, 'zen')
    assert.equal(loadPrefs().mode, null)
  })
})

test('garbage values fall back to null instead of failing the spawn', () => {
  withStorage((store) => {
    store.set(MODE_KEY, 'turbo')
    store.set(THINKING_KEY, 'eleven')
    assert.deepEqual(loadPrefs(), { mode: null, model: null, thinking: null })
  })
})

test('savePref null clears the stored value', () => {
  withStorage((store) => {
    savePref('model', 'opencode-go/glm-5.3')
    savePref('model', null)
    assert.equal(store.has(MODEL_KEY), false)
    assert.equal(loadPrefs().model, null)
  })
})

test('spawnArgs pins the released-binary-safe defaults', () => {
  assert.deepEqual(spawnArgs(), [
    '--mode',
    'ask',
    '--retries',
    '10',
    '--automations',
    '--builtin-browser',
    '--desktop-charts',
    '--no-default-model',
  ])
})

test('spawnArgs leaves MCP on: the settings page acts through this child', () => {
  // A child spawned with --no-mcp has no manager, so every server on the MCP
  // page reads "off" and every plugin is unreachable. The GUI must never
  // disable the one subsystem it exposes settings for.
  assert.ok(!spawnArgs().includes('--no-mcp'))
  assert.ok(!spawnArgs('/sessions/c.jsonl').includes('--no-mcp'))
})

test('spawnArgs resumes a session on the child that replaces another project', () => {
  assert.deepEqual(spawnArgs('/sessions/c.jsonl'), [
    '--mode',
    'ask',
    '--retries',
    '10',
    '--resume',
    '/sessions/c.jsonl',
    '--automations',
    '--builtin-browser',
    '--desktop-charts',
    '--no-default-model',
  ])
  assert.deepEqual(spawnArgs(null), [
    '--mode',
    'ask',
    '--retries',
    '10',
    '--automations',
    '--builtin-browser',
    '--desktop-charts',
    '--no-default-model',
  ])
})

test('replayFrames order: mode, then model, thinking last', () => {
  const frames = replayFrames(
    { mode: 'auto', model: 'opencode-go/glm-5.3', thinking: 'high' },
    { mode: 'ask', model: null, thinking: 'off' },
  )
  assert.deepEqual(frames.map((frame) => frame.type), ['mode', 'model', 'command'])
  assert.deepEqual(frames[1], {
    type: 'model',
    model_id: 'opencode-go/glm-5.3',
  })
  assert.deepEqual(frames[2], { type: 'command', name: 'thinking', argument: 'high' })
})

test('replayFrames skips choices the child already carries', () => {
  const frames = replayFrames(
    { mode: 'ask', model: 'opencode-go/glm-5.3', thinking: 'off' },
    { mode: 'ask', model: 'opencode-go/glm-5.3', thinking: 'off' },
  )
  assert.deepEqual(frames, [])
})

test('replayFrames treats a missing live thinking as off', () => {
  const frames = replayFrames({ mode: null, model: null, thinking: 'off' }, {})
  assert.deepEqual(frames, [])
  const high = replayFrames({ mode: null, model: null, thinking: 'high' }, {})
  assert.equal(high.length, 1)
})

test('prefModelLabel shows the bare id of a qualified ref', async () => {
  const { prefModelLabel } = await import('../src/state/prefs.ts')
  assert.equal(prefModelLabel('opencode-go/glm-5.3'), 'glm-5.3')
  assert.equal(prefModelLabel('bare'), 'bare')
  assert.equal(prefModelLabel(null), '')
})

test('spawnArgs passes the desktop charts flag to the child', () => {
  assert.ok(spawnArgs().includes('--desktop-charts'))
})

test('spawnArgs stays byte-identical without a spawn config', () => {
  setSpawnConfig(undefined)
  try {
    assert.deepEqual(spawnArgs(), [
      '--mode',
      'ask',
      '--retries',
      '10',
      '--automations',
      '--builtin-browser',
      '--desktop-charts',
      '--no-default-model',
    ])
    assert.deepEqual(spawnArgs('/sessions/c.jsonl'), [
      '--mode',
      'ask',
      '--retries',
      '10',
      '--resume',
      '/sessions/c.jsonl',
      '--automations',
      '--builtin-browser',
      '--desktop-charts',
      '--no-default-model',
    ])
  } finally {
    setSpawnConfig(undefined)
  }
})

test('a spawn config app appends after the default flags', () => {
  setSpawnConfig({ app: 'lingqi-novel' })
  try {
    assert.deepEqual(spawnArgs(), [
      '--mode',
      'ask',
      '--retries',
      '10',
      '--automations',
      '--builtin-browser',
      '--desktop-charts',
      '--no-default-model',
      '--app',
      'lingqi-novel',
    ])
    assert.deepEqual(spawnArgs('/s.jsonl'), [
      '--mode',
      'ask',
      '--retries',
      '10',
      '--resume',
      '/s.jsonl',
      '--automations',
      '--builtin-browser',
      '--desktop-charts',
      '--no-default-model',
      '--app',
      'lingqi-novel',
    ])
  } finally {
    setSpawnConfig(undefined)
  }
})

test('a spawn config args list fully replaces the default flags', () => {
  setSpawnConfig({ args: ['--mode', 'ask'] })
  try {
    assert.deepEqual(spawnArgs(), ['--mode', 'ask'])
    assert.deepEqual(spawnArgs('/s.jsonl'), ['--mode', 'ask', '--resume', '/s.jsonl'])
  } finally {
    setSpawnConfig(undefined)
  }
  setSpawnConfig({ args: ['--mode', 'ask'], app: 'x' })
  try {
    assert.deepEqual(spawnArgs(), ['--mode', 'ask', '--app', 'x'])
  } finally {
    setSpawnConfig(undefined)
  }
})

test('setSpawnConfig(undefined) resets to the defaults', () => {
  setSpawnConfig({ app: 'x' })
  try {
    setSpawnConfig(undefined)
    assert.deepEqual(spawnArgs(), [
      '--mode',
      'ask',
      '--retries',
      '10',
      '--automations',
      '--builtin-browser',
      '--desktop-charts',
      '--no-default-model',
    ])
  } finally {
    setSpawnConfig(undefined)
  }
})
