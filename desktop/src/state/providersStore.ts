import { create } from 'zustand'
import type { ProviderItem, ProviderPreset } from '../rpc/types'

export interface RouterConfig {
  enabled: boolean
  fast: string
  balanced: string
  strong: string
}

export const EMPTY_ROUTER: RouterConfig = {
  enabled: false,
  fast: '',
  balanced: '',
  strong: '',
}

interface ProvidersState {
  configured: ProviderItem[]
  availableBuiltins: ProviderPreset[]
  router: RouterConfig
  setProviders(configured: ProviderItem[], availableBuiltins: ProviderPreset[]): void
  setRouter(router: RouterConfig): void
}

export const useProvidersStore = create<ProvidersState>((set) => ({
  configured: [],
  availableBuiltins: [],
  router: EMPTY_ROUTER,
  setProviders: (configured, availableBuiltins) =>
    set({ configured, availableBuiltins }),
  setRouter: (router) => set({ router }),
}))
