import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  buildSavePayload,
  draftFromPreset,
  draftFromProvider,
  emptyCustomDraft,
  filterBuiltinPresets,
  mergeFetchedModels,
  validateProviderDraft,
} from '../src/ui/pages/providerForm.ts'
import type { ProviderItem, ProviderPreset } from '../src/rpc/types.ts'

const DEEPSEEK_PRESET: ProviderPreset = {
  id: 'deepseek',
  name: 'DeepSeek',
  base_url: 'https://api.deepseek.com',
  adapter: 'openai-completions',
  api_key_env: 'DEEPSEEK_API_KEY',
  models: [
    {
      id: 'deepseek-v4-pro',
      adapter: 'openai-completions',
      base_url: 'https://api.deepseek.com',
      context_window: 1048576,
      max_tokens: 393216,
      reasoning: true,
      supports_vision: false,
    },
  ],
}

const CUSTOM_ITEM: ProviderItem = {
  id: 'my-proxy',
  name: 'My Proxy',
  kind: 'custom',
  base_url: 'https://proxy.example.com/v1',
  adapter: 'openai-completions',
  api_key_env: 'ZEN_CUSTOM_MY_PROXY_API_KEY',
  configured: true,
  source: 'stored',
  current: false,
  customized: false,
  source_layer: 'global',
  project_overridden: false,
  models: [
    {
      id: 'gpt-4.1',
      adapter: 'openai-completions',
      base_url: 'https://proxy.example.com/v1',
      context_window: 128000,
      max_tokens: 16384,
      reasoning: false,
      supports_vision: true,
    },
  ],
}

test('draftFromPreset and draftFromProvider populate editable drafts', () => {
  const builtinDraft = draftFromPreset(DEEPSEEK_PRESET)
  assert.equal(builtinDraft.kind, 'builtin')
  assert.equal(builtinDraft.providerId, 'deepseek')
  assert.equal(builtinDraft.baseUrl, 'https://api.deepseek.com')
  assert.equal(builtinDraft.models.length, 1)

  const customDraft = draftFromProvider(CUSTOM_ITEM)
  assert.equal(customDraft.kind, 'custom')
  assert.equal(customDraft.name, 'My Proxy')
  assert.equal(customDraft.hasStoredKey, true)
})

test('validateProviderDraft rejects invalid urls, empty models, and duplicates', () => {
  const custom = emptyCustomDraft()
  assert.equal(validateProviderDraft(custom), 'settings.providerValidationName')

  custom.name = 'Ollama'
  custom.baseUrl = 'ftp://localhost'
  assert.equal(validateProviderDraft(custom), 'settings.providerValidationUrl')

  custom.baseUrl = 'http://localhost:11434/v1'
  assert.equal(validateProviderDraft(custom), 'settings.providerValidationModels')

  custom.models = [
    { id: 'qwen3', context_window: 128000, max_tokens: 16384, reasoning: false, supports_vision: false, adapter: '', base_url: '' },
    { id: 'qwen3', context_window: 128000, max_tokens: 16384, reasoning: false, supports_vision: false, adapter: '', base_url: '' },
  ]
  assert.equal(validateProviderDraft(custom), 'settings.providerValidationDuplicateModel')

  custom.models.pop()
  assert.equal(validateProviderDraft(custom), null)
})

test('mergeFetchedModels appends only new IDs without wiping existing models', () => {
  const draft = draftFromProvider(CUSTOM_ITEM)
  const merged = mergeFetchedModels(draft.models, ['gpt-4.1', 'o3-mini'], 'openai-completions')
  assert.deepEqual(
    merged.map((m) => m.id),
    ['gpt-4.1', 'o3-mini'],
  )
  assert.equal(merged[0].supports_vision, true)
})

test('buildSavePayload trims fields and preserves clearApiKey flag', () => {
  const draft = draftFromProvider(CUSTOM_ITEM)
  draft.baseUrl = ' https://proxy.example.com/v1 '
  draft.clearApiKey = true
  const payload = buildSavePayload(draft)
  assert.equal(payload.kind, 'custom')
  assert.equal(payload.provider_id, 'my-proxy')
  assert.equal(payload.base_url, 'https://proxy.example.com/v1')
  assert.equal(payload.clear_api_key, true)
  assert.equal(payload.models[0].id, 'gpt-4.1')
})

test('filterBuiltinPresets filters by name or id case-insensitively', () => {
  const presets = [
    DEEPSEEK_PRESET,
    { ...DEEPSEEK_PRESET, id: 'openai', name: 'OpenAI' },
  ]
  assert.equal(filterBuiltinPresets(presets, 'deep').length, 1)
  assert.equal(filterBuiltinPresets(presets, 'OPEN').length, 1)
  assert.equal(filterBuiltinPresets(presets, '').length, 2)
})

test('validateProviderDraft requires per-model adapter for multi-protocol providers and marks project layer read-only', () => {
  const multiProto = draftFromPreset({ ...DEEPSEEK_PRESET, id: 'opencode-go', adapter: '' })
  multiProto.models[0].adapter = ''
  assert.equal(validateProviderDraft(multiProto), 'settings.providerModelAdapter')
  multiProto.models[0].adapter = 'openai-completions'
  assert.equal(validateProviderDraft(multiProto), null)

  const projectBuiltin = draftFromProvider({
    ...CUSTOM_ITEM,
    id: 'deepseek',
    kind: 'builtin',
    source_layer: 'project',
    project_overridden: true,
  })
  assert.equal(projectBuiltin.readOnly, true)
})
