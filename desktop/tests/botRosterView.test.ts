/** The roster row's two facts: the one state it shows and the next round's
 * clock. Both moved here from the page's own roster column when that column
 * became the panel beside the rail. */

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { botRosterState, nextRunLabel } from '../src/ui/bot/botViewHelpers.ts'
import type { BotSummary, BotTriggerSummary } from '../src/state/botStore.ts'

const bot = (extra: Record<string, unknown>): BotSummary =>
  ({ id: 'b1', name: 'Bot', enabled: true, runtime_state: 'idle', ...extra }) as unknown as BotSummary

test('a bot waiting on a person shows that before it shows a running round', () => {
  assert.equal(botRosterState(bot({ runtime_state: 'running' }), new Set(['b1'])), 'waiting_approval')
  assert.equal(botRosterState(bot({ runtime_state: 'waiting_approval' }), new Set()), 'waiting_approval')
  assert.equal(botRosterState(bot({ runtime_state: 'thinking' }), new Set()), 'running')
  assert.equal(botRosterState(bot({ runtime_state: 'failed' }), new Set()), 'error')
  assert.equal(botRosterState(bot({}), new Set()), 'idle')
})

test('a disabled bot is disabled whatever its runtime last said', () => {
  assert.equal(botRosterState(bot({ enabled: false, runtime_state: 'running' }), new Set()), 'disabled')
})

test('the next round is the earliest enabled trigger of that bot, as a clock', () => {
  const at = (hour: number, minute: number): string => new Date(2026, 0, 2, hour, minute).toISOString()
  const triggers = [
    { trigger_id: 't1', bot_id: 'b1', enabled: true, next_run_at: at(9, 5) },
    { trigger_id: 't2', bot_id: 'b1', enabled: true, next_run_at: at(8, 30) },
    { trigger_id: 't3', bot_id: 'b1', enabled: false, next_run_at: at(7, 0) },
    { trigger_id: 't4', bot_id: 'other', enabled: true, next_run_at: at(6, 0) },
    // The scheduler's " (in 123.4s)" suffix is not part of the timestamp.
    { trigger_id: 't5', bot_id: 'b1', enabled: true, next_run_at: `${at(10, 0)} (in 3600.0s)` },
  ] as unknown as BotTriggerSummary[]
  assert.equal(nextRunLabel('b1', triggers), '08:30')
  assert.equal(nextRunLabel('nobody', triggers), null)
})
