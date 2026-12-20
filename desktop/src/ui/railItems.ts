/** What the destination rail names. Pure, so the order and the flags can be
 * pinned without rendering: sessions first (it is the reason the app opens),
 * then the two work surfaces, then Plugins only where a shell pins it. */

import type { MessageKey } from '../i18n/messages.ts'

export type RailDestination = 'chat' | 'automations' | 'bot' | 'plugins'

export interface RailItem {
  id: RailDestination
  label: MessageKey
}

export interface RailFeatures {
  automationsNav?: boolean
  pluginsNav?: boolean
  pluginsRail?: boolean
}

export function railItems(features: RailFeatures | undefined): RailItem[] {
  const items: RailItem[] = [
    { id: 'chat', label: 'sidebar.sessions' },
    { id: 'automations', label: 'panel.automations.title' },
    { id: 'bot', label: 'panel.bot.title' },
  ]
  if (features?.automationsNav === false) items.splice(1, 1)
  // Two keys, one meaning: `pluginsRail` asks for the destination, and
  // `pluginsNav` off takes the built-in Plugins surface away entirely.
  if (features?.pluginsRail === true && features.pluginsNav !== false) {
    items.push({ id: 'plugins', label: 'panel.overview.plugins' })
  }
  return items
}
