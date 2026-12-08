export { ZenShellApp } from './ZenShellApp.tsx'
export { DEFAULT_SHELL_CONFIG } from './defaults.ts'
export {
  ShellProvider,
  useExtEvent,
  useShellConfig,
  useShellRpc,
  useShellSlots,
} from './context.tsx'
export { getSpawnConfig } from './spawn.ts'
export type { ShellSpawnConfig } from './spawn.ts'
export { filterBuiltinIds, mergeExtensionItems, resolveText } from './filter.ts'
export type {
  BrandConfig,
  ChatInlineRenderContext,
  ChatInlineRenderer,
  RightbarTabRenderProps,
  RightbarTabSpec,
  SettingsSectionSpec,
  ShellFeaturesConfig,
  ShellRpcContextValue,
  ShellSlotProps,
  SidebarBodyProps,
  StartupGateProps,
  ZenShellConfig,
  ZenShellSlots,
} from './types.ts'
export type { ExtEventNotification, ExtTarget } from '../rpc/client.ts'
export { useAppStore } from '../state/appStore'
export {
  useSessionStore,
  useSettingsStore,
  useWorkPanelStore,
} from '../state/stores'
