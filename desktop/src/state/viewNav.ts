/** Leaving a page for the conversation. The shell swaps the whole center
 * column between views, so every user action that opens a session — a sidebar
 * row, a new conversation, a fork — has to name its destination view or it
 * changes state behind the page and looks dead. Pages call this before their
 * async work so the click answers immediately. */

import { useSettingsStore } from './stores.ts'

export function showConversation(): void {
  useSettingsStore.getState().setView('chat')
}
