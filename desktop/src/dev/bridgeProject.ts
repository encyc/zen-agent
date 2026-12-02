/** The scripted bridge's project domain: open/switch relocation and the
 * resident-host slot the shell switches between. */

import type { BridgeHandler } from './bridgeTypes.ts'

const handleProject: BridgeHandler = async (ctx, payload) => {
  const state = ctx.state
  if (payload.op === 'delete') {
    const root = String(payload.root ?? '')
    state.deletedProjects = [...(state.deletedProjects ?? []), root]
    state.projectOps = [...(state.projectOps ?? []), { op: 'delete', root }]
    ctx.slotSessions.delete(root)
    if (state.activeRoot === root) state.activeRoot = undefined
    return {
      type: 'result',
      id: payload.id,
      ok: true,
      root,
      sessions: 1,
      closed: true,
      active: state.activeRoot ?? '',
      resident: [...ctx.slotSessions.keys()],
    }
  }
  if (payload.op === 'relocate') {
    if (state.relocateError !== undefined) {
      return { type: 'error', id: payload.id, message: state.relocateError }
    }
    const from = String(payload.from ?? '')
    const to = String(payload.to ?? '')
    state.relocations = [...(state.relocations ?? []), { from, to }]
    return {
      type: 'result',
      id: payload.id,
      ok: true,
      old_root: from,
      new_root: to,
      old_key: 'old-key',
      new_key: 'new-key',
      sessions: 2,
      moved: true,
    }
  }
  if (payload.op !== 'open' && payload.op !== 'switch') {
    return { type: 'error', id: payload.id, message: 'unknown project op' }
  }
  if (state.switchError !== undefined) {
    return { type: 'error', id: payload.id, message: state.switchError, code: 'project_failed' }
  }
  const root = String(payload.root ?? '')
  const resume =
    typeof payload.resume === 'string' && payload.resume !== ''
      ? payload.resume
      : undefined
  state.projectOps = [
    ...(state.projectOps ?? []),
    { op: payload.op, root, ...(resume !== undefined ? { resume } : {}) },
  ]
  if (state.switchDelayMs !== undefined) {
    await new Promise((resolve) => setTimeout(resolve, state.switchDelayMs))
  }
  const warm = ctx.slotSessions.has(root)
  if (!warm) ctx.slotSessions.set(root, resume ?? '/sessions/a.jsonl')
  if (payload.background !== true) {
    state.activeRoot = root
    ctx.currentSessionPath = ctx.slotSessions.get(root) ?? ctx.currentSessionPath
  }
  return {
    type: 'result',
    id: payload.id,
    ok: true,
    root,
    key: root,
    session: ctx.slotSessions.get(root) ?? '',
    active: state.activeRoot ?? '',
    resident: [...ctx.slotSessions.keys()],
  }
}

export const projectHandlers: Record<string, BridgeHandler> = { project: handleProject }
