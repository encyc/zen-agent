/** Provider Router settings helpers + Swarm member tier badge.
 * Run with `node --test tests/routerSettings.test.ts`. */

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  buildRouterSavePayload,
  filterGlobalTierModels,
  routerTierWarnings,
  type RouterConfig,
  type TierOption,
} from '../src/ui/pages/routerForm.ts'
import {
  memberTierBadge,
  memberTooltip,
} from '../src/ui/rightbar/swarmViewHelpers.ts'
import type { ProviderItem, ProviderPreset, SwarmMemberRecord } from '../src/rpc/types.ts'

function provider(
  id: string,
  name: string,
  source_layer: 'builtin' | 'global' | 'project',
  models: string[],
  configured = true,
): ProviderItem {
  return {
    id,
    name,
    kind: source_layer === 'project' ? 'custom' : 'builtin',
    base_url: `https://${id}.test/v1`,
    default_base_url: `https://${id}.test/v1`,
    adapter: 'openai-completions',
    api_key_env: `${id.toUpperCase()}_API_KEY`,
    configured,
    source: configured ? 'env' : 'none',
    current: false,
    customized: false,
    source_layer,
    project_overridden: false,
    models: models.map((modelId) => ({
      id: modelId,
      adapter: 'openai-completions',
      base_url: `https://${id}.test/v1`,
      context_window: 128000,
      max_tokens: 16384,
      reasoning: false,
      supports_vision: false,
    })),
  }
}

function preset(id: string, name: string, models: string[]): ProviderPreset {
  return {
    id,
    name,
    base_url: `https://${id}.test/v1`,
    adapter: 'openai-completions',
    api_key_env: `${id.toUpperCase()}_API_KEY`,
    models: models.map((modelId) => ({
      id: modelId,
      adapter: 'openai-completions',
      base_url: `https://${id}.test/v1`,
      context_window: 128000,
      max_tokens: 16384,
      reasoning: false,
      supports_vision: false,
    })),
  }
}

const PROVIDERS: ProviderItem[] = [
  provider('google', 'Google', 'builtin', ['gemini-2.5-flash']),
  provider('deepseek', 'DeepSeek', 'global', ['deepseek-flash'], false),
  provider('proj-llm', 'Project LLM', 'project', ['secret-model']),
]

test('filterGlobalTierModels excludes project-layer providers and flattens refs', () => {
  const options: TierOption[] = filterGlobalTierModels(PROVIDERS)
  const refs = options.map((o) => o.ref)
  assert.deepEqual(refs, ['google/gemini-2.5-flash', 'deepseek/deepseek-flash'])
  // project-layer provider never leaks into global router targets
  assert.equal(refs.some((r) => r.startsWith('proj-llm/')), false)
  // configured=false still included (missing-key warning, not removal)
  const deepseek = options.find((o) => o.ref === 'deepseek/deepseek-flash')
  assert.equal(deepseek?.hasKey, false)
})

test('project-overridden builtin stays selectable; project custom is excluded', () => {
  const overridden: ProviderItem = {
    ...provider('google', 'Google', 'builtin', ['gemini-2.5-flash']),
    source_layer: 'project',
    project_overridden: true,
  }
  const refs = filterGlobalTierModels([overridden, ...PROVIDERS]).map((o) => o.ref)
  assert.ok(refs.includes('google/gemini-2.5-flash'))
  assert.equal(refs.some((r) => r.startsWith('proj-llm/')), false)
})

test('a keyless builtin preset is reported missing-key, not stale', () => {
  // When a builtin provider has no API key it leaves `configured` and shows
  // up in `availableBuiltins` (presets) instead.
  const presets: ProviderPreset[] = [preset('google', 'Google', ['gemini-2.5-flash'])]
  const warnings = routerTierWarnings(
    { enabled: true, fast: 'google/gemini-2.5-flash', balanced: '', strong: '' },
    [],
    presets,
  )
  assert.equal(warnings.fast, 'missing-key')
  const options = filterGlobalTierModels([], presets)
  assert.deepEqual(
    options.map((o) => [o.ref, o.hasKey]),
    [['google/gemini-2.5-flash', false]],
  )
})

test('routerTierWarnings reports missing keys and stale refs', () => {
  const config: RouterConfig = {
    enabled: true,
    fast: 'google/gemini-2.5-flash',
    balanced: 'deepseek/deepseek-flash',
    strong: 'ghost/removed-model',
  }
  const warnings = routerTierWarnings(config, PROVIDERS)
  assert.equal(warnings.fast, '')
  assert.equal(warnings.balanced, 'missing-key')
  assert.equal(warnings.strong, 'stale')
})

test('buildRouterSavePayload normalizes the saved router config', () => {
  const payload = buildRouterSavePayload({
    enabled: true,
    fast: ' google/gemini-2.5-flash ',
    balanced: '',
    strong: 'anthropic/claude-sonnet-4-5',
  })
  assert.deepEqual(payload, {
    type: 'providers',
    op: 'router_save',
    enabled: true,
    fast: 'google/gemini-2.5-flash',
    balanced: '',
    strong: 'anthropic/claude-sonnet-4-5',
  })
  const off = buildRouterSavePayload({
    enabled: false,
    fast: 'ghost/old',
    balanced: '',
    strong: '',
  })
  assert.equal(off.enabled, false)
  assert.equal(off.fast, 'ghost/old')
})

test('memberTierBadge and memberTooltip surface tier and fallback', () => {
  const member: SwarmMemberRecord = {
    name: 'alice',
    owner: 'coordinator',
    model: 'google/gemini-2.5-flash',
    tier: 'fast',
    route_fallback: '',
    workspace: 'inherit',
    state: 'waiting',
    worktree_path: '',
    branch: '',
    base_sha: '',
    depth: 1,
    parked_since: 0,
    mentions_only: true,
    last_post_seq: 0,
    created_at: 0,
    updated_at: 0,
    forked_from: '',
    brief_seq: 0,
  }
  assert.equal(memberTierBadge(member), 'fast')
  assert.match(memberTooltip(member, 'waiting'), /fast/)
  assert.match(memberTooltip(member, 'waiting'), /gemini-2\.5-flash/)

  const fellBack: SwarmMemberRecord = {
    ...member,
    tier: '',
    route_fallback: 'fast:router_disabled',
  }
  assert.equal(memberTierBadge(fellBack), '')
  assert.match(memberTooltip(fellBack, 'waiting'), /fast:router_disabled/)
})

test('the router card passes presets and rolls back a refused save', () => {
  // Source-level guard (repo convention for TSX components, as there is no
  // DOM test runner): keyless built-ins arrive via `availableBuiltins`, and a
  // failed save must not leave the rejected value rendered as persisted.
  const source = readFileSync(
    join(dirname(fileURLToPath(import.meta.url)), '..', 'src', 'ui', 'pages', 'ModelSettings.tsx'),
    'utf8',
  )
  assert.match(source, /presets=\{availableBuiltins\}/)
  assert.match(source, /filterGlobalTierModels\(providers, presets\)/)
  assert.match(source, /routerTierWarnings\(draft, providers, presets\)/)
  // Both the refused-frame and exception paths roll the draft back.
  const rollbackCount = source.match(/setDraft\(router\)/g)?.length ?? 0
  assert.equal(rollbackCount, 3) // mount sync + two failure paths
})
