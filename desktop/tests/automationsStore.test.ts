/** The automations store: ops over the transport, optimistic updates, and
 * the pure helpers the page renders through.
 * Run with `node --test tests/automationsStore.test.ts` (Node strips types). */

import { beforeEach, test } from 'node:test'
import assert from 'node:assert/strict'
import {
  inFlightSessions,
  setAutomationsTransport,
  taskStatus,
  useAutomationsStore,
  watchAutomationEvents,
} from '../src/state/automationsStore.ts'
import type { AutomationChangedEvent } from '../src/rpc/types-events.ts'
import type { AutomationRunView, AutomationTaskView } from '../src/rpc/types.ts'

const makeRun = (extra: Partial<AutomationRunView> = {}): AutomationRunView => ({
  runId: 'r1',
  taskId: 'a_1',
  title: '',
  project: '/repo',
  session: '/repo/s.jsonl',
  runNumber: 2,
  trigger: 'schedule',
  missed: 0,
  anchor: 0,
  startedAt: 900,
  endedAt: null,
  status: 'running',
  termination: null,
  error: null,
  summary: null,
  cost: 0,
  durationMs: null,
  ...extra,
})

const makeTask = (extra: Partial<AutomationTaskView> = {}): AutomationTaskView => ({
  id: 'a_1',
  title: '日报',
  prompt: '跑脚本',
  project: '/repo',
  schedule: { kind: 'daily', at: '09:00' },
  status: 'active',
  permission: 'auto',
  model: null,
  thinking: null,
  timeout_minutes: 30,
  max_runs: null,
  keep_runs: 20,
  run_count: 1,
  anchor_at: 100,
  created_at: 90,
  updated_at: 95,
  nextDue: 500,
  lastRun: null,
  current: null,
  ...extra,
})

/** A scripted transport: each call pops the next reply; every frame is recorded. */
function scripted(replies: Array<Record<string, unknown>>) {
  const sent: Array<Record<string, unknown>> = []
  const send = (payload: Record<string, unknown>) => {
    sent.push(payload)
    const reply = replies.shift() ?? { type: 'result', id: '', ok: true }
    return Promise.resolve(reply)
  }
  return { sent, send }
}

const okTasks = (tasks: AutomationTaskView[]) =>
  ok({ tasks, warnings: [], schedulerActive: true })

function ok(payload: Record<string, unknown>) {
  return { type: 'result', id: '', ok: true, ...payload }
}

beforeEach(() => {
  useAutomationsStore.getState().reset()
})

test('setEnabled flips the row at once and restores it with an inline error when the host refuses', async () => {
  const send = scripted([
    okTasks([makeTask()]),
    { type: 'error', id: '', code: 'automations_refused', message: 'nope' },
  ]).send
  setAutomationsTransport(send)
  await useAutomationsStore.getState().refresh()
  await useAutomationsStore.getState().setEnabled('a_1', false)
  const after = useAutomationsStore.getState()
  assert.equal(after.tasks[0].status, 'active') // restored by the refusal
  assert.equal(after.error, 'nope')
})

test('remove drops the row at once and puts it back on failure', async () => {
  setAutomationsTransport(scripted([okTasks([makeTask()]), ok({ removed: true })]).send)
  await useAutomationsStore.getState().refresh()
  await useAutomationsStore.getState().remove('a_1')
  assert.equal(useAutomationsStore.getState().tasks.length, 0)

  setAutomationsTransport(
    scripted([
      okTasks([makeTask()]),
      { type: 'error', id: '', message: 'boom' },
    ]).send,
  )
  await useAutomationsStore.getState().refresh()
  await useAutomationsStore.getState().remove('a_1')
  assert.equal(useAutomationsStore.getState().tasks.length, 1)
})

test('taskStatus prefers the live run, then a requested run, then the last result', () => {
  const live = makeTask({ current: { run: makeRun(), queued: false, reason: '' } })
  assert.equal(taskStatus(live, undefined), 'running')
  const queuedByServer = makeTask({ current: { run: null, queued: true, reason: 'no-slot' } })
  assert.equal(taskStatus(queuedByServer, undefined), 'queued')
  assert.equal(taskStatus(makeTask(), 1000), 'queued') // requestedAt just now
  assert.equal(taskStatus(makeTask(), undefined), 'ok')
  assert.equal(taskStatus(makeTask({ status: 'paused' }), undefined), 'paused')
  assert.equal(taskStatus(makeTask({ lastRun: makeRun({ status: 'timeout', endedAt: 2 }) }), undefined), 'failed')
  assert.equal(taskStatus(makeTask({ status: 'expired' }), undefined), 'expired')
  assert.equal(
    taskStatus(makeTask({ status: 'completed', nextDue: null }), undefined),
    'completed',
  )
})

test('watchAutomationEvents merges a burst into one callback and keeps every run_finished', async () => {
  const batches: AutomationChangedEvent[][] = []
  const handlers = new Set<(frame: unknown) => void>()
  const rpc = {
    onFrame(handler: (frame: unknown) => void) {
      handlers.add(handler)
      return () => handlers.delete(handler)
    },
  }
  const stop = watchAutomationEvents(rpc, (events) => batches.push(events))
  const fire = (reason: string, runId: string) =>
    handlers.forEach((handler) =>
      handler({ type: 'event', event: { type: 'automation_changed', reason, task_id: 'a_1', run_id: runId, status: 'running' } }),
    )
  fire('run_started', 'r1')
  fire('run_finished', 'r1')
  fire('tasks_changed', '')
  fire('run_finished', 'r2')
  await new Promise((resolve) => setTimeout(resolve, 350))
  assert.equal(batches.length, 1) // the burst merged
  assert.deepEqual(
    batches[0].map((event) => `${event.reason}:${event.run_id}`),
    ['run_started:r1', 'run_finished:r1', 'tasks_changed:', 'run_finished:r2'],
  )
  stop()
  fire('run_started', 'r3')
  await new Promise((resolve) => setTimeout(resolve, 300))
  assert.equal(batches.length, 1) // unsubscribed: nothing new
})

test('a failed refresh keeps the last tasks and marks loading failed', async () => {
  setAutomationsTransport(scripted([okTasks([makeTask()])]).send)
  await useAutomationsStore.getState().refresh()
  assert.equal(useAutomationsStore.getState().tasks.length, 1)
  setAutomationsTransport(() => Promise.reject(new Error('host gone')))
  await useAutomationsStore.getState().refresh()
  const state = useAutomationsStore.getState()
  assert.equal(state.tasks.length, 1) // last tasks kept (Review Focus 1)
  assert.equal(state.loading, 'failed')
})

test('a run_finished event reloads the open task history and leaves a notice', async () => {
  const run = makeRun({ runId: 'r9', status: 'done', endedAt: 2 })
  setAutomationsTransport(
    scripted([
      okTasks([makeTask()]),
      ok({ task: makeTask(), runs: [] }),
      // applyEvents fires refresh + loadRuns for every opened task:
      okTasks([makeTask()]),
      ok({ task: makeTask(), runs: [run] }),
    ]).send,
  )
  const store = useAutomationsStore.getState()
  await store.refresh()
  await store.loadRuns('a_1')
  assert.equal((store.runs['a_1'] ?? []).length, 0)
  store.applyEvents([
    { type: 'automation_changed', reason: 'run_finished', task_id: 'a_1', run_id: 'r9', status: 'done' },
  ])
  await new Promise((resolve) => setTimeout(resolve, 50))
  const state = useAutomationsStore.getState()
  assert.equal((state.runs['a_1'] ?? []).length, 1) // history reloaded
  assert.equal(state.notice?.runId, 'r9')
  assert.equal(state.notice?.session, run.session)
})

test('inFlightSessions maps the live run session to its task', () => {
  const tasks = [
    makeTask({
      current: { run: makeRun({ session: '/repo/.zen/s1.jsonl' }), queued: false, reason: '' },
    }),
    makeTask({ id: 'a_2', title: '闲着' }),
  ]
  const map = inFlightSessions(tasks)
  assert.deepEqual(map['/repo/.zen/s1.jsonl'], {
    taskId: 'a_1',
    title: '日报',
    runNumber: 2,
    runId: 'r1',
    startedAt: 900,
    sessionPath: '/repo/.zen/s1.jsonl',
  })
  assert.equal(Object.keys(inFlightSessions([makeTask({ id: 'a_2' })])).length, 0)
})
