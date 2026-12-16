/** The Bot store: host-level `bot` RPC ops, error mapping, and the approval
 * decision path. Run with `node --test tests/botStore.test.ts`. */

import { beforeEach, test } from 'node:test'
import assert from 'node:assert/strict'
import {
  BotBridgeError,
  setBotTransport,
  useBotStore,
} from '../src/state/botStore.ts'

type Sent = Record<string, unknown>

function reset(): void {
  useBotStore.setState({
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
  })
}

let sent: Sent[] = []

beforeEach(() => {
  reset()
  sent = []
  setBotTransport(null)
})

test('refreshStatus marks the gateway offline when the bridge refuses', async () => {
  setBotTransport(async (payload) => {
    sent.push(payload)
    throw new Error('bridge down')
  })
  await useBotStore.getState().refreshStatus(false)
  const state = useBotStore.getState()
  assert.equal(state.status?.running, false)
  assert.equal(state.statusLoaded, true)
  assert.equal(sent[0]?.type, 'bot')
  assert.equal(sent[0]?.op, 'status')
})

test('refreshStatus skips polling while the page is not live', async () => {
  setBotTransport(async (payload) => {
    sent.push(payload)
    return { type: 'result', ok: true, running: true }
  })
  await useBotStore.getState().refreshStatus(true)
  assert.equal(sent.length, 0)
  assert.equal(useBotStore.getState().statusLoaded, false)
})

test('refreshSessions and openSession read the bot session list and detail', async () => {
  setBotTransport(async (payload) => {
    sent.push(payload)
    if (payload.op === 'sessions.list') {
      return {
        type: 'result',
        ok: true,
        sessions: [
          {
            session_key: 't1:p1:bot-1:dingtalk:c1:',
            tenant_id: 't1',
            project_id: 'p1',
            bot_id: 'bot-1',
            channel_id: 'dingtalk',
            chat_id: 'c1',
            thread_id: '',
            session_path: '/tmp/s.jsonl',
            updated_at: '2026-12-16T10:00:00+00:00',
          },
        ],
      }
    }
    return {
      type: 'result',
      ok: true,
      session_key: 't1:p1:bot-1:dingtalk:c1:',
      bot_id: 'bot-1',
      session_path: '/tmp/s.jsonl',
      read_only: true,
      transcript: [{ kind: 'assistant', text: 'hi' }],
      total: 1,
    }
  })
  await useBotStore.getState().refreshSessions()
  assert.equal(useBotStore.getState().sessions.length, 1)
  await useBotStore.getState().openSession('t1:p1:bot-1:dingtalk:c1:')
  assert.equal(useBotStore.getState().detail?.read_only, true)
  assert.equal(sent[1]?.op, 'sessions.read')
  assert.equal(sent[1]?.session_key, 't1:p1:bot-1:dingtalk:c1:')
})

test('refreshTickets passes the requested state through', async () => {
  setBotTransport(async (payload) => {
    sent.push(payload)
    return {
      type: 'result',
      ok: true,
      tickets: [
        {
          ticket_id: 'tk-1',
          trace_id: 'tr-1',
          session_key: 's',
          bot_id: 'bot-1',
          request_id: 'req',
          tool_name: 'bash',
          args_preview: '{}',
          risk_level: 'high',
          state: 'pending',
        },
      ],
    }
  })
  await useBotStore.getState().refreshTickets('pending')
  assert.equal(sent[0]?.op, 'approvals.list')
  assert.equal(sent[0]?.state, 'pending')
  assert.equal(useBotStore.getState().tickets.length, 1)
  await useBotStore.getState().refreshTickets('all')
  assert.equal(sent[1]?.state, '')
})

test('decide posts allow|always|deny and surfaces a refusal message', async () => {
  setBotTransport(async (payload) => {
    sent.push(payload)
    if (payload.ticket_id === 'tk-2') {
      return {
        type: 'result',
        ok: false,
        error: { code: 'gateway_offline', message: 'not running' },
      }
    }
    return { type: 'result', ok: true, status_code: 200 }
  })
  const ok = await useBotStore.getState().decide('tk-1', 'always')
  assert.equal(ok, true)
  assert.equal(sent[0]?.op, 'approvals.decide')
  assert.equal(sent[0]?.decision, 'always')
  assert.equal(useBotStore.getState().notice, null)

  const refused = await useBotStore.getState().decide('tk-2', 'deny')
  assert.equal(refused, false)
  assert.equal(useBotStore.getState().notice, 'not running')
  assert.equal(useBotStore.getState().busyTicket, null)
})

test('error frames surface their wire message on the store', async () => {
  setBotTransport(async () => ({
    type: 'error',
    message: 'no resident slot',
    code: 'session_invalid',
  }))
  await useBotStore.getState().refreshSessions()
  assert.equal(useBotStore.getState().sessionsError, 'no resident slot')

  setBotTransport(async () => ({
    type: 'result',
    ok: false,
    error: { code: 'unknown_op', message: 'bad op' },
  }))
  await useBotStore.getState().refreshTickets('pending')
  assert.equal(useBotStore.getState().ticketsError, 'bad op')
  assert.equal(useBotStore.getState().ticketsLoaded, true)
  assert.ok(new BotBridgeError('x', 'code').code === 'code')
})
