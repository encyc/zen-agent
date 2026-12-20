import assert from 'node:assert/strict'
import test from 'node:test'
import {
  botTriggersToRailEntries,
  channelTone,
  extractBotWorkspaceAndModel,
  extractToolItems,
  isExternalEngine,
  mergeBotTriggers,
  parseTriggerTimeMs,
} from '../src/ui/bot/botViewHelpers.ts'
import type { BotSummary, BotTriggerSummary } from '../src/state/botStore.ts'

test('isExternalEngine recognizes external_bridge and external_readonly modes and sources', () => {
  assert.equal(isExternalEngine({ running: false, mode: 'external_bridge' }), true)
  assert.equal(isExternalEngine({ running: false, source: 'external_bridge' }), true)
  assert.equal(isExternalEngine({ running: false, mode: 'external_readonly' }), true)
  assert.equal(isExternalEngine({ running: false, source: 'external' }), true)
  assert.equal(isExternalEngine({ running: true, mode: 'in_process', source: 'in_process' }), false)
  assert.equal(isExternalEngine(null), false)
})

test('channelTone maps healthy to ok and stopped to off', () => {
  assert.equal(channelTone({ id: 'fs', type: 'feishu', status: 'healthy' }), 'ok')
  assert.equal(channelTone({ id: 'fs', type: 'feishu', status: 'connected' }), 'ok')
  assert.equal(channelTone({ id: 'fs', type: 'feishu', status: 'stopped' }), 'off')
  assert.equal(channelTone({ id: 'fs', type: 'feishu', status: 'reconnecting' }), 'warn')
  assert.equal(channelTone({ id: 'fs', type: 'feishu', status: 'missing_dependency' }), 'err')
})

test('parseTriggerTimeMs strips trailing "(in ...)" suffix emitted by TriggerScheduler', () => {
  const iso = '2026-12-20T12:00:00+00:00'
  assert.equal(parseTriggerTimeMs(`${iso} (in 123.4s)`), Date.parse(iso))
  assert.equal(parseTriggerTimeMs(iso), Date.parse(iso))
  assert.equal(parseTriggerTimeMs('not-a-date (in 5s)'), null)
})

test('botTriggersToRailEntries handles omitted enabled, next_fire_at suffix, and last_state running', () => {
  const nowSec = Math.floor(Date.parse('2026-12-20T10:00:00Z') / 1000)
  const bots: BotSummary[] = [{ id: 'monitor', name: 'Monitor', enabled: true }]
  const triggers: BotTriggerSummary[] = [
    {
      trigger_id: 't1',
      bot_id: 'monitor',
      type: 'cron',
      schedule: '0 12 * * *',
      enabled: undefined as unknown as boolean,
      next_fire_at: '2026-12-20T12:00:00+00:00 (in 7200.0s)',
      last_state: 'ok',
    },
    {
      trigger_id: 't2',
      bot_id: 'monitor',
      type: 'interval',
      schedule: 'every 1h',
      enabled: true,
      last_state: 'running',
    },
    {
      trigger_id: 't3',
      bot_id: 'monitor',
      type: 'cron',
      schedule: '0 14 * * *',
      enabled: false,
      next_fire_at: '2026-12-20T14:00:00+00:00 (in 14400.0s)',
    },
  ]
  const entries = botTriggersToRailEntries(triggers, bots, nowSec)
  assert.equal(entries.length, 2)
  assert.equal(entries[0]?.taskId, 't2')
  assert.equal(entries[0]?.live, true)
  assert.equal(entries[1]?.taskId, 't1')
  assert.equal(entries[1]?.live, false)
})

test('mergeBotTriggers preserves prompt and enabled from bot.triggers while overlaying live status', () => {
  const bot: BotSummary = {
    id: 'monitor',
    name: 'Monitor',
    enabled: true,
    triggers: [
      {
        id: 'daily-check',
        type: 'cron',
        schedule: '0 9 * * *',
        prompt: 'Run daily check',
        enabled: true,
      },
    ],
  }
  const live: BotTriggerSummary[] = [
    {
      trigger_id: 'daily-check',
      bot_id: 'monitor',
      type: 'cron',
      schedule: '0 9 * * *',
      enabled: undefined as unknown as boolean,
      next_fire_at: '2026-12-21T01:00:00+00:00 (in 54000.0s)',
      last_state: 'ok',
    },
  ]
  const merged = mergeBotTriggers(bot, live)
  assert.equal(merged.length, 1)
  assert.equal(merged[0]?.prompt, 'Run daily check')
  assert.equal(merged[0]?.enabled, true)
  assert.equal(merged[0]?.last_state, 'ok')
})

test('extractToolItems reads card.sections tool_progress_list first and falls back to card.tools', () => {
  const card = {
    sections: [
      {
        kind: 'tool_progress_list',
        items: [{ name: 'bash', status: 'done', duration_ms: 42.6 }, { name: 'read_file', status: 'running' }],
      },
      { kind: 'markdown', content: 'hello' },
    ],
    tools: ['fallback_tool'],
  }
  assert.deepEqual(extractToolItems(card), ['bash (done, 43ms)', 'read_file (running)'])
  assert.deepEqual(extractToolItems({ tools: ['read_file'] }), ['read_file'])
  assert.deepEqual(extractToolItems(null), [])
})

test('extractBotWorkspaceAndModel prefers spec.workspace.root and spec.runtime.model', () => {
  const bot: BotSummary = {
    id: 'dev',
    name: 'Dev',
    enabled: true,
    spec: {
      workspace: { root: '/repo/project' },
      runtime: { model: 'gpt-5' },
      workspace_root: '/legacy/root',
      model: 'legacy-model',
    },
  }
  assert.deepEqual(extractBotWorkspaceAndModel(bot, 'default'), {
    workspace: '/repo/project',
    model: 'gpt-5',
  })

  const fallbackBot: BotSummary = {
    id: 'old',
    name: 'Old',
    enabled: true,
    spec: { workspace_root: '/legacy/root', model: 'legacy-model' },
  }
  assert.deepEqual(extractBotWorkspaceAndModel(fallbackBot, 'default'), {
    workspace: '/legacy/root',
    model: 'legacy-model',
  })
})
