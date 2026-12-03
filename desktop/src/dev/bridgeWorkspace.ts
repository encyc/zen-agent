/** The scripted bridge's workspace domain: the seeded filesystem answers and
 * the memory-manager CRUD the rightbar drives. */

import { mockFsExists } from './fsMock.ts'
import type { BridgeHandler, MemoryEntryMock } from './bridgeTypes.ts'

const handleFsList: BridgeHandler = (ctx, payload) => {
  const path = String(payload.path ?? '')
  return {
    type: 'result',
    id: payload.id,
    ok: true,
    path,
    entries: ctx.state.fsEntries?.[path] ?? [],
    truncated: false,
  }
}

const handleFsIndex: BridgeHandler = (ctx, payload) => ({
  type: 'result',
  id: payload.id,
  ok: true,
  entries: ctx.state.fsIndex ?? [],
  truncated: false,
})

const handleFsRead: BridgeHandler = (ctx, payload) => {
  const file = ctx.state.fsFiles?.[String(payload.path ?? '')]
  if (file === undefined) return { type: 'error', message: 'not found' }
  return { type: 'result', id: payload.id, ok: true, file }
}

const handleFsExists: BridgeHandler = (ctx, payload) => {
  const path = String(payload.path ?? '')
  return {
    type: 'result',
    id: payload.id,
    ok: true,
    path,
    exists: mockFsExists(ctx.state, path),
  }
}

const handleMemory: BridgeHandler = (ctx, payload) => {
  const state = ctx.state
  const entries = state.memory ?? []
  if (payload.op === 'list') {
    return { type: 'result', id: payload.id, ok: true, entries }
  }
  if (payload.op === 'create') {
    const entry: MemoryEntryMock = {
      id: `c${String(entries.length + 1).padStart(3, '0')}`,
      title: String(payload.title ?? ''),
      body: String(payload.body ?? ''),
      created: '2026-11-07T10:00:00',
      updated: '2026-11-07T10:00:00',
      source: 'ui',
    }
    state.memory = [...entries, entry]
    return { type: 'result', id: payload.id, ok: true, entry }
  }
  if (payload.op === 'update') {
    const id = String(payload.entry_id ?? '')
    const current = entries.find((entry) => entry.id === id)
    if (current === undefined) {
      return { type: 'error', id: payload.id, message: `memory entry not found: ${id}` }
    }
    const entry: MemoryEntryMock = {
      ...current,
      title: String(payload.title ?? ''),
      body: String(payload.body ?? ''),
      updated: '2026-11-07T11:00:00',
    }
    state.memory = entries.map((item) => (item.id === id ? entry : item))
    return { type: 'result', id: payload.id, ok: true, entry }
  }
  if (payload.op === 'delete') {
    const id = String(payload.entry_id ?? '')
    const deleted = entries.some((entry) => entry.id === id)
    state.memory = entries.filter((entry) => entry.id !== id)
    return { type: 'result', id: payload.id, ok: true, deleted }
  }
  return {
    type: 'error',
    id: payload.id,
    message: `unknown memory op: ${String(payload.op)}`,
  }
}

const handleMemoryState: BridgeHandler = (ctx, payload) => {
  const state = ctx.state
  const root = String(payload.project ?? ctx.state.activeRoot ?? '')
  const switches = state.memorySwitch ?? {}
  const enabled = switches[root] === true
  return {
    type: 'result',
    id: payload.id,
    ok: true,
    root,
    enabled,
    source: switches[root] === undefined ? 'default' : 'pref',
    entries: (state.memory ?? []).length,
  }
}

const handleMemorySet: BridgeHandler = (ctx, payload) => {
  const state = ctx.state
  const root = String(payload.project ?? ctx.state.activeRoot ?? '')
  const switches = { ...(state.memorySwitch ?? {}) }
  switches[root] = payload.enabled === true
  state.memorySwitch = switches
  return handleMemoryState(ctx, { ...payload, project: root }) as never
}

export const workspaceHandlers: Record<string, BridgeHandler> = {
  fs_list: handleFsList,
  fs_index: handleFsIndex,
  fs_read: handleFsRead,
  fs_exists: handleFsExists,
  memory: handleMemory,
  memory_state: handleMemoryState,
  memory_set: handleMemorySet,
}
