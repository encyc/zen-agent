/** Provider Router settings helpers for the ModelSettings card.
 *
 * Pure functions over the global-layer provider catalog: packaged providers,
 * global custom providers and built-ins a project merely overrides (an
 * override changes connection settings, not the model's identity). Only a
 * *project-defined custom* provider is excluded — it exists nowhere in the
 * global catalog that ~/.zenagent/config.toml resolves against. Keyless
 * built-ins arrive through `availableBuiltins` presets instead of `configured`
 * and must read as `missing-key`, never as stale. */

import type { ProviderItem, ProviderPreset } from '../../rpc/types.ts'

export interface RouterConfig {
  enabled: boolean
  fast: string
  balanced: string
  strong: string
}

export const ROUTER_TIERS = ['fast', 'balanced', 'strong'] as const
export type RouterTier = (typeof ROUTER_TIERS)[number]

export interface TierOption {
  ref: string
  providerName: string
  modelId: string
  hasKey: boolean
}

/** A provider whose definition exists only in the project's config.toml. */
function isProjectOnlyProvider(provider: ProviderItem): boolean {
  return provider.source_layer === 'project' && provider.kind === 'custom'
}

/** Flatten the *global* catalog into selectable `provider/model-id` options.
 *
 * `presets` are the unconfigured built-ins (`availableBuiltins`): they still
 * exist in the catalog, they merely lack a key, so they join as `hasKey:
 * false` options rather than disappearing (which would read as stale). */
export function filterGlobalTierModels(
  providers: readonly ProviderItem[],
  presets: readonly ProviderPreset[] = [],
): TierOption[] {
  const out: TierOption[] = []
  for (const provider of providers) {
    if (isProjectOnlyProvider(provider)) continue
    const hasKey = provider.configured || provider.api_key_env === ''
    for (const model of provider.models) {
      out.push({
        ref: `${provider.id}/${model.id}`,
        providerName: provider.name,
        modelId: model.id,
        hasKey,
      })
    }
  }
  for (const preset of presets) {
    for (const model of preset.models) {
      out.push({
        ref: `${preset.id}/${model.id}`,
        providerName: preset.name,
        modelId: model.id,
        hasKey: false,
      })
    }
  }
  return out
}

export type TierWarning = '' | 'missing-key' | 'stale'

/** Inline warning per tier: a target absent from the global catalog is stale;
 * a known target whose provider has no key is missing-key (save still allowed). */
export function routerTierWarnings(
  config: RouterConfig,
  providers: readonly ProviderItem[],
  presets: readonly ProviderPreset[] = [],
): Record<RouterTier, TierWarning> {
  const options = new Map(
    filterGlobalTierModels(providers, presets).map((o) => [o.ref, o]),
  )
  const out: Record<RouterTier, TierWarning> = { fast: '', balanced: '', strong: '' }
  for (const tier of ROUTER_TIERS) {
    const ref = config[tier].trim()
    if (ref === '') continue
    const option = options.get(ref)
    if (option === undefined) out[tier] = 'stale'
    else if (!option.hasKey) out[tier] = 'missing-key'
  }
  return out
}

/** Trim tier refs and shape the wire payload for `providers op=router_save`. */
export function buildRouterSavePayload(config: RouterConfig) {
  return {
    type: 'providers' as const,
    op: 'router_save' as const,
    enabled: config.enabled,
    fast: config.fast.trim(),
    balanced: config.balanced.trim(),
    strong: config.strong.trim(),
  }
}
