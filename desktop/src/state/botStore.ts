/** The Bot workbench store: local in-process Bot engine lifecycle, specs,
 * collaboration room timeline, triggers, sessions, approvals, and live
 * `bot_event` stream reduction over the host-level `bot` RPC. */

import { create } from 'zustand'
import { setBotEventListener } from '../rpc/client.ts'

export interface BotSessionSummary {
  session_key: string
  tenant_id: string
  project_id: string
  bot_id: string
  channel_id: string
  chat_id: string
  thread_id: string
  session_path: string
  updated_at: string
}

export interface BotTranscriptView {
  kind: string
  text?: string
  [key: string]: unknown
}

export interface BotSessionDetail {
  session_key: string
  bot_id: string
  channel_id?: string
  chat_id?: string
  session_path: string
  updated_at?: string
  read_only: true
  transcript: BotTranscriptView[]
  total?: number
}

export type BotTicketState =
  | 'pending'
  | 'approved'
  | 'approved_session'
  | 'denied'
  | 'expired'
  | 'orphaned'

export interface BotApprovalTicket {
  ticket_id: string
  trace_id: string
  session_key: string
  bot_id: string
  request_id: string
  tool_name: string
  args_preview: string
  risk_level: string
  card_message_id?: string | null
  state: BotTicketState
  expires_at?: string
  decided_by?: string | null
  decided_at?: string | null
  created_at?: string
}

export interface BotChannelHealth {
  id: string
  type: string
  status: string
  detail?: string
  error?: string
}

export interface BotEngineStatus {
  running: boolean
  mode?: string
  source?: string
  bots_dir?: string
  data_dir?: string
  channels?: Record<string, BotChannelHealth>
  pending_tickets?: number
  last_error?: string | null
  error?: string
  [key: string]: unknown
}

export type BotStatus = BotEngineStatus

export interface BotTriggerSummary {
  id?: string
  trigger_id?: string
  bot_id?: string
  bot_name?: string
  type: string
  schedule: string
  prompt?: string
  deliver_to?: { channel_id: string; target_id: string } | null
  enabled: boolean
  unattended_policy?: string
  next_run_at?: string | null
  last_run_at?: string | null
  last_status?: string | null
  [key: string]: unknown
}

export interface BotChannelSummary {
  id: string
  type: string
  transport?: string
  credentials_ref?: string
  [key: string]: unknown
}

export interface BotSummary {
  id: string
  name: string
  description?: string
  enabled: boolean
  tenant_id?: string
  project_id?: string
  version?: string | number
  read_only?: boolean
  skills?: string[]
  extra_skill_dirs?: string[]
  channels?: BotChannelSummary[]
  triggers?: BotTriggerSummary[]
  path?: string
  spec?: Record<string, unknown>
  runtime_state?: string
  last_error?: string | null
  active_trace_id?: string | null
  active_session_key?: string | null
  [key: string]: unknown
}

export interface BotDelegationEvent {
  trace_id: string
  parent_bot_id: string
  target_bot_id: string
  session_key?: string
  status: string
  tokens_used?: number
  error?: string
}

export interface BotRoomMessage {
  id: number | string
  message_id?: string
  trace_id: string
  source: string
  sender_id: string
  sender_name: string
  bot_id: string
  text: string
  card?: Record<string, unknown> | null
  card_json?: string | null
  parent_message_id?: number | null
  created_at?: string
  status?: string
  is_final?: boolean
  streaming?: boolean
  delegations?: BotDelegationEvent[]
}

export interface BotImportSkill {
  name: string
  description: string
  skill_dir: string
  file_path: string
}

export interface BotImportDraft {
  id: string
  name: string
  description: string
  system_prompt: string
  skills_allow: string[]
  extra_skill_dirs: string[]
  workspace_root: string
  read_only: boolean
}

export interface BotImportScanResult {
  directory: string
  mode: string
  warning?: string | null
  shared_skills: string[]
  skills: BotImportSkill[]
  drafts: BotImportDraft[]
}

export type BotSelectedView = 'room' | { botId: string }

export type BotWorkbenchDrawer =
  | null
  | { kind: 'approval'; ticketId: string }
  | { kind: 'transcript'; sessionKey: string }
  | { kind: 'editor'; botId: string | null }
  | { kind: 'importer' }

export interface BotEventFrame {
  type?: string
  kind: string
  [key: string]: unknown
}

export type BotDecision = 'allow' | 'always' | 'deny'

type Send = (payload: Record<string, unknown>) => Promise<unknown>

let transport: Send | null = null

export class BotBridgeError extends Error {
  code: string | undefined
  constructor(message: string, code?: string) {
    super(message)
    this.code = code
  }
}

/** Test injection point; production leaves it on the app store's client. */
export function setBotTransport(send: Send | null): void {
  transport = send
}

function defaultSend(payload: Record<string, unknown>): Promise<unknown> {
  return import('./appStore.ts').then((module) =>
    module.useAppStore.getState().client().send(payload),
  )
}

function extractBotError(reply: Record<string, unknown>): BotBridgeError {
  const err = reply.error
  if (typeof err === 'string' && err.trim()) {
    return new BotBridgeError(err)
  }
  if (err && typeof err === 'object') {
    const obj = err as { code?: string; message?: string }
    const msg = obj.message ?? (typeof reply.message === 'string' ? reply.message : undefined)
    return new BotBridgeError(msg ?? 'bot request failed', obj.code)
  }
  const msg = typeof reply.message === 'string' ? reply.message : undefined
  return new BotBridgeError(msg ?? 'bot request failed')
}

async function botSend(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
  const send = transport ?? defaultSend
  const reply = (await send({ type: 'bot', ...payload })) as Record<string, unknown>
  if (
    reply !== null &&
    typeof reply === 'object' &&
    (reply as { type?: string }).type === 'error'
  ) {
    throw extractBotError(reply)
  }
  if ((reply as { ok?: boolean }).ok === false) {
    throw extractBotError(reply)
  }
  return reply
}

const messageOf = (error: unknown): string =>
  error instanceof Error ? error.message : String(error)

const str = (value: unknown, fallback = ''): string =>
  typeof value === 'string' ? value : fallback

function upsertDelegation(
  list: BotDelegationEvent[] | undefined,
  next: BotDelegationEvent,
): BotDelegationEvent[] {
  const items = list ? [...list] : []
  const idx = items.findIndex(
    (d) =>
      d.parent_bot_id === next.parent_bot_id &&
      d.target_bot_id === next.target_bot_id &&
      (d.session_key ?? '') === (next.session_key ?? ''),
  )
  if (idx >= 0) {
    items[idx] = { ...items[idx], ...next }
  } else {
    items.push(next)
  }
  return items
}

function mergeDelegationLists(
  base: BotDelegationEvent[] | undefined,
  incoming: BotDelegationEvent[] | undefined,
): BotDelegationEvent[] {
  let out = base ? [...base] : []
  if (incoming) {
    for (const item of incoming) {
      out = upsertDelegation(out, item)
    }
  }
  return out
}

function upsertBot(bots: BotSummary[], next: BotSummary): BotSummary[] {
  const idx = bots.findIndex((b) => b.id === next.id)
  if (idx >= 0) {
    const existing = bots[idx]!
    const copy = [...bots]
    copy[idx] = {
      ...existing,
      ...next,
      runtime_state: next.runtime_state ?? existing.runtime_state,
      last_error: next.last_error !== undefined ? next.last_error : existing.last_error,
      active_trace_id:
        next.active_trace_id !== undefined ? next.active_trace_id : existing.active_trace_id,
      active_session_key:
        next.active_session_key !== undefined
          ? next.active_session_key
          : existing.active_session_key,
    }
    return copy
  }
  return [...bots, next]
}

const TERMINAL_TICKET_STATES = new Set<string>([
  'approved',
  'approved_session',
  'denied',
  'expired',
  'orphaned',
])

const isTerminalTicketState = (s: string | undefined): boolean =>
  s !== undefined && TERMINAL_TICKET_STATES.has(s)

function upsertTicket(
  tickets: BotApprovalTicket[],
  next: BotApprovalTicket,
): BotApprovalTicket[] {
  const idx = tickets.findIndex((t) => t.ticket_id === next.ticket_id)
  if (idx >= 0) {
    const existing = tickets[idx]!
    if (isTerminalTicketState(existing.state) && next.state === 'pending') {
      return tickets
    }
    const copy = [...tickets]
    copy[idx] = { ...existing, ...next }
    return copy
  }
  return [next, ...tickets]
}

function countPending(tickets: BotApprovalTicket[]): number {
  let n = 0
  for (const t of tickets) {
    if (t.state === 'pending') n += 1
  }
  return n
}

function mergeRoomMessage(
  messages: BotRoomMessage[],
  raw: Record<string, unknown>,
  pendingDelegations: Record<string, BotDelegationEvent[]>,
): { roomMessages: BotRoomMessage[]; pendingDelegations: Record<string, BotDelegationEvent[]> } {
  const traceId = str(raw.trace_id)
  const botId = str(raw.bot_id)
  const source = str(raw.source, 'bot')
  const incomingId = raw.id as number | string
  const pending = traceId ? pendingDelegations[traceId] : undefined
  let nextPending = pendingDelegations
  if (pending && traceId) {
    nextPending = { ...pendingDelegations }
    delete nextPending[traceId]
  }

  let idx = messages.findIndex((m) => m.id === incomingId)
  if (idx < 0 && traceId && source === 'bot') {
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      const m = messages[i]!
      if (
        m.trace_id === traceId &&
        m.source === 'bot' &&
        (m.streaming === true || typeof m.message_id === 'string') &&
        (!botId || !m.bot_id || m.bot_id === botId)
      ) {
        idx = i
        break
      }
    }
  }

  const existing = idx >= 0 ? messages[idx] : undefined
  const preservedMessageId =
    existing?.message_id ??
    (typeof raw.message_id === 'string' && raw.message_id ? raw.message_id : undefined)

  const normalized: BotRoomMessage = {
    id: incomingId,
    ...(preservedMessageId ? { message_id: preservedMessageId } : {}),
    trace_id: traceId,
    source,
    sender_id: str(raw.sender_id),
    sender_name: str(raw.sender_name),
    bot_id: botId,
    text: str(raw.text),
    card: (raw.card as Record<string, unknown> | null | undefined) ?? null,
    card_json: (raw.card_json as string | null | undefined) ?? null,
    parent_message_id: (raw.parent_message_id as number | null | undefined) ?? null,
    ...(typeof raw.created_at === 'string' ? { created_at: raw.created_at } : {}),
    is_final: true,
    streaming: false,
    delegations: mergeDelegationLists(
      Array.isArray(raw.delegations) ? (raw.delegations as BotDelegationEvent[]) : undefined,
      pending,
    ),
  }

  if (existing !== undefined) {
    const copy = [...messages]
    copy[idx] = {
      ...normalized,
      delegations: mergeDelegationLists(existing.delegations, normalized.delegations),
    }
    return { roomMessages: copy, pendingDelegations: nextPending }
  }
  return { roomMessages: [...messages, normalized], pendingDelegations: nextPending }
}

export interface BotStoreState {
  // Workbench state
  engineStatus: BotEngineStatus | null
  bots: BotSummary[]
  selectedView: BotSelectedView
  drawer: BotWorkbenchDrawer
  roomMessages: BotRoomMessage[]
  triggers: BotTriggerSummary[]
  sessions: BotSessionSummary[]
  tickets: BotApprovalTicket[]
  importScanResult: BotImportScanResult | null
  busyAction: string | null
  notice: string | null
  pendingDelegations: Record<string, BotDelegationEvent[]>

  // Legacy / detail fields retained for existing BotPage.tsx compatibility
  status: BotStatus | null
  statusLoaded: boolean
  sessionsError: string | null
  detail: BotSessionDetail | null
  detailKey: string | null
  detailError: string | null
  ticketsLoaded: boolean
  ticketsError: string | null
  busyTicket: string | null

  // Workbench actions
  bootstrap(): Promise<void>
  handleBotEvent(frame: BotEventFrame | Record<string, unknown>): void
  startEngine(): Promise<boolean>
  stopEngine(): Promise<boolean>
  saveBot(spec: Record<string, unknown>): Promise<BotSummary | null>
  toggleBot(botId: string, enabled: boolean): Promise<boolean>
  deleteBot(botId: string): Promise<boolean>
  setSecret(key: string, value: string): Promise<string | null>
  scanDirectory(directory: string, useLlm?: boolean): Promise<BotImportScanResult | null>
  applyImport(drafts: BotImportDraft[], model?: string): Promise<number | null>
  sendRoomMessage(
    text: string,
    mentions?: string[],
    defaultBotId?: string,
    images?: string[],
  ): Promise<boolean>
  runTriggerNow(triggerId: string, botId?: string): Promise<boolean>
  decideTicket(ticketId: string, decision: BotDecision): Promise<boolean>
  selectView(view: BotSelectedView): void
  openDrawer(drawer: BotWorkbenchDrawer): void
  closeDrawer(): void

  // Existing BotPage.tsx actions
  refreshStatus(streaming: boolean): Promise<void>
  refreshSessions(): Promise<void>
  openSession(sessionKey: string): Promise<void>
  closeSession(): void
  refreshTickets(state?: BotTicketState | 'all'): Promise<void>
  decide(ticketId: string, decision: BotDecision): Promise<boolean>
  clearNotice(): void
}

export const useBotStore = create<BotStoreState>((set, get) => ({
  engineStatus: null,
  bots: [],
  selectedView: 'room',
  drawer: null,
  roomMessages: [],
  triggers: [],
  sessions: [],
  tickets: [],
  importScanResult: null,
  busyAction: null,
  notice: null,
  pendingDelegations: {},

  status: null,
  statusLoaded: false,
  sessionsError: null,
  detail: null,
  detailKey: null,
  detailError: null,
  ticketsLoaded: false,
  ticketsError: null,
  busyTicket: null,

  async bootstrap(): Promise<void> {
    await Promise.allSettled([
      get().refreshStatus(false),
      botSend({ op: 'bots.list' }).then((reply) => {
        if (Array.isArray(reply.bots)) {
          set({ bots: reply.bots as BotSummary[] })
        }
      }),
      botSend({ op: 'room.history', limit: 50 }).then((reply) => {
        if (Array.isArray(reply.messages)) {
          set((state) => {
            let roomMessages: BotRoomMessage[] = []
            let pendingDelegations = state.pendingDelegations
            for (const row of reply.messages as Record<string, unknown>[]) {
              const merged = mergeRoomMessage(roomMessages, row, pendingDelegations)
              roomMessages = merged.roomMessages
              pendingDelegations = merged.pendingDelegations
            }
            for (const live of state.roomMessages) {
              const exists = roomMessages.some(
                (m) =>
                  m.id === live.id ||
                  (live.message_id &&
                    (m.message_id === live.message_id ||
                      String(m.id) === live.message_id)),
              )
              if (!exists) {
                roomMessages.push(live)
              }
            }
            return { roomMessages, pendingDelegations }
          })
        }
      }),
      botSend({ op: 'triggers.list' }).then((reply) => {
        if (Array.isArray(reply.triggers)) {
          set({ triggers: reply.triggers as BotTriggerSummary[] })
        }
      }),
      get().refreshSessions(),
      get().refreshTickets('pending'),
    ])
  },

  handleBotEvent(frame: BotEventFrame | Record<string, unknown>): void {
    const kind = str(frame.kind)
    if (!kind) return

    switch (kind) {
      case 'engine_status': {
        const rawStatus =
          frame.status !== null && typeof frame.status === 'object'
            ? (frame.status as BotEngineStatus)
            : (frame as unknown as BotEngineStatus)
        set({ engineStatus: rawStatus, status: rawStatus, statusLoaded: true })
        return
      }

      case 'channel_status':
      case 'channel_health': {
        const channelId = str(frame.channel_id) || str(frame.account_id)
        if (!channelId) return
        set((state) => {
          const prev = state.engineStatus ?? { running: false }
          const channels: Record<string, BotChannelHealth> = {
            ...(prev.channels ?? {}),
            [channelId]: {
              id: channelId,
              type: str(frame.channel_type, prev.channels?.[channelId]?.type ?? ''),
              status: str(frame.status, 'unknown'),
              detail: str(frame.detail),
            },
          }
          const next = { ...prev, channels }
          return { engineStatus: next, status: next }
        })
        return
      }

      case 'channel_error': {
        const channelId = str(frame.channel_id) || str(frame.account_id)
        const errorText = str(frame.error)
        set((state) => {
          const prev = state.engineStatus ?? { running: false }
          const channels: Record<string, BotChannelHealth> = channelId
            ? {
                ...(prev.channels ?? {}),
                [channelId]: {
                  id: channelId,
                  type: str(frame.channel_type, prev.channels?.[channelId]?.type ?? ''),
                  status: str(frame.status, 'error'),
                  error: errorText,
                  detail: errorText,
                },
              }
            : { ...(prev.channels ?? {}) }
          const next = { ...prev, channels }
          return {
            engineStatus: next,
            status: next,
            ...(errorText ? { notice: errorText } : {}),
          }
        })
        return
      }

      case 'bot_state': {
        const botId = str(frame.bot_id)
        const runtimeState = str(frame.state)
        if (!botId) return
        set((state) => {
          const idx = state.bots.findIndex((b) => b.id === botId)
          if (idx < 0) return state
          const copy = [...state.bots]
          const prev = copy[idx]!
          copy[idx] = {
            ...prev,
            runtime_state: runtimeState || prev.runtime_state,
            active_trace_id:
              typeof frame.trace_id === 'string' ? frame.trace_id : prev.active_trace_id,
            active_session_key:
              typeof frame.session_key === 'string'
                ? frame.session_key
                : prev.active_session_key,
            last_error:
              typeof frame.error === 'string'
                ? frame.error
                : runtimeState === 'running' || runtimeState === 'idle'
                  ? null
                  : prev.last_error,
          }
          return { bots: copy }
        })
        return
      }

      case 'bot_error': {
        const botId = str(frame.bot_id)
        const errorText = str(frame.error)
        set((state) => {
          let nextBots = state.bots
          if (botId) {
            const idx = state.bots.findIndex((b) => b.id === botId)
            if (idx >= 0) {
              nextBots = [...state.bots]
              nextBots[idx] = {
                ...nextBots[idx]!,
                runtime_state: 'error',
                last_error: errorText || 'bot error',
              }
            }
          }
          return {
            bots: nextBots,
            ...(errorText ? { notice: errorText } : {}),
          }
        })
        return
      }

      case 'bots_updated': {
        const action = str(frame.action)
        if ((action === 'save' || action === 'toggle') && frame.bot && typeof frame.bot === 'object') {
          const bot = frame.bot as BotSummary
          if (bot.id) {
            set((state) => ({ bots: upsertBot(state.bots, bot) }))
          }
          return
        }
        if (action === 'delete') {
          const botId = str(frame.bot_id)
          if (!botId) return
          set((state) => ({
            bots: state.bots.filter((b) => b.id !== botId),
            selectedView:
              typeof state.selectedView === 'object' && state.selectedView.botId === botId
                ? 'room'
                : state.selectedView,
          }))
        }
        return
      }

      case 'room_delta': {
        const msgId = str(frame.message_id)
        const traceId = str(frame.trace_id)
        const botId = str(frame.bot_id)
        const isFinal = Boolean(frame.is_final)
        set((state) => {
          const messages = state.roomMessages
          let idx = -1
          if (msgId) {
            idx = messages.findIndex(
              (m) => m.message_id === msgId || String(m.id) === msgId,
            )
          }
          if (idx < 0 && traceId) {
            for (let i = messages.length - 1; i >= 0; i -= 1) {
              const m = messages[i]!
              if (
                m.trace_id === traceId &&
                m.source === 'bot' &&
                m.streaming === true &&
                (!botId || !m.bot_id || m.bot_id === botId)
              ) {
                idx = i
                break
              }
            }
          }

          const pending = traceId ? state.pendingDelegations[traceId] : undefined
          let nextPending = state.pendingDelegations
          if (pending && traceId) {
            nextPending = { ...state.pendingDelegations }
            delete nextPending[traceId]
          }

          if (idx >= 0) {
            const existing = messages[idx]!
            if (existing.is_final === true && !isFinal) {
              return state
            }
            const copy = [...messages]
            copy[idx] = {
              ...existing,
              message_id: msgId || existing.message_id,
              trace_id: traceId || existing.trace_id,
              bot_id: botId || existing.bot_id,
              sender_name: str(frame.sender_name, existing.sender_name),
              text: str(frame.text, existing.text),
              card:
                frame.card !== undefined
                  ? (frame.card as Record<string, unknown> | null)
                  : existing.card,
              status: str(frame.status, existing.status ?? ''),
              is_final: isFinal,
              streaming: !isFinal,
              delegations: mergeDelegationLists(existing.delegations, pending),
            }
            return { roomMessages: copy, pendingDelegations: nextPending }
          }

          const created: BotRoomMessage = {
            id: msgId || `delta_${traceId || Date.now()}`,
            message_id: msgId || undefined,
            trace_id: traceId,
            source: 'bot',
            sender_id: botId,
            sender_name: str(frame.sender_name, botId),
            bot_id: botId,
            text: str(frame.text),
            card: (frame.card as Record<string, unknown> | null | undefined) ?? null,
            status: str(frame.status),
            is_final: isFinal,
            streaming: !isFinal,
            delegations: pending ? [...pending] : [],
          }
          return {
            roomMessages: [...messages, created],
            pendingDelegations: nextPending,
          }
        })
        return
      }

      case 'room_message': {
        const raw = frame.message
        if (!raw || typeof raw !== 'object') return
        set((state) =>
          mergeRoomMessage(
            state.roomMessages,
            raw as Record<string, unknown>,
            state.pendingDelegations,
          ),
        )
        return
      }

      case 'delegation_event': {
        const traceId = str(frame.trace_id)
        if (!traceId) return
        const event: BotDelegationEvent = {
          trace_id: traceId,
          parent_bot_id: str(frame.parent_bot_id),
          target_bot_id: str(frame.target_bot_id),
          ...(typeof frame.session_key === 'string' ? { session_key: frame.session_key } : {}),
          status: str(frame.status, 'started'),
          ...(typeof frame.tokens_used === 'number' ? { tokens_used: frame.tokens_used } : {}),
          ...(typeof frame.error === 'string' ? { error: frame.error } : {}),
        }
        set((state) => {
          const messages = state.roomMessages
          const parentBotId = event.parent_bot_id
          let parentIdx = -1
          if (parentBotId) {
            for (let i = messages.length - 1; i >= 0; i -= 1) {
              const m = messages[i]!
              if (
                m.trace_id === traceId &&
                m.source === 'bot' &&
                m.bot_id === parentBotId
              ) {
                parentIdx = i
                break
              }
            }
          }
          if (parentIdx < 0) {
            for (let i = messages.length - 1; i >= 0; i -= 1) {
              if (messages[i]!.trace_id === traceId && messages[i]!.source === 'bot') {
                parentIdx = i
                break
              }
            }
          }
          if (parentIdx >= 0) {
            const copy = [...messages]
            const parent = copy[parentIdx]!
            copy[parentIdx] = {
              ...parent,
              delegations: upsertDelegation(parent.delegations, event),
            }
            return { roomMessages: copy }
          }
          return {
            pendingDelegations: {
              ...state.pendingDelegations,
              [traceId]: upsertDelegation(state.pendingDelegations[traceId], event),
            },
          }
        })
        return
      }

      case 'approval_updated': {
        const rawTicket =
          frame.ticket && typeof frame.ticket === 'object'
            ? (frame.ticket as BotApprovalTicket)
            : null
        const ticketId = str(frame.ticket_id, rawTicket?.ticket_id ?? '')
        set((state) => {
          let nextTickets = state.tickets
          if (rawTicket && rawTicket.ticket_id) {
            nextTickets = upsertTicket(state.tickets, rawTicket)
          } else if (
            ticketId &&
            (typeof frame.state === 'string' || typeof frame.action_type === 'string')
          ) {
            const idx = state.tickets.findIndex((t) => t.ticket_id === ticketId)
            if (idx >= 0) {
              const existing = state.tickets[idx]!
              const incomingState =
                typeof frame.state === 'string' ? (frame.state as BotTicketState) : undefined
              if (
                incomingState === undefined ||
                !(isTerminalTicketState(existing.state) && incomingState === 'pending')
              ) {
                const copy = [...state.tickets]
                copy[idx] = {
                  ...existing,
                  ...(incomingState !== undefined ? { state: incomingState } : {}),
                  ...(frame.decided_by !== undefined
                    ? { decided_by: frame.decided_by as string | null }
                    : {}),
                  ...(frame.decided_at !== undefined
                    ? { decided_at: frame.decided_at as string | null }
                    : {}),
                  ...(typeof frame.risk_level === 'string'
                    ? { risk_level: frame.risk_level }
                    : {}),
                  ...(typeof frame.bot_id === 'string' ? { bot_id: frame.bot_id } : {}),
                  ...(typeof frame.tool_name === 'string'
                    ? { tool_name: frame.tool_name }
                    : {}),
                  ...(typeof frame.args_preview === 'string'
                    ? { args_preview: frame.args_preview }
                    : {}),
                  ...(typeof frame.expires_at === 'string'
                    ? { expires_at: frame.expires_at }
                    : {}),
                }
                nextTickets = copy
              }
            }
          }
          const nextStatus = state.engineStatus
            ? { ...state.engineStatus, pending_tickets: countPending(nextTickets) }
            : state.engineStatus
          return {
            tickets: nextTickets,
            engineStatus: nextStatus,
            status: nextStatus,
            busyTicket:
              ticketId && state.busyTicket === ticketId ? null : state.busyTicket,
            busyAction:
              ticketId && state.busyAction === `ticket:${ticketId}`
                ? null
                : state.busyAction,
          }
        })
        return
      }

      default:
        return
    }
  },

  async startEngine(): Promise<boolean> {
    set({ busyAction: 'engine.start', notice: null })
    try {
      const reply = (await botSend({ op: 'engine.start' })) as unknown as BotEngineStatus
      set({
        engineStatus: reply,
        status: reply,
        statusLoaded: true,
        busyAction: null,
      })
      return true
    } catch (error) {
      set({ busyAction: null, notice: messageOf(error) })
      return false
    }
  },

  async stopEngine(): Promise<boolean> {
    set({ busyAction: 'engine.stop', notice: null })
    try {
      const reply = (await botSend({ op: 'engine.stop' })) as unknown as BotEngineStatus
      set({
        engineStatus: reply,
        status: reply,
        statusLoaded: true,
        busyAction: null,
      })
      return true
    } catch (error) {
      set({ busyAction: null, notice: messageOf(error) })
      return false
    }
  },

  async saveBot(spec: Record<string, unknown>): Promise<BotSummary | null> {
    set({ busyAction: 'bots.save', notice: null })
    try {
      const reply = await botSend({ op: 'bots.save', spec })
      const bot = reply.bot as BotSummary | undefined
      if (bot && bot.id) {
        set((state) => ({ bots: upsertBot(state.bots, bot), busyAction: null }))
        return bot
      }
      set({ busyAction: null })
      return null
    } catch (error) {
      set({ busyAction: null, notice: messageOf(error) })
      return null
    }
  },

  async toggleBot(botId: string, enabled: boolean): Promise<boolean> {
    set({ busyAction: `bots.toggle:${botId}`, notice: null })
    try {
      const reply = await botSend({ op: 'bots.toggle', bot_id: botId, enabled })
      const bot = reply.bot as BotSummary | undefined
      set((state) => ({
        bots: bot?.id
          ? upsertBot(state.bots, bot)
          : state.bots.map((b) => (b.id === botId ? { ...b, enabled } : b)),
        busyAction: null,
      }))
      return true
    } catch (error) {
      set({ busyAction: null, notice: messageOf(error) })
      return false
    }
  },

  async deleteBot(botId: string): Promise<boolean> {
    set({ busyAction: `bots.delete:${botId}`, notice: null })
    try {
      await botSend({ op: 'bots.delete', bot_id: botId })
      set((state) => ({
        bots: state.bots.filter((b) => b.id !== botId),
        selectedView:
          typeof state.selectedView === 'object' && state.selectedView.botId === botId
            ? 'room'
            : state.selectedView,
        busyAction: null,
      }))
      return true
    } catch (error) {
      set({ busyAction: null, notice: messageOf(error) })
      return false
    }
  },

  async setSecret(key: string, value: string): Promise<string | null> {
    set({ busyAction: 'secrets.set', notice: null })
    try {
      const reply = await botSend({ op: 'secrets.set', key, value })
      set({ busyAction: null })
      return typeof reply.ref === 'string' ? reply.ref : null
    } catch (error) {
      set({ busyAction: null, notice: messageOf(error) })
      return null
    }
  },

  async scanDirectory(
    directory: string,
    useLlm = true,
  ): Promise<BotImportScanResult | null> {
    set({ busyAction: 'import.scan', notice: null })
    try {
      const reply = await botSend({
        op: 'import.scan_directory',
        directory,
        use_llm: useLlm,
      })
      const result: BotImportScanResult = {
        directory: str(reply.directory, directory),
        mode: str(reply.mode, 'deterministic'),
        warning: typeof reply.warning === 'string' ? reply.warning : null,
        shared_skills: Array.isArray(reply.shared_skills)
          ? (reply.shared_skills as string[])
          : [],
        skills: Array.isArray(reply.skills) ? (reply.skills as BotImportSkill[]) : [],
        drafts: Array.isArray(reply.drafts) ? (reply.drafts as BotImportDraft[]) : [],
      }
      set({ importScanResult: result, busyAction: null })
      return result
    } catch (error) {
      set({ busyAction: null, notice: messageOf(error) })
      return null
    }
  },

  async applyImport(drafts: BotImportDraft[], model?: string): Promise<number | null> {
    set({ busyAction: 'import.apply', notice: null })
    try {
      const reply = await botSend({
        op: 'import.apply',
        drafts,
        ...(model ? { model } : {}),
      })
      const count = typeof reply.count === 'number' ? reply.count : drafts.length
      await Promise.allSettled([
        botSend({ op: 'bots.list' }).then((res) => {
          if (Array.isArray(res.bots)) set({ bots: res.bots as BotSummary[] })
        }),
        botSend({ op: 'triggers.list' }).then((res) => {
          if (Array.isArray(res.triggers)) {
            set({ triggers: res.triggers as BotTriggerSummary[] })
          }
        }),
      ])
      set({ importScanResult: null, busyAction: null })
      return count
    } catch (error) {
      set({ busyAction: null, notice: messageOf(error) })
      return null
    }
  },

  async sendRoomMessage(
    text: string,
    mentions: string[] = [],
    defaultBotId?: string,
    images?: string[],
  ): Promise<boolean> {
    set({ notice: null })
    try {
      const cleanImages = Array.isArray(images)
        ? images.filter((item) => typeof item === 'string' && item.trim() !== '')
        : []
      const reply = await botSend({
        op: 'room.send',
        text,
        mentions,
        ...(defaultBotId ? { default_bot_id: defaultBotId } : {}),
        ...(cleanImages.length > 0 ? { images: cleanImages } : {}),
      })
      if (reply.record && typeof reply.record === 'object') {
        set((state) =>
          mergeRoomMessage(
            state.roomMessages,
            reply.record as Record<string, unknown>,
            state.pendingDelegations,
          ),
        )
      }
      return true
    } catch (error) {
      set({ notice: messageOf(error) })
      return false
    }
  },

  async runTriggerNow(triggerId: string, botId?: string): Promise<boolean> {
    const resolvedBotId =
      botId ??
      get().triggers.find((tr) => tr.trigger_id === triggerId || tr.id === triggerId)?.bot_id ??
      ''
    set({ busyAction: `trigger:${triggerId}`, notice: null })
    try {
      await botSend({
        op: 'triggers.run_now',
        bot_id: resolvedBotId,
        trigger_id: triggerId,
      })
      set({ busyAction: null })
      return true
    } catch (error) {
      set({ busyAction: null, notice: messageOf(error) })
      return false
    }
  },

  async decideTicket(ticketId: string, decision: BotDecision): Promise<boolean> {
    set({ busyTicket: ticketId, busyAction: `ticket:${ticketId}`, notice: null })
    try {
      const reply = await botSend({
        op: 'approvals.decide',
        ticket_id: ticketId,
        decision,
      })
      const resultObj =
        reply.result && typeof reply.result === 'object'
          ? (reply.result as { ticket?: BotApprovalTicket | null })
          : null
      const updatedTicket = resultObj?.ticket ?? null
      set((state) => {
        const nextTickets =
          updatedTicket && updatedTicket.ticket_id
            ? upsertTicket(state.tickets, updatedTicket)
            : state.tickets
        const nextStatus = state.engineStatus
          ? { ...state.engineStatus, pending_tickets: countPending(nextTickets) }
          : state.engineStatus
        return {
          tickets: nextTickets,
          engineStatus: nextStatus,
          status: nextStatus,
          busyTicket: null,
          busyAction: null,
          notice: null,
        }
      })
      return true
    } catch (error) {
      set({ busyTicket: null, busyAction: null, notice: messageOf(error) })
      return false
    }
  },

  selectView(view: BotSelectedView): void {
    set({ selectedView: view })
  },

  openDrawer(drawer: BotWorkbenchDrawer): void {
    set({ drawer })
    if (drawer?.kind === 'transcript') {
      void get().openSession(drawer.sessionKey)
    }
  },

  closeDrawer(): void {
    set({ drawer: null })
  },

  // ------------------------------------------------ legacy BotPage actions

  async refreshStatus(streaming: boolean): Promise<void> {
    if (streaming) return
    try {
      const reply = await botSend({ op: 'status' })
      const status = reply as unknown as BotEngineStatus
      set({ engineStatus: status, status, statusLoaded: true })
    } catch (error) {
      const offline: BotEngineStatus = { running: false, error: messageOf(error) }
      set({ engineStatus: offline, status: offline, statusLoaded: true })
    }
  },

  async refreshSessions(): Promise<void> {
    try {
      const reply = await botSend({ op: 'sessions.list' })
      const sessions = Array.isArray(reply.sessions)
        ? (reply.sessions as BotSessionSummary[])
        : []
      set({ sessions, sessionsError: null })
    } catch (error) {
      set({ sessionsError: messageOf(error) })
    }
  },

  async openSession(sessionKey: string): Promise<void> {
    set({ detailKey: sessionKey, detailError: null })
    try {
      const reply = await botSend({ op: 'sessions.read', session_key: sessionKey })
      if (reply.session_key !== sessionKey) return
      set({ detail: reply as unknown as BotSessionDetail, detailError: null })
    } catch (error) {
      set({ detail: null, detailError: messageOf(error) })
    }
  },

  closeSession(): void {
    set({ detail: null, detailKey: null, detailError: null })
  },

  async refreshTickets(state: BotTicketState | 'all' = 'pending'): Promise<void> {
    try {
      const reply = await botSend({
        op: 'approvals.list',
        state: state === 'all' ? '' : state,
      })
      const tickets = Array.isArray(reply.tickets)
        ? (reply.tickets as BotApprovalTicket[])
        : []
      set({ tickets, ticketsLoaded: true, ticketsError: null })
    } catch (error) {
      set({ ticketsError: messageOf(error), ticketsLoaded: true })
    }
  },

  decide(ticketId: string, decision: BotDecision): Promise<boolean> {
    return get().decideTicket(ticketId, decision)
  },

  clearNotice(): void {
    set({ notice: null })
  },
}))

setBotEventListener((frame) => {
  useBotStore.getState().handleBotEvent(frame)
})
