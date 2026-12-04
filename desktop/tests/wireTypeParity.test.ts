import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'

const handwritten = readFileSync(new URL('../src/rpc/types.ts', import.meta.url), 'utf8')
const generated = readFileSync(new URL('../src/rpc/wire.gen.ts', import.meta.url), 'utf8')

const TYPES = ['PromptResult', 'MessageView', 'ToolCallView', 'TranscriptNotice', 'DividerView']

// Fields the handwritten mirror may keep optional while the registry requires
// them: live rows in state/liveViews.ts are built before the server fills them.
// Growing this list is a decision, not an accident — update it deliberately.
const LOOSENED: Record<string, string[]> = {
  MessageView: [
    'id', 'timestamp', 'steering', 'goal', 'skill_args', 'skill_body', 'thinking',
    'thinking_started_at', 'thinking_seconds', 'model', 'provider', 'usage',
    'duration_ms', 'first_token_at',
  ],
  ToolCallView: ['id', 'diff', 'started_at'],
  DividerView: ['id', 'tokens_before', 'reason'],
  TranscriptNotice: ['source'],
  PromptResult: [],
}

function fields(source: string, name: string): Map<string, boolean> {
  const lines = source.split('\n')
  const start = lines.findIndex((line) => line.startsWith(`export interface ${name} {`))
  assert.ok(start >= 0, `${name} is missing from a mirror`)
  const out = new Map<string, boolean>()
  for (const line of lines.slice(start + 1)) {
    if (line === '}') break
    const match = /^\s*(\w+)(\?)?:/.exec(line)
    if (match) out.set(match[1], match[2] === '?')
  }
  assert.ok(out.size > 0, `${name} parsed as empty`)
  return out
}

for (const name of TYPES) {
  test(`${name} carries the registry's field set`, () => {
    assert.deepEqual(
      [...fields(handwritten, name).keys()].sort(),
      [...fields(generated, name).keys()].sort(),
    )
  })

  test(`${name} loosens exactly the frozen fields`, () => {
    const hand = fields(handwritten, name)
    const gen = fields(generated, name)
    const loosened = [...hand].filter(([field, optional]) => optional && !gen.get(field))
    assert.deepEqual(loosened.map(([field]) => field).sort(), [...LOOSENED[name]].sort())
  })
}
