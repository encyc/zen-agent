import type { ZenShellConfig } from './types.ts'

export const DEFAULT_SHELL_CONFIG: ZenShellConfig = {
  appId: 'zenagent',
  features: {
    newChatButton: true,
    automationsNav: true,
    pluginsNav: true,
  },
  slots: {},
}
