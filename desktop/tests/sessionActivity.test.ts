/** The running-session store and its one visible consequence outside the
 * sidebar: a settled run schedules exactly one OS notice, and only when the
 * person is away from the app. */

import assert from 'node:assert/strict'
import { beforeEach, test } from 'node:test'
import {
  clearActivity,
  noteAgentEvent,
  noteRunAborted,
  noteRunSettled,
  noteRunStarted,
  noteRunSubmitted,
  noteStatusSnapshot,
  useActivityStore,
} from '../src/state/sessionActivity.ts'
import {
  _flushRunFinishedForTests,
  _resetRunNotifierForTests,
  _setForegroundProbe,
  _setRunNotificationSender,
  RUN_SETTLE_MS,
  runFinishedNote,
  type RunNote,
} from '../src/state/runNotifier.ts'
import { useSessionStore, useSettingsStore } from '../src/state/stores.ts'

const SESSION = '/sessions/live.jsonl'

function running(): boolean {
  return useActivityStore.getState().running[SESSION] !== undefined
}

let sent: RunNote[] = []

beforeEach(() => {
  _resetRunNotifierForTests()
  clearActivity()
  sent = []
  _setRunNotificationSender(async (note) => {
    sent.push(note)
  })
  _setForegroundProbe(() => false) // the person is in another app
  useSettingsStore.setState({ runNotifications: true, locale: 'en' })
  useSessionStore.setState({
    sessions: [
      {
        path: SESSION,
        name: 'live',
        title: 'Fix the login timeout',
        project: 'p',
        project_path: '/work/p',
        messages: 2,
        current: true,
        pinned: false,
        archived: false,
        archived_at: 0,
        created_at: 1,
        updated_at: 2,
        model: 'deepseek-flash',
        derived_from: '',
        origin: '',
      },
    ],
  })
})

test('a start lights the row and a settle darkens it', () => {
  noteRunStarted(SESSION)
  assert.equal(running(), true)
  noteRunSettled(SESSION)
  assert.equal(running(), false)
})

test('the agent stream brackets a run; a turn end does not', () => {
  noteAgentEvent(SESSION, { type: 'agent_start' })
  assert.equal(running(), true)
  noteAgentEvent(SESSION, { type: 'turn_end' })
  assert.equal(running(), true, 'turn_end is one model turn inside the run')
  noteAgentEvent(SESSION, { type: 'agent_end', termination: 'stop' })
  assert.equal(running(), false)
})

test('a submitted prompt stays lit through a streamed agent_end until its reply', async () => {
  noteRunSubmitted(SESSION)
  assert.equal(running(), true)
  noteAgentEvent(SESSION, { type: 'agent_end', termination: 'stop' })
  assert.equal(running(), true, 'the reply still owns the lane')
  noteRunSettled(SESSION, 'stop', { reply: true })
  assert.equal(running(), false)
  await _flushRunFinishedForTests()
  assert.equal(sent.length, 1)
})

test('an idle status snapshot waits for the reply of a submitted prompt', () => {
  noteRunSubmitted(SESSION)
  noteStatusSnapshot(SESSION, false)
  assert.equal(running(), true)
  noteRunSettled(SESSION, 'stop', { reply: true })
  assert.equal(running(), false)
})

test('status snapshots track a run but never announce a finish', async () => {
  noteStatusSnapshot(SESSION, true)
  assert.equal(running(), true)
  noteStatusSnapshot(SESSION, false)
  assert.equal(running(), false)
  await _flushRunFinishedForTests()
  assert.deepEqual(sent, [], 'a poll at idle is not a completion')
})

test('a refused or cancelled start clears without a notice', async () => {
  noteRunStarted(SESSION)
  noteRunAborted(SESSION)
  assert.equal(running(), false)
  await _flushRunFinishedForTests()
  assert.deepEqual(sent, [])
})

test('a settled run announces itself while the app is in the background', async () => {
  noteRunStarted(SESSION)
  noteRunSettled(SESSION, 'stop')
  await _flushRunFinishedForTests()
  assert.equal(sent.length, 1)
  assert.equal(sent[0].title, 'Run finished')
  assert.equal(sent[0].body, '"Fix the login timeout" has finished.')
})

test('a notice is skipped while the app is focused', async () => {
  _setForegroundProbe(() => true)
  noteRunStarted(SESSION)
  noteRunSettled(SESSION, 'stop')
  await _flushRunFinishedForTests()
  assert.deepEqual(sent, [])
})

test('the setting turns the notice off', async () => {
  useSettingsStore.setState({ runNotifications: false })
  noteRunStarted(SESSION)
  noteRunSettled(SESSION, 'stop')
  await _flushRunFinishedForTests()
  assert.deepEqual(sent, [])
})

test('a run that starts during the settle window cancels the notice', async () => {
  noteRunStarted(SESSION)
  noteRunSettled(SESSION, 'stop')
  noteRunStarted(SESSION) // a queued follow-up continues the burst
  await _flushRunFinishedForTests()
  assert.deepEqual(sent, [])
})

test('a failing run names its reason', async () => {
  noteRunStarted(SESSION)
  noteRunSettled(SESSION, 'error')
  await _flushRunFinishedForTests()
  assert.equal(sent.length, 1)
  assert.match(sent[0].body, /ended: error/)
})

test('the note copy falls back to the file name without a listed row', () => {
  const note = runFinishedNote('/tmp/raw.jsonl', null, 'en')
  assert.match(note.body, /raw\.jsonl/)
})

test('the settle window is long enough for the follow-up gap', () => {
  assert.ok(RUN_SETTLE_MS >= 500)
})
