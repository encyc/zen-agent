/** The Bot page's data: local Bot Gateway status, sessions, and the approval
 * queue, read over the host-level `bot` RPC (design §4.2). Everything here is
 * read-only except deciding an approval ticket. */

import { create } from 'zustand'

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

export interface BotStatus {
  running: boolean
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

async function botSend(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
  const send = transport ?? defaultSend
  const reply = (await send({ type: 'bot', ...payload })) as Record<string, unknown>
  if (
    reply !== null &&
    typeof reply === 'object' &&
    (reply as { type?: string }).type === 'error'
  ) {
    const error = (reply as { error?: { code?: string; message?: string }; message?: string }).error
    throw new BotBridgeError(
      error?.message ?? (reply as { message?: string }).message ?? 'bot request failed',
      error?.code,
    )
  }
  if ((reply as { ok?: boolean }).ok === false) {
    const error = (reply as { error?: { code?: string; message?: string } }).error
    throw new BotBridgeError(error?.message ?? 'bot request failed', error?.code)
  }
  return reply
}

export interface BotStoreState {
  status: BotStatus | null
  statusLoaded: boolean
  sessions: BotSessionSummary[]
  sessionsError: string | null
  detail: BotSessionDetail | null
  detailKey: string | null
  detailError: string | null
  tickets: BotApprovalTicket[]
  ticketsLoaded: boolean
  ticketsError: string | null
  busyTicket: string | null
  notice: string | null

  refreshStatus(streaming: boolean): Promise<void>
  refreshSessions(): Promise<void>
  openSession(sessionKey: string): Promise<void>
  closeSession(): void
  refreshTickets(state?: BotTicketState | 'all'): Promise<void>
  decide(ticketId: string, decision: BotDecision): Promise<boolean>
  clearNotice(): void
}

const messageOf = (error: unknown): string =>
  error instanceof Error ? error.message : String(error)

export const useBotStore = create<BotStoreState>((set) => ({
  status: null,
  statusLoaded: false,
  sessions: [],
  sessionsError: null,
  detail: null,
  detailKey: null,
  detailError: null,
  tickets: [],
  ticketsLoaded: false,
  ticketsError: null,
  busyTicket: null,
  notice: null,

  async refreshStatus(streaming: boolean): Promise<void> {
    if (streaming) return
    try {
      const reply = await botSend({ op: 'status' })
      const status = reply as unknown as BotStatus
      set({ status, statusLoaded: true })
    } catch (error) {
      set({
        status: { running: false, error: messageOf(error) },
        statusLoaded: true,
      })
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

  async decide(ticketId: string, decision: BotDecision): Promise<boolean> {
    set({ busyTicket: ticketId, notice: null })
    try {
      await botSend({ op: 'approvals.decide', ticket_id: ticketId, decision })
      set({ busyTicket: null, notice: null })
      return true
    } catch (error) {
      set({ busyTicket: null, notice: messageOf(error) })
      return false
    }
  },

  clearNotice(): void {
    set({ notice: null })
  },
}))
