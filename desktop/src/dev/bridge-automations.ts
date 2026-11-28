/** The scripted bridge's automations domain: every op with the backend's
 * semantics, over a plain `AutomationMockState` (e2e initial state). Kept in
 * its own file — bridge.ts is at its line budget. */

import type { AutomationRunView, AutomationTaskView } from '../rpc/types'

export interface AutomationMockState {
  automations?: {
    tasks: AutomationTaskView[]
    /** Finished history per task id (the live round lives on the task). */
    runs?: Record<string, AutomationRunView[]>
    schedulerActive?: boolean
    /** When set, every WRITE op answers this error message. */
    refuse?: string
    /** Bumped each time a write lands; lets e2e assert the wake. */
    writeCount?: number
  }
}

function ok(payload: Record<string, unknown>, id?: unknown) {
  return { type: 'result', id, ok: true, ...payload }
}

function error(message: string, id?: unknown, code?: string) {
  return { type: 'error', id, message, ...(code !== undefined ? { code } : {}) }
}

const makeRun = (task: AutomationTaskView, runNumber: number, status: string, session: string, startedAt: number): AutomationRunView => ({
  runId: `r_${task.id}_${runNumber}`,
  taskId: task.id,
  title: task.title,
  project: task.project,
  session,
  runNumber,
  trigger: 'schedule',
  missed: 0,
  anchor: 0,
  startedAt,
  endedAt: status === 'running' ? null : startedAt + 120,
  status,
  termination: null,
  error: null,
  summary: status === 'done' ? '没有异常。' : null,
  cost: 0.01,
  durationMs: status === 'running' ? null : 120_000,
})

/** A slot's live automation round is the on-screen session even though it is
 * not one of the fixed rows; the frontend filters it from the sidebar, so
 * the list must carry it as `current` or the run bar loses its session. */
export function withAutomationRunRow(
  rows: Array<Record<string, unknown>>,
  currentSessionPath: string,
  hasCustomRows: boolean,
): Array<Record<string, unknown>> {
  if (hasCustomRows || currentSessionPath === '') return rows
  if (rows.some((row) => row.path === currentSessionPath)) return rows
  rows.push({
    ...rows[0],
    path: currentSessionPath,
    name: 'run',
    current: true,
    messages: 0,
    updated_at: 4,
    origin: 'automation',
  })
  return rows
}

/** Handle one `automations` request; returns the reply frame. */
export function handleAutomations(
  state: AutomationMockState,
  payload: Record<string, unknown>,
): Record<string, unknown> {
  const id = payload.id
  const domain = state.automations
  const op = String(payload.op ?? '')
  if (domain === undefined) {
    return ok({ tasks: [], warnings: [], schedulerActive: false }, id)
  }
  const { tasks, refuse } = domain
  const schedulerActive = domain.schedulerActive !== false
  const taskId = String(payload.task_id ?? '')

  const find = () => tasks.find((task) => task.id === taskId || task.title === taskId)

  const writeRefused = (): Record<string, unknown> | null =>
    refuse !== undefined && op !== 'list' && op !== 'get' && op !== 'preview'
      ? error(refuse, id, 'automations_refused')
      : null

  const schedulerGate = (): Record<string, unknown> | null =>
    !schedulerActive && (op === 'run_now' || op === 'stop')
      ? error('another Zen instance is scheduling', id, 'scheduler_inactive')
      : null

  switch (op) {
    case 'list':
      return ok(
        { tasks: JSON.parse(JSON.stringify(tasks)) as AutomationTaskView[], warnings: [], schedulerActive },
        id,
      )
    case 'get': {
      const task = find()
      if (task === undefined) return error(`no automation task ${taskId}`, id, 'task_not_found')
      return ok({ task, runs: domain.runs?.[task.id] ?? [] }, id)
    }
    case 'create': {
      const refused = writeRefused()
      if (refused !== null) return refused
      const task = {
        id: `a_${Math.random().toString(16).slice(2, 10)}`,
        title: String(payload.title ?? '未命名'),
        prompt: String(payload.prompt ?? ''),
        project: String(payload.project ?? ''),
        schedule: (payload.schedule ?? {}) as Record<string, unknown>,
        status: 'active',
        permission: String(payload.permission ?? 'auto'),
        model: (payload.model ?? null) as string | null,
        thinking: (payload.thinking ?? null) as string | null,
        timeout_minutes: Number(payload.timeout_minutes ?? 30),
        max_runs: (payload.max_runs ?? null) as number | null,
        keep_runs: Number(payload.keep_runs ?? 20),
        run_count: 0,
        anchor_at: Math.floor(Date.now() / 1000),
        created_at: Math.floor(Date.now() / 1000),
        updated_at: Math.floor(Date.now() / 1000),
        nextDue: Math.floor(Date.now() / 1000) + 3600,
        lastRun: null,
        current: null,
      }
      tasks.push(task)
      domain.writeCount = (domain.writeCount ?? 0) + 1
      return ok({ task }, id)
    }
    case 'update': {
      const refused = writeRefused()
      if (refused !== null) return refused
      const task = find()
      if (task === undefined) return error(`no automation task ${taskId}`, id, 'task_not_found')
      if (payload.schedule !== undefined) {
        task.schedule = payload.schedule as Record<string, unknown>
        task.anchor_at = Math.floor(Date.now() / 1000)
      }
      if (payload.title !== undefined) task.title = String(payload.title)
      if (payload.prompt !== undefined) task.prompt = String(payload.prompt)
      if (payload.permission !== undefined) task.permission = String(payload.permission)
      if (payload.model !== undefined) task.model = payload.model as string | null
      if (payload.thinking !== undefined) task.thinking = payload.thinking as string | null
      if (payload.timeout_minutes !== undefined) {
        task.timeout_minutes = Number(payload.timeout_minutes)
      }
      if (payload.max_runs !== undefined) task.max_runs = payload.max_runs as number | null
      if (payload.keep_runs !== undefined) task.keep_runs = Number(payload.keep_runs)
      task.updated_at = Math.floor(Date.now() / 1000)
      domain.writeCount = (domain.writeCount ?? 0) + 1
      return ok({ task }, id)
    }
    case 'delete': {
      const refused = writeRefused()
      if (refused !== null) return refused
      const index = tasks.findIndex((task) => task.id === taskId)
      if (index < 0) return error(`no automation task ${taskId}`, id, 'task_not_found')
      tasks.splice(index, 1)
      domain.writeCount = (domain.writeCount ?? 0) + 1
      return ok({ removed: true }, id)
    }
    case 'set_enabled': {
      const refused = writeRefused()
      if (refused !== null) return refused
      const task = find()
      if (task === undefined) return error(`no automation task ${taskId}`, id, 'task_not_found')
      const enabled = payload.enabled === true
      if (task.status !== 'completed' && task.status !== 'expired') {
        task.status = enabled ? 'active' : 'paused'
        if (enabled) task.anchor_at = Math.floor(Date.now() / 1000)
      }
      task.updated_at = Math.floor(Date.now() / 1000)
      domain.writeCount = (domain.writeCount ?? 0) + 1
      return ok({ task }, id)
    }
    case 'run_now': {
      const gate = schedulerGate()
      if (gate !== null) return gate
      const refused = writeRefused()
      if (refused !== null) return refused
      const task = find()
      if (task === undefined) return error(`no automation task ${taskId}`, id, 'task_not_found')
      const runNumber = task.run_count + 1
      const session = `/mock/${task.id}/run-${runNumber}.jsonl`
      task.run_count = runNumber
      task.current = {
        run: makeRun(task, runNumber, 'running', session, Math.floor(Date.now() / 1000)),
        queued: false,
        reason: '',
      }
      domain.writeCount = (domain.writeCount ?? 0) + 1
      return ok({ task }, id)
    }
    case 'stop': {
      const gate = schedulerGate()
      if (gate !== null) return gate
      const task = find()
      if (task === undefined) return error(`no automation task ${taskId}`, id, 'task_not_found')
      const run = task.current?.run
      if (run !== null && run !== undefined) {
        run.status = 'stopped'
        run.endedAt = Math.floor(Date.now() / 1000)
        const history = domain.runs ?? {}
        history[task.id] = [...(history[task.id] ?? []), run]
        domain.runs = history
        task.current = null
      }
      domain.writeCount = (domain.writeCount ?? 0) + 1
      return ok({ stopped: true }, id)
    }
    case 'preview': {
      const schedule = payload.schedule as Record<string, unknown> | undefined
      if (
        schedule === undefined ||
        String(schedule.kind ?? '') === '' ||
        (schedule.kind === 'daily' && String(schedule.at ?? '').length < 5)
      ) {
        return ok(
          { valid: false, problem: 'bad schedule: expected a complete time', next: [] },
          id,
        )
      }
      const base = Math.floor(Date.now() / 1000)
      return ok(
        {
          valid: true,
          problem: null,
          next: [base + 3600, base + 7200, base + 10800],
        },
        id,
      )
    }
    default:
      return error(`unknown automations op: ${op}`, id)
  }
}

/** Advance every live run to `done` (the e2e calls this through emitEvent
 * side effects rather than mutating the state directly). */
export function finishLiveRuns(state: AutomationMockState): void {
  const domain = state.automations
  if (domain === undefined) return
  for (const task of domain.tasks) {
    const run = task.current?.run
    if (run === null || run === undefined) continue
    run.status = 'done'
    run.endedAt = Math.floor(Date.now() / 1000)
    const history = domain.runs ?? {}
    history[task.id] = [...(history[task.id] ?? []), run]
    domain.runs = history
    task.lastRun = run
    task.current = null
  }
}
