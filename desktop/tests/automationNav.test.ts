/** Automations navigation: the one way into a run's session, the replay
 * contract around a live round, and the sidebar's session ownership.
 * Run with `node --test tests/automationNav.test.ts` (Node strips types). */

import { beforeEach, test } from 'node:test'
import assert from 'node:assert/strict'
import {
  openAutomationRun,
  replaySettingsOnceIdle,
  wireAutomationEvents,
} from '../src/state/automationNav.ts'
import { setAutomationsTransport, useAutomationsStore } from '../src/state/automationsStore.ts'
import { _resetClientForTests, useAppStore } from '../src/state/appStore.ts'
import type { RpcClient } from '../src/rpc/client.ts'
import type { SessionSummary } from '../src/rpc/types.ts'
import { sessionSections } from '../src/state/sessionGroups.ts'

const RUN = '/repo/.zen/run-1.jsonl'
const REPO = '/repo'

function makeClient(options: { switchSession?: string; refuse?: boolean } = {}) {
  const frames: Array<Record<string, unknown>> = []
  const client = {
    frames,
    async send(payload: Record<string, unknown>) {
      frames.push(payload)
      const id = String(payload.id ?? '')
      const ok = (extra: Record<string, unknown> = {}) => ({
        type: 'result',
        id,
        ok: true,
        ...extra,
      })
      if (payload.type === 'project' && payload.op === 'switch') {
        if (options.refuse) {
          return { type: 'error', id, code: 'session_invalid', message: 'project directory vanished' }
        }
        return ok({ root: REPO, key: 'repo', session: options.switchSession ?? payload.resume, active: REPO })
      }
      if (payload.type === 'session' && payload.op === 'resume') {
        return ok({ path: payload.path })
      }
      if (payload.type === 'transcript') {
        return ok({ project: REPO, session: payload.session, transcript: [], notices: [], compactions: [], hasMoreBefore: false, total: 0 })
      }
      if (payload.type === 'session' && payload.op === 'list') {
        // refreshSessions derives currentPath from this list; the real host
        // always names the session its slot holds.
        return ok({ sessions: [{ path: RUN, current: true, name: '', title: '', project: REPO, messages: 0, pinned: false, updated_at: 1 }], total: 1 })
      }
      return ok({})
    },
    setProject() {},
    setSessionProvider() {},
    onFrame() {
      return () => {}
    },
    onStderr() {
      return () => {}
    },
    onExit() {
      return () => {}
    },
    ensureListening() {
      return Promise.resolve()
    },
  } as unknown as RpcClient
  return client
}

const liveTask = () => ({
  id: 'a_1',
  title: '日报',
  prompt: '跑',
  project: REPO,
  schedule: { kind: 'daily', at: '09:00' },
  status: 'active',
  permission: 'auto',
  model: null,
  thinking: null,
  timeout_minutes: 30,
  max_runs: null,
  keep_runs: 20,
  run_count: 3,
  anchor_at: 0,
  created_at: 0,
  updated_at: 0,
  nextDue: null,
  lastRun: null,
  current: {
    run: {
      runId: 'r1', taskId: 'a_1', title: '日报', project: REPO, session: RUN, runNumber: 3,
      trigger: 'schedule', missed: 0, anchor: 0, startedAt: 900, endedAt: null,
      status: 'running', termination: null, error: null, summary: null, cost: 0, durationMs: null,
    },
    queued: false,
    reason: '',
  },
})

beforeEach(() => {
  _resetClientForTests()
  useAppStore.setState({ connection: 'ready', project: '/other', switching: null })
  useAutomationsStore.getState().reset()
  setAutomationsTransport(null)
})

test('openAutomationRun always sends project switch with root and resume', async () => {
  const client = makeClient({ switchSession: RUN })
  useAppStore.setState({ client: () => client } as never)
  setAutomationsTransport(() => Promise.resolve({ type: 'result', id: '', ok: true }))
  await openAutomationRun(REPO, RUN)
  const kinds = client.frames.map((frame) => `${frame.type}:${(frame as { op?: string }).op ?? ''}`)
  assert.equal(kinds[0], 'project:switch')
  assert.equal(client.frames[0].root, REPO)
  assert.equal(client.frames[0].resume, RUN)
  // The host answered with the target session: no follow-up resume.
  assert.ok(!kinds.includes('session:resume'))
  // The idle-session path is the default: prefs replay rides the switch.
  assert.ok(kinds.some((kind) => kind.startsWith('status:')))
})

test('an in-flight run opens without replaying mode, model or thinking, and replays once it finishes', async () => {
  const client = makeClient({ switchSession: RUN })
  useAppStore.setState({ client: () => client } as never)
  const liveRow = liveTask()
  const doneRun = {
    runId: 'r1', taskId: 'a_1', title: '日报', project: REPO, session: RUN, runNumber: 3,
    trigger: 'schedule', missed: 0, anchor: 0, startedAt: 900, endedAt: 1000,
    status: 'done', termination: null, error: null, summary: null, cost: 0, durationMs: 100,
  }
  const replies: Array<Record<string, unknown>> = [
    { type: 'result', id: '', ok: true, tasks: [liveRow], warnings: [], schedulerActive: true },
    { type: 'result', id: '', ok: true, task: liveRow, runs: [{ ...doneRun, status: 'running', endedAt: null }] },
    { type: 'result', id: '', ok: true, tasks: [{ ...liveRow, current: null }], warnings: [], schedulerActive: true },
    { type: 'result', id: '', ok: true, task: { ...liveRow, current: null }, runs: [doneRun] },
  ]
  setAutomationsTransport((payload) => {
    client.frames.push(payload)
    return Promise.resolve(replies.shift() ?? { type: 'result', id: '', ok: true })
  })
  await useAutomationsStore.getState().refresh()
  await useAutomationsStore.getState().loadRuns('a_1')
  await openAutomationRun(REPO, RUN)
  const replayKinds = () =>
    client.frames
      .map((frame) => String(frame.type))
      .filter((type) => type === 'status' || type === 'model' || type === 'mode')
  assert.deepEqual(replayKinds(), []) // Review Focus 3: no replay while it runs

  // The run finishes while the session is open: exactly one replay.
  const handlers: Array<(frame: unknown) => void> = []
  wireAutomationEvents({
    onFrame(handler: (frame: unknown) => void) {
      handlers.push(handler)
      return () => {}
    },
  })
  for (const handler of handlers) {
    handler({
      type: 'event',
      event: {
        type: 'automation_changed',
        automation_reason: 'run_finished',
        automation_task_id: 'a_1',
        automation_run_id: 'r1',
        automation_status: 'done',
      },
    })
  }
  await new Promise((resolve) => setTimeout(resolve, 600))
    assert.equal(replayKinds().length, 1)
})

test('a refused switch keeps the view and shows the reason inline', async () => {
  const client = makeClient({ refuse: true })
  useAppStore.setState({ client: () => client } as never)
  await openAutomationRun(REPO, RUN)
  assert.equal(useAppStore.getState().project, '/other') // the view did not move
  assert.equal(useAutomationsStore.getState().error, 'project directory vanished')
})

test('automation run sessions are not listed in the sidebar sections', () => {
  const make = (path: string, extra: Partial<SessionSummary> = {}): SessionSummary => ({
    path,
    name: path.slice(path.lastIndexOf('/') + 1, -6),
    title: path,
    project: 'alpha',
    messages: 1,
    current: false,
    pinned: false,
    updated_at: 1,
    ...extra,
  })
  const sections = sessionSections(
    [
      make('/s/talk.jsonl'),
      make(RUN, { origin: 'automation', project: 'alpha' }),
    ],
    '',
  )
  const listed = [
    ...sections.pinned,
    ...sections.standalone,
    ...sections.projects.flatMap((group) => group.sessions),
  ].map((session) => session.path)
  assert.deepEqual(listed, ['/s/talk.jsonl'])
})

test('replaySettingsOnceIdle skips a session that has a run in flight', async () => {
  const client = makeClient()
  useAppStore.setState({ client: () => client } as never)
  useAutomationsStore.setState({ tasks: [liveTask()] as never })
  await replaySettingsOnceIdle(RUN)
  const kinds = client.frames.map((frame) => String(frame.type))
  assert.ok(!kinds.includes('status'))
})

test('a run_finished replays even when the round was opened via the card (no history)', async () => {
  // Review I2: the replay must not depend on the detail page's loaded runs —
  // the wiring snapshots the live sessions before applyEvents refreshes.
  const client = makeClient({ switchSession: RUN })
  useAppStore.setState({ client: () => client } as never)
  const liveRow = liveTask()
  const replies: Array<Record<string, unknown>> = [
    { type: 'result', id: '', ok: true, tasks: [liveRow], warnings: [], schedulerActive: true },
    // No loaded history at all: the task page was never opened.
    { type: 'result', id: '', ok: true, tasks: [{ ...liveRow, current: null }], warnings: [], schedulerActive: true },
  ]
  setAutomationsTransport((payload) => {
    client.frames.push(payload)
    return Promise.resolve(replies.shift() ?? { type: 'result', id: '', ok: true })
  })
  await useAutomationsStore.getState().refresh()
  await openAutomationRun(REPO, RUN)
  const replayKinds = () =>
    client.frames
      .map((frame) => String(frame.type))
      .filter((type) => type === 'status' || type === 'model' || type === 'mode')
  assert.deepEqual(replayKinds(), [])
  const handlers: Array<(frame: unknown) => void> = []
  wireAutomationEvents({
    onFrame(handler: (frame: unknown) => void) {
      handlers.push(handler)
      return () => {}
    },
  })
  for (const handler of handlers) {
    handler({
      type: 'event',
      event: {
        type: 'automation_changed',
        automation_reason: 'run_finished',
        automation_task_id: 'a_1',
        automation_run_id: 'r1',
        automation_status: 'done',
      },
    })
  }
  await new Promise((resolve) => setTimeout(resolve, 600))
  assert.equal(replayKinds().length, 1)
})
