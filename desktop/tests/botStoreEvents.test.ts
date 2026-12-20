/** `handleBotEvent` streaming, delegation, approval, and channel health tests.
 * Run with `node --test tests/botStoreEvents.test.ts`. */

import { beforeEach, test } from 'node:test'
import assert from 'node:assert/strict'
import { useBotStore } from '../src/state/botStore.ts'

beforeEach(() => {
  useBotStore.setState({
    engineStatus: null,
    status: null,
    statusLoaded: false,
    bots: [],
    selectedView: 'room',
    drawer: null,
    roomMessages: [],
    triggers: [],
    sessions: [],
    sessionsError: null,
    detail: null,
    detailKey: null,
    detailError: null,
    tickets: [],
    ticketsLoaded: false,
    ticketsError: null,
    importScanResult: null,
    busyAction: null,
    busyTicket: null,
    notice: null,
    pendingDelegations: {},
  })
})

test('handleBotEvent merges rapid room_delta chunks idempotently and attaches delegation cards', () => {
  useBotStore.setState({
    bots: [
      { id: 'risk-bot', name: 'Risk Bot', enabled: true, runtime_state: 'idle' },
    ],
  })

  const { handleBotEvent } = useBotStore.getState()

  handleBotEvent({
    type: 'bot_event',
    kind: 'bot_state',
    bot_id: 'risk-bot',
    trace_id: 'tr-100',
    session_key: 'sk-1',
    state: 'running',
  })
  assert.equal(useBotStore.getState().bots[0]?.runtime_state, 'running')
  assert.equal(useBotStore.getState().bots[0]?.active_trace_id, 'tr-100')

  handleBotEvent({
    type: 'bot_event',
    kind: 'room_delta',
    message_id: 'room_abc',
    trace_id: 'tr-100',
    bot_id: 'risk-bot',
    sender_name: 'Risk Bot',
    text: 'Checking',
    status: 'streaming',
    is_final: false,
  })
  handleBotEvent({
    type: 'bot_event',
    kind: 'room_delta',
    message_id: 'room_abc',
    trace_id: 'tr-100',
    bot_id: 'risk-bot',
    sender_name: 'Risk Bot',
    text: 'Checking SPD3 metrics...',
    status: 'streaming',
    is_final: false,
  })

  assert.equal(useBotStore.getState().roomMessages.length, 1)
  assert.equal(useBotStore.getState().roomMessages[0]?.text, 'Checking SPD3 metrics...')
  assert.equal(useBotStore.getState().roomMessages[0]?.streaming, true)

  handleBotEvent({
    type: 'bot_event',
    kind: 'delegation_event',
    trace_id: 'tr-100',
    parent_bot_id: 'risk-bot',
    target_bot_id: 'sql-bot',
    session_key: 'sk-sub-1',
    status: 'started',
  })
  handleBotEvent({
    type: 'bot_event',
    kind: 'delegation_event',
    trace_id: 'tr-100',
    parent_bot_id: 'risk-bot',
    target_bot_id: 'sql-bot',
    session_key: 'sk-sub-1',
    status: 'ok',
    tokens_used: 420,
  })

  assert.equal(useBotStore.getState().roomMessages[0]?.delegations?.length, 1)
  assert.equal(useBotStore.getState().roomMessages[0]?.delegations?.[0]?.status, 'ok')
  assert.equal(useBotStore.getState().roomMessages[0]?.delegations?.[0]?.tokens_used, 420)

  handleBotEvent({
    type: 'bot_event',
    kind: 'room_message',
    message: {
      id: 42,
      trace_id: 'tr-100',
      source: 'bot',
      sender_id: 'risk-bot',
      sender_name: 'Risk Bot',
      bot_id: 'risk-bot',
      text: 'SPD3 is 1.8%.',
      created_at: '2026-12-20T10:00:00Z',
    },
  })

  const msgs = useBotStore.getState().roomMessages
  assert.equal(msgs.length, 1)
  assert.equal(msgs[0]?.id, 42)
  assert.equal(msgs[0]?.text, 'SPD3 is 1.8%.')
  assert.equal(msgs[0]?.streaming, false)
  assert.equal(msgs[0]?.delegations?.length, 1)
  assert.equal(msgs[0]?.delegations?.[0]?.target_bot_id, 'sql-bot')

  handleBotEvent({
    type: 'bot_event',
    kind: 'bot_state',
    bot_id: 'risk-bot',
    trace_id: 'tr-100',
    state: 'error',
    error: 'boom',
  })
  assert.equal(useBotStore.getState().bots[0]?.runtime_state, 'error')
  assert.equal(useBotStore.getState().bots[0]?.last_error, 'boom')
})

test('handleBotEvent attaches early delegation_event when room_message arrives later', () => {
  const { handleBotEvent } = useBotStore.getState()
  handleBotEvent({
    type: 'bot_event',
    kind: 'delegation_event',
    trace_id: 'tr-early',
    parent_bot_id: 'lead',
    target_bot_id: 'helper',
    session_key: 'sk-h',
    status: 'started',
  })
  handleBotEvent({
    type: 'bot_event',
    kind: 'room_delta',
    message_id: 'room_early',
    trace_id: 'tr-early',
    bot_id: 'lead',
    sender_name: 'Lead',
    text: 'Working...',
    is_final: false,
  })
  const msg = useBotStore.getState().roomMessages[0]
  assert.equal(msg?.delegations?.length, 1)
  assert.equal(msg?.delegations?.[0]?.target_bot_id, 'helper')
})

test('approval_updated adds pending tickets and marks decided tickets terminal without stale busy state', () => {
  useBotStore.setState({
    engineStatus: { running: true, mode: 'in_process', pending_tickets: 0 },
    busyTicket: 'tk-9',
    busyAction: 'ticket:tk-9',
  })

  const { handleBotEvent } = useBotStore.getState()
  handleBotEvent({
    type: 'bot_event',
    kind: 'approval_updated',
    ticket_id: 'tk-9',
    ticket: {
      ticket_id: 'tk-9',
      trace_id: 'tr-9',
      session_key: 'sk-9',
      bot_id: 'risk-bot',
      request_id: 'req-9',
      tool_name: 'shell',
      args_preview: '{"cmd":"ls"}',
      risk_level: 'high',
      state: 'pending',
    },
  })

  assert.equal(useBotStore.getState().tickets.length, 1)
  assert.equal(useBotStore.getState().tickets[0]?.state, 'pending')
  assert.equal(useBotStore.getState().engineStatus?.pending_tickets, 1)
  assert.equal(useBotStore.getState().busyTicket, null)
  assert.equal(useBotStore.getState().busyAction, null)

  handleBotEvent({
    type: 'bot_event',
    kind: 'approval_updated',
    ticket_id: 'tk-9',
    ok: true,
    ticket: {
      ticket_id: 'tk-9',
      trace_id: 'tr-9',
      session_key: 'sk-9',
      bot_id: 'risk-bot',
      request_id: 'req-9',
      tool_name: 'shell',
      args_preview: '{"cmd":"ls"}',
      risk_level: 'high',
      state: 'approved',
      decided_by: 'feishu-user',
    },
  })

  assert.equal(useBotStore.getState().tickets.length, 1)
  assert.equal(useBotStore.getState().tickets[0]?.state, 'approved')
  assert.equal(useBotStore.getState().tickets[0]?.decided_by, 'feishu-user')
  assert.equal(useBotStore.getState().engineStatus?.pending_tickets, 0)
  assert.equal(useBotStore.getState().busyTicket, null)
  assert.equal(useBotStore.getState().busyAction, null)
})

test('flat IM-originated approval_updated merges without frame.ticket and guards terminal states', () => {
  useBotStore.setState({
    engineStatus: { running: true, mode: 'in_process', pending_tickets: 1 },
    busyTicket: 'tk-im',
    busyAction: 'ticket:tk-im',
    tickets: [
      {
        ticket_id: 'tk-im',
        trace_id: 'tr-im',
        session_key: 'sk-im',
        bot_id: 'risk-bot',
        request_id: 'req-im',
        tool_name: 'shell',
        args_preview: '{"cmd":"rm"}',
        risk_level: 'high',
        state: 'pending',
      },
    ],
  })

  const { handleBotEvent } = useBotStore.getState()
  handleBotEvent({
    type: 'bot_event',
    kind: 'approval_updated',
    ticket_id: 'tk-im',
    action_type: 'approve',
    bot_id: 'risk-bot',
    state: 'approved',
    decided_by: 'dingtalk-user',
    decided_at: '2026-12-20T10:10:00Z',
  })

  let state = useBotStore.getState()
  assert.equal(state.tickets[0]?.state, 'approved')
  assert.equal(state.tickets[0]?.decided_by, 'dingtalk-user')
  assert.equal(state.tickets[0]?.decided_at, '2026-12-20T10:10:00Z')
  assert.equal(state.engineStatus?.pending_tickets, 0)
  assert.equal(state.busyTicket, null)
  assert.equal(state.busyAction, null)

  handleBotEvent({
    type: 'bot_event',
    kind: 'approval_updated',
    ticket_id: 'tk-im',
    state: 'pending',
  })
  handleBotEvent({
    type: 'bot_event',
    kind: 'approval_updated',
    ticket_id: 'tk-im',
    ticket: {
      ticket_id: 'tk-im',
      trace_id: 'tr-im',
      session_key: 'sk-im',
      bot_id: 'risk-bot',
      request_id: 'req-im',
      tool_name: 'shell',
      args_preview: '{"cmd":"rm"}',
      risk_level: 'high',
      state: 'pending',
    },
  })

  state = useBotStore.getState()
  assert.equal(state.tickets[0]?.state, 'approved')
  assert.equal(state.engineStatus?.pending_tickets, 0)
})

test('delegation_event does not attach to desktop_user message and prefers parent_bot_id', () => {
  const { handleBotEvent } = useBotStore.getState()
  handleBotEvent({
    type: 'bot_event',
    kind: 'room_message',
    message: {
      id: 10,
      trace_id: 'tr-del',
      source: 'desktop_user',
      sender_id: 'desktop-user',
      sender_name: 'You',
      bot_id: '',
      text: '@lead please check',
    },
  })

  handleBotEvent({
    type: 'bot_event',
    kind: 'delegation_event',
    trace_id: 'tr-del',
    parent_bot_id: 'lead',
    target_bot_id: 'sql-bot',
    session_key: 'sk-sub',
    status: 'started',
  })

  assert.equal(useBotStore.getState().roomMessages[0]?.delegations?.length, 0)
  assert.equal(useBotStore.getState().pendingDelegations['tr-del']?.length, 1)

  handleBotEvent({
    type: 'bot_event',
    kind: 'room_delta',
    message_id: 'room_lead_1',
    trace_id: 'tr-del',
    bot_id: 'lead',
    sender_name: 'Lead',
    text: 'Checking...',
    is_final: false,
  })
  assert.equal(useBotStore.getState().roomMessages[1]?.delegations?.length, 1)
  assert.equal(useBotStore.getState().roomMessages[1]?.delegations?.[0]?.target_bot_id, 'sql-bot')
  assert.equal(useBotStore.getState().pendingDelegations['tr-del'], undefined)

  handleBotEvent({
    type: 'bot_event',
    kind: 'room_message',
    message: {
      id: 12,
      trace_id: 'tr-del',
      source: 'bot',
      sender_id: 'observer',
      sender_name: 'Observer',
      bot_id: 'observer',
      text: 'Noted.',
    },
  })
  handleBotEvent({
    type: 'bot_event',
    kind: 'delegation_event',
    trace_id: 'tr-del',
    parent_bot_id: 'lead',
    target_bot_id: 'sql-bot',
    session_key: 'sk-sub',
    status: 'ok',
    tokens_used: 99,
  })
  assert.equal(useBotStore.getState().roomMessages[1]?.delegations?.[0]?.status, 'ok')
  assert.equal(useBotStore.getState().roomMessages[2]?.delegations?.length, 0)
})

test('mergeRoomMessage preserves message_id and ignores stale non-final room_delta after final', () => {
  const { handleBotEvent } = useBotStore.getState()
  handleBotEvent({
    type: 'bot_event',
    kind: 'room_delta',
    message_id: 'room_ord',
    trace_id: 'tr-ord',
    bot_id: 'b1',
    sender_name: 'Bot 1',
    text: 'Final text',
    is_final: true,
  })
  handleBotEvent({
    type: 'bot_event',
    kind: 'room_message',
    message: {
      id: 55,
      trace_id: 'tr-ord',
      source: 'bot',
      sender_id: 'b1',
      sender_name: 'Bot 1',
      bot_id: 'b1',
      text: 'Final text',
    },
  })

  assert.equal(useBotStore.getState().roomMessages[0]?.message_id, 'room_ord')
  assert.equal(useBotStore.getState().roomMessages[0]?.is_final, true)

  handleBotEvent({
    type: 'bot_event',
    kind: 'room_delta',
    message_id: 'room_ord',
    trace_id: 'tr-ord',
    bot_id: 'b1',
    sender_name: 'Bot 1',
    text: 'Partial old chunk',
    is_final: false,
  })

  assert.equal(useBotStore.getState().roomMessages.length, 1)
  assert.equal(useBotStore.getState().roomMessages[0]?.text, 'Final text')
  assert.equal(useBotStore.getState().roomMessages[0]?.is_final, true)
  assert.equal(useBotStore.getState().roomMessages[0]?.streaming, false)
})

test('channel_health handles account_id when channel_id is absent', () => {
  const { handleBotEvent } = useBotStore.getState()
  handleBotEvent({
    type: 'bot_event',
    kind: 'channel_health',
    account_id: 'feishu-prod',
    channel_type: 'feishu',
    status: 'healthy',
    detail: 'connected',
  })

  const health = useBotStore.getState().engineStatus?.channels?.['feishu-prod']
  assert.ok(health !== undefined)
  assert.equal(health.id, 'feishu-prod')
  assert.equal(health.type, 'feishu')
  assert.equal(health.status, 'healthy')
  assert.equal(health.detail, 'connected')
})
