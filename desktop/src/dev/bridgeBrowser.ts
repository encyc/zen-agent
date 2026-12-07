/** Scripted bridge handlers for `browser_*` ops in dev / Playwright e2e. */

import type { BridgeHandler } from './bridgeTypes.ts'

function currentBrowserState(state: Record<string, unknown>): Record<string, unknown> {
  const existing = state.browserState as Record<string, unknown> | undefined
  if (existing !== undefined) return existing
  const initial: Record<string, unknown> = {
    phase: 'off',
    takeover: false,
    waiting_calls: 0,
    viewport: { width: 1280, height: 800 },
  }
  state.browserState = initial
  return initial
}

const handleWatch: BridgeHandler = (ctx, payload) => {
  const bState = currentBrowserState(ctx.state as unknown as Record<string, unknown>)
  return { type: 'result', id: payload.id, ok: true, state: { ...bState } }
}

const handleUnwatch: BridgeHandler = (ctx, payload) => {
  const bState = currentBrowserState(ctx.state as unknown as Record<string, unknown>)
  bState.takeover = false
  return { type: 'result', id: payload.id, ok: true }
}

const handleTakeover: BridgeHandler = (ctx, payload) => {
  const bState = currentBrowserState(ctx.state as unknown as Record<string, unknown>)
  bState.takeover = payload.on === true && bState.phase === 'live'
  return { type: 'result', id: payload.id, ok: true, state: { ...bState } }
}

const handleSimpleOk: BridgeHandler = (_ctx, payload) => ({
  type: 'result',
  id: payload.id,
  ok: true,
})

const handleDialog: BridgeHandler = (ctx, payload) => {
  const bState = currentBrowserState(ctx.state as unknown as Record<string, unknown>)
  bState.dialog = null
  return { type: 'result', id: payload.id, ok: true }
}

export const browserHandlers: Record<string, BridgeHandler> = {
  browser_watch: handleWatch,
  browser_unwatch: handleUnwatch,
  browser_takeover: handleTakeover,
  browser_input: handleSimpleOk,
  browser_key: handleSimpleOk,
  browser_text: handleSimpleOk,
  browser_dialog: handleDialog,
}
