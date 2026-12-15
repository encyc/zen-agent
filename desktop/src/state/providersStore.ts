import { create } from 'zustand'
import type { ProviderItem, ProviderPreset } from '../rpc/types'

interface ProvidersState {
  configured: ProviderItem[]
  availableBuiltins: ProviderPreset[]
  setProviders(configured: ProviderItem[], availableBuiltins: ProviderPreset[]): void
}

export const useProvidersStore = create<ProvidersState>((set) => ({
  configured: [],
  availableBuiltins: [],
  setProviders: (configured, availableBuiltins) =>
    set({ configured, availableBuiltins }),
}))
