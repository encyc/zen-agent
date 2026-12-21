/** Provider Router settings helpers for the ModelSettings card.
 *
 * Pure functions over the global-layer provider catalog (packaged + global
 * custom providers; `source_layer === 'project'` is excluded because
 * `[router]` is stored globally in ~/.zenagent/config.toml). */

import type { ProviderItem } from '../../rpc/types.ts'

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

/** Flatten the *global* catalog into selectable `provider/model-id` options. */
export function filterGlobalTierModels(providers: readonly ProviderItem[]): TierOption[] {
  const out: TierOption[] = []
  for (const provider of providers) {
    if (provider.source_layer === 'project') continue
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
  return out
}

export type TierWarning = '' | 'missing-key' | 'stale'

/** Inline warning per tier: a target absent from the global catalog is stale;
 * a known target whose provider has no key is missing-key (save still allowed). */
export function routerTierWarnings(
  config: RouterConfig,
  providers: readonly ProviderItem[],
): Record<RouterTier, TierWarning> {
  const options = new Map(filterGlobalTierModels(providers).map((o) => [o.ref, o]))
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
