import type { ProviderItem, ProviderModelInput, ProviderPreset } from '../../rpc/types.ts'
import type { ProviderSaveInput } from '../../state/appStore.ts'

export interface ModelDraft {
  id: string
  adapter: string
  base_url: string
  context_window: number
  max_tokens: number
  reasoning: boolean
  supports_vision: boolean
}

export interface ProviderDraft {
  kind: 'builtin' | 'custom'
  providerId?: string
  name: string
  baseUrl: string
  defaultBaseUrl?: string
  adapter: string
  apiKey: string
  clearApiKey: boolean
  hasStoredKey: boolean
  hasEnvKey: boolean
  customized: boolean
  readOnly: boolean
  projectOverridden: boolean
  models: ModelDraft[]
}

export const ADAPTER_OPTIONS: { value: string; label: string }[] = [
  { value: 'openai-completions', label: 'OpenAI Completions' },
  { value: 'openai-responses', label: 'OpenAI Responses' },
  { value: 'anthropic-messages', label: 'Anthropic Messages' },
  { value: 'google-generative-ai', label: 'Google Gemini' },
]

export function makeDefaultModel(id: string, adapter = ''): ModelDraft {
  return {
    id,
    adapter,
    base_url: '',
    context_window: 128000,
    max_tokens: 16384,
    reasoning: false,
    supports_vision: false,
  }
}

export function draftFromProvider(item: ProviderItem): ProviderDraft {
  return {
    kind: item.kind,
    providerId: item.id,
    name: item.name,
    baseUrl: item.base_url,
    defaultBaseUrl: item.default_base_url,
    adapter: item.adapter,
    apiKey: '',
    clearApiKey: false,
    hasStoredKey: item.source === 'stored',
    hasEnvKey: item.source === 'env',
    customized: item.customized,
    readOnly: item.source_layer === 'project',
    projectOverridden: item.project_overridden,
    models: item.models.map((m) => ({
      id: m.id,
      adapter: m.adapter,
      base_url: m.base_url === item.base_url ? '' : m.base_url,
      context_window: m.context_window,
      max_tokens: m.max_tokens,
      reasoning: m.reasoning,
      supports_vision: m.supports_vision,
    })),
  }
}

export function draftFromPreset(preset: ProviderPreset): ProviderDraft {
  return {
    kind: 'builtin',
    providerId: preset.id,
    name: preset.name,
    baseUrl: preset.base_url,
    defaultBaseUrl: preset.base_url,
    adapter: preset.adapter,
    apiKey: '',
    clearApiKey: false,
    hasStoredKey: false,
    hasEnvKey: false,
    customized: false,
    readOnly: false,
    projectOverridden: false,
    models: preset.models.map((m) => ({
      id: m.id,
      adapter: m.adapter,
      base_url: m.base_url === preset.base_url ? '' : m.base_url,
      context_window: m.context_window,
      max_tokens: m.max_tokens,
      reasoning: m.reasoning,
      supports_vision: m.supports_vision,
    })),
  }
}

export function emptyCustomDraft(): ProviderDraft {
  return {
    kind: 'custom',
    name: '',
    baseUrl: '',
    adapter: 'openai-completions',
    apiKey: '',
    clearApiKey: false,
    hasStoredKey: false,
    hasEnvKey: false,
    customized: false,
    readOnly: false,
    projectOverridden: false,
    models: [],
  }
}

export function validateProviderDraft(
  draft: ProviderDraft,
): string | null {
  if (draft.kind === 'custom' && !draft.name.trim()) {
    return 'settings.providerValidationName'
  }
  const url = draft.baseUrl.trim()
  if (!url || !(url.startsWith('http://') || url.startsWith('https://'))) {
    return 'settings.providerValidationUrl'
  }
  if (draft.models.length === 0) {
    return 'settings.providerValidationModels'
  }
  const seen = new Set<string>()
  for (const model of draft.models) {
    const id = model.id.trim()
    if (!id) return 'settings.providerValidationModels'
    if (seen.has(id)) return 'settings.providerValidationDuplicateModel'
    if (!draft.adapter.trim() && !model.adapter.trim()) {
      return 'settings.providerModelAdapter'
    }
    seen.add(id)
  }
  return null
}

export function buildSavePayload(draft: ProviderDraft): ProviderSaveInput {
  const models: ProviderModelInput[] = draft.models.map((m) => ({
    id: m.id.trim(),
    ...(m.adapter.trim() ? { adapter: m.adapter.trim() } : {}),
    ...(m.base_url.trim() ? { base_url: m.base_url.trim() } : {}),
    context_window: m.context_window,
    max_tokens: m.max_tokens,
    reasoning: m.reasoning,
    supports_vision: m.supports_vision,
  }))
  return {
    kind: draft.kind,
    ...(draft.providerId ? { provider_id: draft.providerId } : {}),
    ...(draft.kind === 'custom' ? { name: draft.name.trim() } : {}),
    base_url: draft.baseUrl.trim(),
    ...(draft.kind === 'custom' ? { adapter: draft.adapter } : {}),
    ...(draft.apiKey.trim() ? { api_key: draft.apiKey.trim() } : {}),
    ...(draft.clearApiKey ? { clear_api_key: true } : {}),
    models,
  }
}

export function mergeFetchedModels(
  existing: ModelDraft[],
  selectedIds: string[],
  defaultAdapter: string,
): ModelDraft[] {
  const seen = new Set(existing.map((m) => m.id.trim()))
  const added: ModelDraft[] = []
  for (const raw of selectedIds) {
    const id = raw.trim()
    if (!id || seen.has(id)) continue
    seen.add(id)
    added.push(makeDefaultModel(id, defaultAdapter))
  }
  return [...existing, ...added]
}

export function filterBuiltinPresets(
  presets: ProviderPreset[],
  query: string,
): ProviderPreset[] {
  const q = query.trim().toLowerCase()
  if (!q) return presets
  return presets.filter(
    (p) => p.name.toLowerCase().includes(q) || p.id.toLowerCase().includes(q),
  )
}
