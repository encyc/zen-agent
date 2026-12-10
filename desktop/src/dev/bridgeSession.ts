/** The scripted bridge's session domain: the list answer (with the live
 * automation round row) and the resume/export/pending queue ops. */

import { withAutomationRunRow } from './bridge-automations.ts'
import type { BridgeContext, BridgeHandler, Lane } from './bridgeTypes.ts'

const relocatedPath = (ctx: BridgeContext, from: string) => {
  const moves = (ctx.state.relocations ?? []).filter((move) => move.from === from)
  return moves.length > 0 ? moves[moves.length - 1].to : from
}

const mockSessions = (ctx: BridgeContext, id: unknown, scope: unknown) => {
  const state = ctx.state
  const deleted = new Set(state.deletedProjects ?? [])
  const rows = withAutomationRunRow(state.sessionRows ?? [
      {
        path: '/sessions/a.jsonl',
        name: 'a',
        title: state.title,
        project: 'p',
        project_path: relocatedPath(ctx, '/work/p'),
        messages: 4,
        current: ctx.currentSessionPath === '/sessions/a.jsonl',
        pinned: false,
        created_at: 1,
        updated_at: 2,
        model: 'deepseek-flash',
        derived_from: '',
      },
      {
        path: '/sessions/b.jsonl',
        name: 'b',
        title: '另一个会话',
        project: 'p',
        project_path: relocatedPath(ctx, '/work/p'),
        messages: 2,
        current: ctx.currentSessionPath === '/sessions/b.jsonl',
        pinned: false,
        created_at: 1,
        updated_at: 1,
        model: 'deepseek-flash',
        derived_from: '',
      },
      ...Array.from({ length: Math.max(0, (state.projectSessions ?? 2) - 2) }, (_, index) => {
        const ordinal = index + 3
        return {
          path: `/sessions/p${ordinal}.jsonl`,
          name: `p${ordinal}`,
          title: `额外会话 ${ordinal}`,
          project: 'p',
          messages: 1,
          current: false,
          pinned: false,
          created_at: 1,
          updated_at: 1,
          model: 'deepseek-flash',
          derived_from: '',
        }
      }),
      ...(scope === 'all'
        ? [
            {
              path: '/sessions/c.jsonl',
              name: 'c',
              title: '另一个项目',
              project: 'q',
              project_path: '/work/q',
              messages: 1,
              current: false,
              pinned: false,
              created_at: 1,
              updated_at: 1,
              model: 'deepseek-flash',
              derived_from: '',
            },
            ...(state.sessionProjects ?? []).map((root, index) => ({
              path: `/sessions/extra${index}.jsonl`,
              name: `extra${index}`,
              title: `会话项目 ${root}`,
              project: root.split('/').filter(Boolean).at(-1) ?? 'extra',
              project_path: root,
              messages: 1,
              current: false,
              pinned: false,
              created_at: 1,
              updated_at: 3,
              model: 'deepseek-flash',
              derived_from: '',
            })),
          ]
        : []),
    ], ctx.currentSessionPath, state.sessionRows !== undefined)
  return {
    type: 'result',
    id,
    ok: true,
    scope: scope === 'all' ? 'all' : 'project',
    // A real delete trashes the project's transcripts; the fake drops them
    // from every later listing so the rail cannot get its row back.
    sessions: rows.filter(
      (row) => !deleted.has(String((row as { project_path?: unknown }).project_path ?? '')),
    ),
  }
}

const handleSession: BridgeHandler = (ctx, payload) => {
  const state = ctx.state
  switch (payload.op) {
    case 'list':
      // The mock never archives anything: an `archived: 'only'` listing
      // (the settings panel's data) answers empty, like a real store
      // with an empty .archive.json sidecar would.
      if (payload.archived === 'only') {
        return { type: 'result', id: payload.id, ok: true, scope: payload.scope, sessions: [] }
      }
      return mockSessions(ctx, payload.id, payload.scope)
    case 'resume':
      ctx.currentSessionPath = String(payload.path)
      if (state.activeRoot !== undefined) {
        ctx.slotSessions.set(state.activeRoot, ctx.currentSessionPath)
      }
      return { type: 'result', id: payload.id, ok: true }
    case 'export': {
      if (state.failExport) return { type: 'error', message: '导出失败' }
      const suffix = payload.format === 'html' ? '.html' : '.md'
      return {
        type: 'result',
        id: payload.id,
        ok: true,
        path: String(payload.path).replace(/\.jsonl$/, suffix),
      }
    }
    case 'promote': {
      const target = state.pending.find((item) => item.id === payload.pending_id)
      if (target === undefined) {
        return { type: 'result', id: payload.id, ok: true, outcome: 'missing' }
      }
      const nextId = Math.max(0, ...state.pending.map((item) => item.id)) + 1
      state.pending = state.pending.map((item) =>
        item.id === payload.pending_id
          ? { ...item, id: nextId, lane: 'steer' as Lane }
          : item,
      )
      return { type: 'result', id: payload.id, ok: true, outcome: 'ok' }
    }
    case 'dequeue': {
      let index = -1
      if (typeof payload.pending_id === 'number') {
        index = state.pending.findIndex((item) => item.id === payload.pending_id)
      } else {
        for (let position = state.pending.length - 1; position >= 0; position -= 1) {
          if (state.pending[position].lane === 'queue') {
            index = position
            break
          }
        }
      }
      const taken = index >= 0 ? state.pending.splice(index, 1)[0] : undefined
      return {
        type: 'result',
        id: payload.id,
        ok: true,
        dequeued: taken !== undefined,
        text: taken?.text ?? null,
      }
    }
    case 'interrupt_pending': {
      state.pending = state.pending.filter((item) => item.id !== payload.pending_id)
      return { type: 'result', id: payload.id, ok: true, sent: true }
    }
    case 'pending_drop': {
      const before = state.pending.length
      state.pending = state.pending.filter((item) => item.id !== payload.pending_id)
      return { type: 'result', id: payload.id, ok: true, dropped: state.pending.length < before }
    }
    case 'clear_continuations':
      state.continuing = 0
      return { type: 'result', id: payload.id, ok: true }
    case 'clear_pending': {
      const cleared = state.pending.length
      state.pending = []
      return { type: 'result', id: payload.id, ok: true, cleared }
    }
    case 'clear_todos': {
      const phases = (state.todos ?? []) as { tasks?: unknown[] }[]
      const cleared = phases.reduce((sum, phase) => sum + (phase.tasks?.length ?? 0), 0)
      state.todos = []
      return { type: 'result', id: payload.id, ok: true, cleared }
    }
    default:
      return { type: 'result', id: payload.id, ok: true }
  }
}

export const sessionHandlers: Record<string, BridgeHandler> = { session: handleSession }
