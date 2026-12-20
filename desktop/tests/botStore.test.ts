/** The Bot store: host-level `bot` RPC ops, workbench drawer/view state,
 * bootstrap ordering, and approval decisions.
 * Run with `node --test tests/botStore.test.ts`. */

import { beforeEach, test } from 'node:test'
import assert from 'node:assert/strict'
import {
  BotBridgeError,
  setBotTransport,
  useBotStore,
} from '../src/state/botStore.ts'
import { RpcClient, _useBridge, setBotEventListener } from '../src/rpc/client.ts'

type Sent = Record<string, unknown>

function reset(): void {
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
  assert.equal(state.engineStatus?.running, false)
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

test('error frames surface object and string wire messages on the store', async () => {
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

  // String error payload (e.g. from room.send / approvals.decide)
  setBotTransport(async () => ({
    type: 'result',
    ok: false,
    error: 'room adapter crashed',
  }))
  const sentOk = await useBotStore.getState().sendRoomMessage('hello', [], 'b1')
  assert.equal(sentOk, false)
  assert.equal(useBotStore.getState().notice, 'room adapter crashed')
})

test('saveBot, toggleBot, deleteBot, setSecret, scanDirectory, applyImport, sendRoomMessage, runTriggerNow send exact RPC ops', async () => {
  setBotTransport(async (payload) => {
    sent.push(payload)
    switch (payload.op) {
      case 'engine.start':
        return { type: 'result', ok: true, running: true, mode: 'in_process' }
      case 'engine.stop':
        return { type: 'result', ok: true, running: false, mode: 'idle' }
      case 'bots.save':
        return {
          type: 'result',
          ok: true,
          bot: { id: 'ops-bot', name: 'Ops Bot', enabled: true },
          path: '/tmp/ops-bot.yaml',
        }
      case 'bots.toggle':
        return {
          type: 'result',
          ok: true,
          bot: { id: 'ops-bot', name: 'Ops Bot', enabled: false },
          path: '/tmp/ops-bot.yaml',
        }
      case 'bots.delete':
        return { type: 'result', ok: true, bot_id: 'ops-bot', deleted: true }
      case 'secrets.set':
        return { type: 'result', ok: true, ref: 'secret://feishu_secret' }
      case 'import.scan_directory':
        return {
          type: 'result',
          ok: true,
          directory: '/tmp/skills',
          mode: 'deterministic',
          warning: null,
          shared_skills: [],
          skills: [{ name: 's1', description: 'Skill 1', skill_dir: '/tmp/skills/s1', file_path: '/tmp/skills/s1/SKILL.md' }],
          drafts: [{ id: 's1', name: 'Skill 1', description: 'Skill 1', system_prompt: '', skills_allow: ['s1'], extra_skill_dirs: ['/tmp/skills/s1'], workspace_root: '/tmp/skills', read_only: true }],
        }
      case 'import.apply':
        return { type: 'result', ok: true, saved: ['/tmp/s1.yaml'], count: 1 }
      case 'bots.list':
        return { type: 'result', ok: true, bots: [{ id: 's1', name: 'Skill 1', enabled: true }] }
      case 'triggers.list':
        return {
          type: 'result',
          ok: true,
          triggers: [{ bot_id: 's1', trigger_id: 'daily', type: 'cron', schedule: '0 9 * * *', enabled: true }],
        }
      case 'room.send':
        return {
          type: 'result',
          ok: true,
          message_id: 7,
          trace_id: 'tr-room-1',
          mentions: ['s1'],
          record: {
            id: 7,
            trace_id: 'tr-room-1',
            source: 'desktop_user',
            sender_id: 'desktop-user',
            sender_name: 'You',
            bot_id: '',
            text: '@s1 hello',
          },
        }
      case 'triggers.run_now':
        return { type: 'result', ok: true, triggered: true, bot_id: 's1', trigger_id: 'daily' }
      default:
        return { type: 'result', ok: true }
    }
  })

  const store = useBotStore.getState()

  assert.equal(await store.startEngine(), true)
  assert.equal(useBotStore.getState().engineStatus?.running, true)

  assert.equal(await store.stopEngine(), true)
  assert.equal(useBotStore.getState().engineStatus?.running, false)

  const saved = await store.saveBot({ metadata: { id: 'ops-bot', name: 'Ops Bot' } })
  assert.equal(saved?.id, 'ops-bot')
  assert.equal(useBotStore.getState().bots.length, 1)

  assert.equal(await store.toggleBot('ops-bot', false), true)
  assert.equal(useBotStore.getState().bots[0]?.enabled, false)

  assert.equal(await store.deleteBot('ops-bot'), true)
  assert.equal(useBotStore.getState().bots.length, 0)

  const ref = await store.setSecret('feishu_secret', 'super-secret-value')
  assert.equal(ref, 'secret://feishu_secret')

  const scan = await store.scanDirectory('/tmp/skills', false)
  assert.equal(scan?.drafts.length, 1)
  assert.equal(useBotStore.getState().importScanResult?.directory, '/tmp/skills')

  const count = await store.applyImport(scan!.drafts)
  assert.equal(count, 1)
  assert.equal(useBotStore.getState().bots[0]?.id, 's1')
  assert.equal(useBotStore.getState().triggers[0]?.trigger_id, 'daily')

  assert.equal(await store.sendRoomMessage('@s1 hello', ['s1'], 's1'), true)
  assert.equal(useBotStore.getState().roomMessages[0]?.id, 7)

  assert.equal(await store.runTriggerNow('daily'), true)

  const ops = sent.map((p) => p.op)
  assert.deepEqual(ops, [
    'engine.start',
    'engine.stop',
    'bots.save',
    'bots.toggle',
    'bots.delete',
    'secrets.set',
    'import.scan_directory',
    'import.apply',
    'bots.list',
    'triggers.list',
    'room.send',
    'triggers.run_now',
  ])
  const toggleCall = sent.find((p) => p.op === 'bots.toggle')
  assert.equal(toggleCall?.bot_id, 'ops-bot')
  assert.equal(toggleCall?.enabled, false)
  const scanCall = sent.find((p) => p.op === 'import.scan_directory')
  assert.equal(scanCall?.directory, '/tmp/skills')
  assert.equal(scanCall?.use_llm, false)
  const roomCall = sent.find((p) => p.op === 'room.send')
  assert.equal(roomCall?.default_bot_id, 's1')
  assert.deepEqual(roomCall?.mentions, ['s1'])
  const triggerCall = sent.find((p) => p.op === 'triggers.run_now')
  assert.equal(triggerCall?.bot_id, 's1')
  assert.equal(triggerCall?.trigger_id, 'daily')
})

test('drawer actions open and close workbench drawers cleanly', () => {
  const store = useBotStore.getState()
  store.openDrawer({ kind: 'importer' })
  assert.deepEqual(useBotStore.getState().drawer, { kind: 'importer' })
  store.openDrawer({ kind: 'approval', ticketId: 'tk-1' })
  assert.deepEqual(useBotStore.getState().drawer, { kind: 'approval', ticketId: 'tk-1' })
  store.closeDrawer()
  assert.equal(useBotStore.getState().drawer, null)
})

test('RpcClient dispatches type===bot_event frames to registered bot event listener', async () => {
  const received: Record<string, unknown>[] = []
  let emitFrame: ((event: { payload: { frame: unknown } }) => void) | null = null

  _useBridge({
    invoke: async () => ({}),
    listen: async (event, handler) => {
      if (event === 'rpc:frame') {
        emitFrame = handler as (event: { payload: { frame: unknown } }) => void
      }
      return () => {}
    },
    relaunch: async () => {},
  })

  setBotEventListener((frame) => received.push(frame))
  const client = new RpcClient()
  const off = client.onBotEvent((frame) => received.push({ viaInstance: true, ...frame }))
  await client.ensureListening()

  assert.ok(emitFrame !== null)
  emitFrame({ payload: { frame: { type: 'bot_event', kind: 'bot_state', bot_id: 'b1', state: 'running' } } })
  emitFrame({ payload: { frame: { type: 'event', event: { type: 'turn_start' } } } })

  assert.equal(received.length, 2)
  assert.equal(received[0]?.kind, 'bot_state')
  assert.equal(received[1]?.viaInstance, true)

  off()
  setBotEventListener(null)
})

test('bootstrap preserves chronological room.history order and merges live messages', async () => {
  useBotStore.setState({
    roomMessages: [
      {
        id: 'room_live_3',
        message_id: 'room_live_3',
        trace_id: 'tr-3',
        source: 'bot',
        sender_id: 'b1',
        sender_name: 'Bot 1',
        bot_id: 'b1',
        text: 'Streaming live reply...',
        streaming: true,
        is_final: false,
      },
    ],
  })

  setBotTransport(async (payload) => {
    if (payload.op === 'room.history') {
      return {
        type: 'result',
        ok: true,
        messages: [
          {
            id: 1,
            trace_id: 'tr-1',
            source: 'desktop_user',
            sender_id: 'u1',
            sender_name: 'You',
            bot_id: '',
            text: 'First',
          },
          {
            id: 2,
            trace_id: 'tr-1',
            source: 'bot',
            sender_id: 'b1',
            sender_name: 'Bot 1',
            bot_id: 'b1',
            text: 'Second',
          },
        ],
      }
    }
    if (payload.op === 'bots.list') return { type: 'result', ok: true, bots: [] }
    if (payload.op === 'triggers.list') return { type: 'result', ok: true, triggers: [] }
    if (payload.op === 'sessions.list') return { type: 'result', ok: true, sessions: [] }
    if (payload.op === 'approvals.list') return { type: 'result', ok: true, tickets: [] }
    return { type: 'result', ok: true, running: true }
  })

  await useBotStore.getState().bootstrap()
  const msgs = useBotStore.getState().roomMessages
  assert.deepEqual(
    msgs.map((m) => m.text),
    ['First', 'Second', 'Streaming live reply...'],
  )
})
