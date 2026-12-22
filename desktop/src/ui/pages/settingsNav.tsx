/** The Settings rail: one destination per panel, grouped for the searchable
 * left column. Extracted from SettingsPage to keep that page's line budget. */

import type { ReactNode } from 'react'
import type { MessageKey } from '../../i18n/messages'
import {
  ActivityIcon,
  BotIcon,
  ChatIcon,
  FileIcon,
  FolderIcon,
  InfoIcon,
  PaletteIcon,
  SparkIcon,
  TerminalIcon,
  TraceIcon,
} from '../icons'

export type Tab =
  | 'appearance'
  | 'usage'
  | 'models'
  | 'conversation'
  | 'skills'
  | 'limits'
  | 'mcp'
  | 'ssh'
  | 'plugins'
  | 'projects'
  | 'about'
export type NavGroup = 'preferences' | 'resources' | 'system'

export interface NavItem {
  id: Tab
  /** Catalog keys, not free strings: the rail, its headings and the search
   * index are all `t()` call sites, so a renamed key has to fail here. */
  labelKey: MessageKey
  hintKey: MessageKey
  icon: ReactNode
  group: NavGroup
  keywords: MessageKey[]
}

export const NAV_ITEMS: NavItem[] = [
  {
    id: 'appearance',
    labelKey: 'settings.appearance',
    hintKey: 'settings.appearanceHint',
    icon: <PaletteIcon size={14} />,
    group: 'preferences',
    keywords: ['settings.theme', 'settings.themePalette', 'settings.language', 'settings.fontScale'],
  },
  {
    id: 'usage',
    labelKey: 'settings.usage',
    hintKey: 'settings.usageHint',
    icon: <TraceIcon size={14} />,
    group: 'preferences',
    keywords: [
      'settings.usageTokens',
      'settings.usageHeatmap',
      'settings.usageTrend',
      'settings.usageModels',
    ],
  },
  {
    id: 'models',
    labelKey: 'settings.models',
    hintKey: 'settings.modelsHint',
    icon: <SparkIcon size={14} />,
    group: 'preferences',
    keywords: [
      'settings.modelProviders',
      'settings.searchProviders',
      'settings.configured',
      'settings.testConnection',
    ],
  },
  {
    id: 'conversation',
    labelKey: 'settings.conversation',
    hintKey: 'settings.conversationHint',
    icon: <ChatIcon size={14} />,
    group: 'preferences',
    keywords: [
      'settings.sessionTime',
      'settings.chatWidth',
      'settings.showThinking',
      'settings.desktopCharts',
      'settings.autoCollapseThinking',
      'settings.contextUsageDisplay',
      'settings.enterToSend',
      'settings.sandbox',
    ],
  },
  {
    id: 'skills',
    labelKey: 'settings.skills',
    hintKey: 'settings.skillsHint',
    icon: <FileIcon size={14} />,
    group: 'resources',
    keywords: ['settings.skillsList', 'settings.skillProject', 'settings.skillGlobal'],
  },
  {
    id: 'limits',
    labelKey: 'settings.limits',
    hintKey: 'settings.limitsHint',
    icon: <ActivityIcon size={14} />,
    group: 'system',
    keywords: [
      'settings.limitFile',
      'settings.limit.skills.max_index_bytes',
      'settings.limitGroup.subagents',
      'settings.limitGroup.tools',
    ],
  },
  {
    id: 'mcp',
    labelKey: 'settings.mcp',
    hintKey: 'settings.mcpHint',
    icon: <TerminalIcon size={14} />,
    group: 'resources',
    keywords: ['settings.mcpServers', 'settings.mcpAdd', 'settings.mcpLayer'],
  },
  {
    id: 'ssh',
    labelKey: 'settings.ssh',
    hintKey: 'settings.sshHint',
    icon: <TerminalIcon size={14} />,
    group: 'resources',
    keywords: ['settings.sshHosts', 'settings.sshImport', 'settings.sshAdd'],
  },
  {
    id: 'plugins',
    labelKey: 'settings.plugins',
    hintKey: 'settings.pluginsHint',
    icon: <BotIcon size={14} />,
    group: 'resources',
    keywords: [
      'settings.pluginsCatalog',
      'settings.pluginsInstalledSection',
      'settings.pluginsApplyPending',
    ],
  },
  {
    id: 'projects',
    labelKey: 'settings.projects',
    hintKey: 'settings.projectsHint',
    icon: <FolderIcon size={14} />,
    group: 'resources',
    keywords: ['settings.projectsList', 'settings.projectAdd', 'settings.projectNewSession'],
  },
  {
    id: 'about',
    labelKey: 'settings.about',
    hintKey: 'settings.aboutHint',
    icon: <InfoIcon size={14} />,
    group: 'system',
    keywords: ['settings.aboutVersion'],
  },
]

export const NAV_GROUPS: { id: NavGroup; labelKey: MessageKey }[] = [
  { id: 'preferences', labelKey: 'settings.groupPreferences' },
  { id: 'resources', labelKey: 'settings.groupResources' },
  { id: 'system', labelKey: 'settings.groupSystem' },
]
