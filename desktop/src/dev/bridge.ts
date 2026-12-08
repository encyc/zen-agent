/** Scripted Tauri bridge for the e2e harness and the dev-browser shim.
 * Installs `window.__TAURI_INTERNALS__` (the surface `invoke`/`listen` read),
 * so the real React shell boots with scripted RPC answers and no `zen` binary
 * or Rust side. Kept free of Node/Playwright imports: `main.tsx` loads it
 * dynamically under `import.meta.env.DEV`; Playwright loads it via harness.
 *
 * This file only assembles: the domain answers live in `bridge-*.ts`, the
 * Tauri IPC surface in `bridgeInternals.ts`, and their shared types in
 * `bridgeTypes.ts`. */

import { handleAutomations } from './bridge-automations.ts'
import { browserHandlers } from './bridgeBrowser.ts'
import { createInternals } from './bridgeInternals.ts'
import { chatHandlers } from './bridgeChat.ts'
import { gitHandlers } from './bridgeGit.ts'
import { handlePlugins } from './pluginsMock.ts'
import { projectHandlers } from './bridgeProject.ts'
import { sessionHandlers } from './bridgeSession.ts'
import { handleUsageStats, settingsHandlers } from './bridgeSettings.ts'
import { workspaceHandlers } from './bridgeWorkspace.ts'
import type { BridgeContext, BridgeHandler, BridgeState } from './bridgeTypes.ts'

export type { BridgeState, Lane, MemoryEntryMock, PendingItemMock } from './bridgeTypes.ts'

const handlers: Record<string, BridgeHandler> = {
  ...chatHandlers,
  ...settingsHandlers,
  ...sessionHandlers,
  ...workspaceHandlers,
  ...gitHandlers,
  ...projectHandlers,
  ...browserHandlers,
  plugins: (ctx, payload) => handlePlugins(ctx.state, payload),
  automations: (ctx, payload) => handleAutomations(ctx.state, payload),
  // Host-level (no resident session): the Usage settings page reads it.
  usage_stats: (ctx, payload) => handleUsageStats(ctx, payload),
}

/** The Rust notification plugin injects a `window.Notification` that records
 * into the plugin; the scripted bridge provides the same shape so a spec can
 * read what the shell would have announced. */
function installNotificationShim(state: BridgeState): void {
  class FakeNotification {
    static permission: NotificationPermission = 'granted'

    static requestPermission = async (): Promise<NotificationPermission> => 'granted'

    onclick: (() => void) | null = null

    onclose: (() => void) | null = null

    constructor(title: string, options?: { body?: string }) {
      state.notifications = [
        ...(state.notifications ?? []),
        { title, body: options?.body ?? '', at: Date.now() },
      ]
    }

    close(): void {}
  }
  ;(window as unknown as { Notification: unknown }).Notification = FakeNotification
}

export function installBridge(state: BridgeState) {
  const callbacks = new Map<number, (payload: unknown) => void>()
  const listeners = new Map<string, ((payload: unknown) => void)[]>()
  const counters = { callback: 1, event: 1, pid: 4242 }

  const ctx: BridgeContext = {
    state,
    currentMode: state.statusMode ?? 'auto',
    currentSessionPath: state.noCurrent === true ? '' : '/sessions/a.jsonl',
    slotSessions: new Map(),
  }

  const respond = async (payload: Record<string, unknown>): Promise<Record<string, unknown>> => {
    const handler = handlers[String(payload.type)]
    if (handler === undefined) {
      return { type: 'error', id: payload.id, message: `unknown request kind: ${String(payload.type)}` }
    }
    return handler(ctx, payload)
  }

  installNotificationShim(state)
  window.__TAURI_INTERNALS__ = createInternals({ ctx, callbacks, listeners, counters, respond })
  // The scripted page is a webview as far as the shell is concerned, so the
  // boot reveal (`isTauri()` → `plugin:window|show`) actually runs.
  window.isTauri = true
  ;(
    window as unknown as { __TAURI_EVENT_PLUGIN_INTERNALS__: unknown }
  ).__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener() {} }
  ;(window as unknown as { __ZEN_E2E__: BridgeState }).__ZEN_E2E__ = state
  ;(window as unknown as { __ZEN_E2E_EMIT__: (event: string, payload: unknown) => void }).__ZEN_E2E_EMIT__ = (
    event,
    payload,
  ) => {
    for (const handler of listeners.get(event) ?? []) handler(payload)
  }
}

export function initialState(overrides: Partial<BridgeState> = {}): BridgeState {
  return {
    running: true,
    pending: [],
    calls: [],
    starts: [],
    dialogSelection: null,
    title: '修复登录超时',
    // Mirror the backend's `_BOOL_PREFS` defaults so a dev-mode Settings page
    // reads the same switch values a real child answers with.
    prefs: { builtin_browser: true, desktop_charts: true },
    ...overrides,
  }
}
