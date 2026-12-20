/** Coding Swarm frontend state: multi-session snapshots, roster updates,
 * ordered deduplicated board messages, dirty worktree confirmation, and
 * member transcript streaming bridge into `subagentLive`. */

import { create } from 'zustand'
import type { RpcClient } from '../rpc/client.ts'
import type {
  HostSwarmActionResult,
  HostSwarmPostResult,
  HostSwarmSnapshotResult,
  MessageView,
  SwarmBoardMessage,
  SwarmMemberRecord,
  SwarmSnapshotView,
  ToolCallView,
} from '../rpc/types.ts'
import { useSessionStore, useWorkPanelStore } from './stores.ts'
import { applySubagentFrame, subagentRows } from './subagentLive.ts'

const SWARM_CALL_PREFIX = 'swarm:'
const SWARM_CALL_SEP = '\0'

export interface DirtyConfirmState {
  sessionPath: string
  action: 'kill_member' | 'close'
  memberName?: string
  message: string
  diffStat: string
  changedFiles: string[]
  unmergedCommits: number
}

export function swarmMemberCallId(sessionPath: string, name: string): string {
  return `${SWARM_CALL_PREFIX}${sessionPath}${SWARM_CALL_SEP}${name}`
}

export function parseSwarmMemberCallId(
  callId: string,
): { sessionPath: string; name: string } | null {
  if (!callId.startsWith(SWARM_CALL_PREFIX)) return null
  const rest = callId.slice(SWARM_CALL_PREFIX.length)
  const idx = rest.lastIndexOf(SWARM_CALL_SEP)
  if (idx < 0) return null
  const sessionPath = rest.slice(0, idx)
  const name = rest.slice(idx + 1)
  if (name === '') return null
  return { sessionPath, name }
}

function normalizeMessages(messages: SwarmBoardMessage[]): SwarmBoardMessage[] {
  const bySeq = new Map<number, SwarmBoardMessage>()
  for (const msg of messages) {
    bySeq.set(msg.seq, msg)
  }
  return [...bySeq.values()].sort((a, b) => a.seq - b.seq)
}

function normalizeSnapshot(raw: SwarmSnapshotView): SwarmSnapshotView {
  const messages = normalizeMessages(Array.isArray(raw.messages) ? raw.messages : [])
  const lastSeq = messages.length > 0 ? messages[messages.length - 1].seq : 0
  return {
    ...raw,
    members: Array.isArray(raw.members) ? [...raw.members] : [],
    messages,
    head_seq: Math.max(typeof raw.head_seq === 'number' ? raw.head_seq : 0, lastSeq),
  }
}

interface StreamCursor {
  seq: number
  liveAssistantId: string | null
}

const streamCursors = new Map<string, StreamCursor>()

function cursorFor(callId: string): StreamCursor {
  let cursor = streamCursors.get(callId)
  if (cursor === undefined) {
    cursor = { seq: 0, liveAssistantId: null }
    streamCursors.set(callId, cursor)
  }
  return cursor
}

function bridgeMemberStream(
  sessionPath: string,
  memberName: string,
  streamEvent: Record<string, unknown>,
): void {
  const callId = swarmMemberCallId(sessionPath, memberName)
  if (subagentRows(callId) === null) return
  const cursor = cursorFor(callId)
  const type = typeof streamEvent.type === 'string' ? streamEvent.type : ''

  if (type === 'message_start') {
    cursor.liveAssistantId = null
    return
  }

  if (type === 'message_update') {
    const delta = typeof streamEvent.delta === 'string' ? streamEvent.delta : ''
    if (delta === '') return
    if (cursor.liveAssistantId === null) {
      const id = `swarm-live-${(cursor.seq += 1)}`
      cursor.liveAssistantId = id
      const view: MessageView = { kind: 'assistant', id, text: delta }
      applySubagentFrame({
        type: 'subagent_event',
        call_id: callId,
        seq: cursor.seq,
        patch: { op: 'append', view },
      })
      return
    }
    cursor.seq += 1
    applySubagentFrame({
      type: 'subagent_event',
      call_id: callId,
      seq: cursor.seq,
      patch: { op: 'delta', id: cursor.liveAssistantId, field: 'text', delta },
    })
    return
  }

  if (type === 'tool_execution_start') {
    cursor.liveAssistantId = null
    const toolCallId =
      typeof streamEvent.tool_call_id === 'string' && streamEvent.tool_call_id !== ''
        ? streamEvent.tool_call_id
        : `tool-${(cursor.seq += 1)}`
    const toolName = typeof streamEvent.tool_name === 'string' ? streamEvent.tool_name : 'tool'
    const argsObj =
      streamEvent.tool_args !== null &&
      typeof streamEvent.tool_args === 'object' &&
      !Array.isArray(streamEvent.tool_args)
        ? (streamEvent.tool_args as Record<string, unknown>)
        : {}
    const view: ToolCallView = {
      kind: 'tool',
      id: `swarm-tool-${toolCallId}`,
      call_id: toolCallId,
      name: toolName,
      args_preview: '',
      args: argsObj,
      details: {},
      status: 'running',
      progress: '',
      result_text: '',
      is_error: false,
      duration_ms: null,
      diff: null,
      started_at: Date.now(),
    }
    cursor.seq += 1
    applySubagentFrame({
      type: 'subagent_event',
      call_id: callId,
      seq: cursor.seq,
      patch: { op: 'replace', view },
    })
    return
  }

  if (type === 'tool_execution_end') {
    const toolCallId =
      typeof streamEvent.tool_call_id === 'string' && streamEvent.tool_call_id !== ''
        ? streamEvent.tool_call_id
        : ''
    if (toolCallId === '') return
    const toolName = typeof streamEvent.tool_name === 'string' ? streamEvent.tool_name : 'tool'
    const isError = streamEvent.is_error === true
    const view: ToolCallView = {
      kind: 'tool',
      id: `swarm-tool-${toolCallId}`,
      call_id: toolCallId,
      name: toolName,
      args_preview: '',
      args: {},
      details: {},
      status: isError ? 'error' : 'ok',
      progress: '',
      result_text: '',
      is_error: isError,
      duration_ms: null,
      diff: null,
      started_at: null,
    }
    cursor.seq += 1
    applySubagentFrame({
      type: 'subagent_event',
      call_id: callId,
      seq: cursor.seq,
      patch: { op: 'replace', view },
    })
    return
  }

  if (type === 'agent_end') {
    cursor.liveAssistantId = null
    cursor.seq += 1
    applySubagentFrame({
      type: 'subagent_event',
      call_id: callId,
      seq: cursor.seq,
      patch: { op: 'end' },
    })
  }
}

interface SwarmStoreState {
  sessions: Record<string, SwarmSnapshotView>
  autoOpenedSessions: Record<string, boolean>
  dirtyConfirm: DirtyConfirmState | null
  busyAction: string | null
  error: string | null
  applySwarmState(
    sessionPath: string,
    snapshot: SwarmSnapshotView,
    opts?: { allowAutoOpen?: boolean },
  ): void
  applyMemberUpdate(sessionPath: string, member: SwarmMemberRecord): void
  applyBoardMessage(sessionPath: string, message: SwarmBoardMessage): void
  applyMemberStream(
    sessionPath: string,
    memberName: string,
    streamEvent: Record<string, unknown>,
  ): void
  loadSnapshot(client: RpcClient, sessionPath: string): Promise<void>
  postMessage(client: RpcClient, text: string, sessionPath: string): Promise<boolean>
  stopAll(client: RpcClient, sessionPath: string): Promise<boolean>
  killMember(
    client: RpcClient,
    name: string,
    sessionPath: string,
    force?: boolean,
  ): Promise<boolean>
  closeSwarm(client: RpcClient, sessionPath: string, force?: boolean): Promise<boolean>
  confirmDirtyAction(client: RpcClient): Promise<boolean>
  dismissDirtyConfirm(): void
  openMemberTranscript(name: string, sessionPath: string): void
  clearError(): void
  reset(): void
}

export const useSwarmStore = create<SwarmStoreState>((set, get) => ({
  sessions: {},
  autoOpenedSessions: {},
  dirtyConfirm: null,
  busyAction: null,
  error: null,

  applySwarmState(sessionPath, snapshot, opts) {
    const normalized = normalizeSnapshot(snapshot)
    const shouldAutoOpen =
      opts?.allowAutoOpen === true &&
      normalized.status === 'active' &&
      get().autoOpenedSessions[sessionPath] !== true

    set((state) => ({
      sessions: { ...state.sessions, [sessionPath]: normalized },
      ...(shouldAutoOpen
        ? { autoOpenedSessions: { ...state.autoOpenedSessions, [sessionPath]: true } }
        : {}),
    }))

    if (shouldAutoOpen) {
      const current = useSessionStore.getState().currentPath
      if (current === null || current === sessionPath) {
        useWorkPanelStore.getState().showTab('swarm')
      }
    }
  },

  applyMemberUpdate(sessionPath, member) {
    set((state) => {
      const existing = state.sessions[sessionPath]
      if (existing === undefined) return state
      const index = existing.members.findIndex((entry) => entry.name === member.name)
      const members =
        index >= 0
          ? existing.members.map((entry, idx) => (idx === index ? member : entry))
          : [...existing.members, member]
      return {
        sessions: {
          ...state.sessions,
          [sessionPath]: {
            ...existing,
            members,
            updated_at: Math.max(existing.updated_at, member.updated_at),
          },
        },
      }
    })
  },

  applyBoardMessage(sessionPath, message) {
    set((state) => {
      const existing = state.sessions[sessionPath]
      if (existing === undefined) return state
      const messages = normalizeMessages([...existing.messages, message])
      return {
        sessions: {
          ...state.sessions,
          [sessionPath]: {
            ...existing,
            messages,
            head_seq: Math.max(existing.head_seq, message.seq),
          },
        },
      }
    })
  },

  applyMemberStream(sessionPath, memberName, streamEvent) {
    bridgeMemberStream(sessionPath, memberName, streamEvent)
  },

  async loadSnapshot(client, sessionPath) {
    if (sessionPath === '') return
    try {
      const frame = await client.send<HostSwarmSnapshotResult | { type: 'error'; message?: string }>(
        { type: 'swarm_snapshot', session_path: sessionPath },
      )
      if (frame.type !== 'result' || frame.ok !== true) return
      const key = frame.session_path || sessionPath
      if (frame.snapshot === null) {
        set((state) => {
          if (!(key in state.sessions)) return state
          const next = { ...state.sessions }
          delete next[key]
          return { sessions: next }
        })
        return
      }
      get().applySwarmState(key, frame.snapshot, { allowAutoOpen: false })
    } catch {
      // Transient RPC or offline host: leave current snapshot state untouched.
    }
  },

  async postMessage(client, text, sessionPath) {
    const trimmed = text.trim()
    if (trimmed === '' || sessionPath === '') return false
    set({ busyAction: 'post', error: null })
    try {
      const frame = await client.send<HostSwarmPostResult | { type: 'error'; message?: string }>({
        type: 'swarm_post',
        text: trimmed,
        session_path: sessionPath,
      })
      if (frame.type !== 'result' || frame.ok !== true) {
        const message = 'message' in frame && typeof frame.message === 'string' ? frame.message : 'post failed'
        set({ error: message })
        return false
      }
      get().applyBoardMessage(frame.session_path || sessionPath, frame.message)
      return true
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
      return false
    } finally {
      set({ busyAction: null })
    }
  },

  async stopAll(client, sessionPath) {
    if (sessionPath === '') return false
    set({ busyAction: 'stop_all', error: null })
    try {
      const frame = await client.send<HostSwarmActionResult | { type: 'error'; message?: string }>({
        type: 'swarm_action',
        action: 'stop_all',
        session_path: sessionPath,
      })
      if (frame.type !== 'result' || frame.ok !== true) {
        const message = 'message' in frame && typeof frame.message === 'string' ? frame.message : 'stop_all failed'
        set({ error: message })
        return false
      }
      return true
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
      return false
    } finally {
      set({ busyAction: null })
    }
  },

  async killMember(client, name, sessionPath, force = false) {
    if (sessionPath === '' || name === '') return false
    set({ busyAction: `kill:${name}`, error: null })
    try {
      const frame = await client.send<HostSwarmActionResult | { type: 'error'; message?: string }>({
        type: 'swarm_action',
        action: 'kill_member',
        name,
        force,
        session_path: sessionPath,
      })
      if (frame.type === 'result' && frame.ok === false && frame.dirty === true) {
        set({
          dirtyConfirm: {
            sessionPath: frame.session_path || sessionPath,
            action: 'kill_member',
            memberName: name,
            message: frame.message || '',
            diffStat: frame.diff_stat ?? '',
            changedFiles: Array.isArray(frame.changed_files) ? frame.changed_files : [],
            unmergedCommits: typeof frame.unmerged_commits === 'number' ? frame.unmerged_commits : 0,
          },
        })
        return false
      }
      if (frame.type !== 'result' || frame.ok !== true) {
        const message = 'message' in frame && typeof frame.message === 'string' ? frame.message : 'kill_member failed'
        set({ error: message })
        return false
      }
      set({ dirtyConfirm: null })
      return true
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
      return false
    } finally {
      set({ busyAction: null })
    }
  },

  async closeSwarm(client, sessionPath, force = false) {
    if (sessionPath === '') return false
    set({ busyAction: 'close', error: null })
    try {
      const frame = await client.send<HostSwarmActionResult | { type: 'error'; message?: string }>({
        type: 'swarm_action',
        action: 'close',
        force,
        session_path: sessionPath,
      })
      if (frame.type === 'result' && frame.ok === false && frame.dirty === true) {
        set({
          dirtyConfirm: {
            sessionPath: frame.session_path || sessionPath,
            action: 'close',
            message: frame.message || '',
            diffStat: frame.diff_stat ?? '',
            changedFiles: Array.isArray(frame.changed_files) ? frame.changed_files : [],
            unmergedCommits: typeof frame.unmerged_commits === 'number' ? frame.unmerged_commits : 0,
          },
        })
        return false
      }
      if (frame.type !== 'result' || frame.ok !== true) {
        const message = 'message' in frame && typeof frame.message === 'string' ? frame.message : 'close failed'
        set({ error: message })
        return false
      }
      set({ dirtyConfirm: null })
      return true
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) })
      return false
    } finally {
      set({ busyAction: null })
    }
  },

  async confirmDirtyAction(client) {
    const pending = get().dirtyConfirm
    if (pending === null) return false
    if (pending.action === 'kill_member' && pending.memberName) {
      return get().killMember(client, pending.memberName, pending.sessionPath, true)
    }
    return get().closeSwarm(client, pending.sessionPath, true)
  },

  dismissDirtyConfirm() {
    set({ dirtyConfirm: null })
  },

  openMemberTranscript(name, sessionPath) {
    useWorkPanelStore.getState().openSubagent({
      callId: swarmMemberCallId(sessionPath, name),
      name,
    })
  },

  clearError() {
    set({ error: null })
  },

  reset() {
    streamCursors.clear()
    set({
      sessions: {},
      autoOpenedSessions: {},
      dirtyConfirm: null,
      busyAction: null,
      error: null,
    })
  },
}))
