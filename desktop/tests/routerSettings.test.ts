/** Provider Router settings helpers + Swarm member tier badge.
 * Run with `node --test tests/routerSettings.test.ts`. */

import assert from 'node:assert/strict'
import { test } from 'node:test'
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
import type { ProviderItem, SwarmMemberRecord } from '../src/rpc/types.ts'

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
