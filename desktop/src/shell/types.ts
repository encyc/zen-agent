import type { ComponentType, ReactNode } from 'react'
import type { ExtEventNotification, ExtTarget } from '../rpc/client.ts'
import type { ShellSpawnConfig } from './spawn.ts'
import type { AssistantNode, ToolNode } from '../state/chatStore.ts'

export interface BrandConfig {
  /** Custom title replacing the default ZenWordmark. */
  title?: string
  /** Custom brand mark replacing PixelDial. */
  logo?: ReactNode | ((props: { size?: number }) => ReactNode)
}

export interface ShellFeaturesConfig {
  /** Show the sidebar "New chat" action. Defaults to true. */
  newChatButton?: boolean
  /** Show the sidebar "Automations" nav row. Defaults to true. */
  automationsNav?: boolean
  /** Show the sidebar "Plugins" nav row. Defaults to true. */
  pluginsNav?: boolean
  /** Builtin rightbar tab kinds to keep (undefined = all). */
  builtinRightbarTabs?: readonly string[]
  /** Builtin settings tab ids to keep (undefined = all). */
  builtinSettingsTabs?: readonly string[]
}

export type ShellSlotProps = object

export interface StartupGateProps {
  connection: string
  projectRoot: string | null
  children: ReactNode
}

export interface SidebarBodyProps {
  /** Default coding sidebar body (`SidebarCoding`). */
  defaultBody: ReactNode
}

export interface RightbarTabRenderProps {
  tabId: string
  effectiveWidth: number
  fullscreen: boolean
}

export interface RightbarTabSpec {
  id: string
  label: string | (() => string)
  icon: ComponentType<{ size?: number }>
  render: ComponentType<RightbarTabRenderProps>
}

export interface SettingsSectionSpec {
  id: string
  label: string | (() => string)
  hint?: string | (() => string)
  group: string
  groupLabel?: string | (() => string)
  icon: ReactNode
  keywords?: readonly string[]
  render: ComponentType<ShellSlotProps>
}

export type ChatInlineRenderContext =
  | {
      kind: 'tool'
      node: ToolNode
      sessionPath: string | null
    }
  | {
      kind: 'assistant'
      node: AssistantNode
      sessionPath: string | null
    }

export type ChatInlineRenderer = (
  ctx: ChatInlineRenderContext,
) => ReactNode | null | undefined

export interface ZenShellSlots {
  startupGate?: ComponentType<StartupGateProps>
  topbarRight?: ComponentType<ShellSlotProps>
  sidebarFooter?: ComponentType<ShellSlotProps>
  sidebarBody?: ComponentType<SidebarBodyProps>
  rightbarTabs?: readonly RightbarTabSpec[]
  settingsSections?: readonly SettingsSectionSpec[]
  chatInlineRenderer?: ChatInlineRenderer
}

export interface ZenShellConfig {
  appId?: string
  brand?: BrandConfig
  features?: ShellFeaturesConfig
  /** How this shell spawns the runtime child (`--app`, replaced flag list). */
  spawn?: ShellSpawnConfig
  slots?: ZenShellSlots
}

export interface ShellRpcContextValue {
  connection: string
  projectRoot: string | null
  sessionPath: string | null
  ext<T = Record<string, unknown>>(
    ns: string,
    op: string,
    params?: Record<string, unknown>,
    target?: ExtTarget,
  ): Promise<T>
  onExtEvent(
    ns: string,
    op: string | null,
    handler: (event: ExtEventNotification) => void,
  ): () => void
}
