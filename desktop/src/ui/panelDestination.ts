/** Which list the panel beside the rail shows. The rail names the place and
 * the panel is that place's list, so the two must agree on what a view is.
 * A view that is not a destination — the conversation, or settings, which is
 * opened from the rail's foot — leaves the panel on the sessions. */

export type PanelDestination = 'chat' | 'automations' | 'bot'

export function panelDestination(view: string): PanelDestination {
  return view === 'automations' || view === 'bot' ? view : 'chat'
}
