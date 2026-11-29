/** The automations store: tasks, run history, and the ops behind every
 * button. Everything the page shows arrives through `refresh()` or the
 * `automation_changed` push (via `applyEvents`) — there is no polling.
 *
 * Optimistic-update contract (spec §7.9: no button may be a no-op): each
 * write flips local state the instant it is clicked and restores it with the
 * refusal's reason inline when the host says no. The transport is injectable
 * (`setAutomationsTransport`) so tests run without Tauri; production uses
 * the app store's rpc client. */

import { create } from 'zustand'
import type {
  AutomationChangedEvent,
  AutomationRunView,
  AutomationTaskView,
} from '../rpc/types.ts'

export type { AutomationChangedEvent }

/** What a create/update sends (snake_case wire fields). */
export interface AutomationInput {
  title: string
  prompt: string
  project: string
  schedule: Record<string, unknown>
  permission: 'auto' | 'read-only'
  model: string | null
  thinking: string | null
  timeout_minutes: number
  max_runs: number | null
  keep_runs: number
}

export type TaskStatus =
  | 'running'
  | 'queued'
  | 'failed'
  | 'paused'
  | 'completed'
  | 'expired'
  | 'ok'

/** One live round, indexed by its session path: the composer and the run bar
 * look the open session up here. */
export interface InFlightRun {
  taskId: string
  title: string
  runNumber: number
  runId: string
  startedAt: number
  sessionPath: string
}

type Send = (payload: Record<string, unknown>) => Promise<unknown>

let transport: Send | null = null

/** Test injection point; production leaves it on the app store's client. */
export function setAutomationsTransport(send: Send | null): void {
  transport = send
}

async function rpcSend(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
  const send = transport ?? defaultSend
  const reply = (await send(payload)) as Record<string, unknown>
  if (
    reply !== null &&
    typeof reply === 'object' &&
    (reply as { type?: string }).type === 'error'
  ) {
    const message = (reply as { message?: string }).message ?? 'request failed'
    throw new AutomationError(message, (reply as { code?: string }).code)
  }
  return reply
}

function defaultSend(payload: Record<string, unknown>): Promise<unknown> {
  // Lazy: importing appStore at module load would make every plain import of
  // this store drag the whole app shell into a test.
  return import('./appStore.ts').then((module) =>
    module.useAppStore.getState().client().send(payload),
  )
}

/** A server refusal (the `error` frame), carrying its wire code. */
export class AutomationError extends Error {
  code: string | undefined
  constructor(message: string, code?: string) {
    super(message)
    this.code = code
  }
}

/** Derived status: what the card shows outranks what the row says. */
export function taskStatus(
  task: AutomationTaskView,
  requestedAt: number | undefined,
): TaskStatus {
  const current = task.current
  if (current?.run) return 'running'
  if (current?.queued) return 'queued'
  if (requestedAt !== undefined) return 'queued'
  if (task.status === 'paused') return 'paused'
  if (task.status === 'completed') return 'completed'
  if (task.status === 'expired') return 'expired'
  const last = task.lastRun?.status
  if (last === 'failed' || last === 'timeout' || last === 'stopped' || last === 'interrupted') {
    return 'failed'
  }
  return 'ok'
}

export function inFlightSessions(
  tasks: AutomationTaskView[],
): Record<string, InFlightRun> {
  const map: Record<string, InFlightRun> = {}
  for (const task of tasks) {
    const run = task.current?.run
    if (!run) continue
    map[run.session] = {
      taskId: task.id,
      title: task.title,
      runNumber: run.runNumber,
      runId: run.runId,
      startedAt: run.startedAt,
      sessionPath: run.session,
    }
  }
  return map
}

/** Collect `automation_changed` frames from the stream and hand EVERY event
 * of a burst to the callback at once, after `quietMs` without a new one —
 * one burst, one re-render, nothing dropped. */
export function watchAutomationEvents(
  rpc: { onFrame(handler: (frame: unknown) => void): () => void },
  onEvents: (events: AutomationChangedEvent[]) => void,
  quietMs = 250,
): () => void {
  let pending: AutomationChangedEvent[] = []
  let timer: ReturnType<typeof setTimeout> | null = null

  const flush = () => {
    timer = null
    if (pending.length > 0) onEvents(pending)
    pending = []
  }

  const unsubscribe = rpc.onFrame((frame: unknown) => {
    const candidate = frame as { type?: string; event?: { type?: string } }
    if (candidate.type !== 'event' || candidate.event?.type !== 'automation_changed') {
      return
    }
    const raw = candidate.event as Record<string, unknown>
    pending.push({
      type: 'automation_changed',
      reason: (raw.automation_reason ?? raw.reason) as AutomationChangedEvent['reason'],
      task_id: String(raw.automation_task_id ?? raw.task_id ?? ''),
      run_id: String(raw.automation_run_id ?? raw.run_id ?? ''),
      status: String(raw.automation_status ?? raw.status ?? ''),
    })
    if (timer !== null) clearTimeout(timer)
    timer = setTimeout(flush, quietMs)
  })
  return () => {
    if (timer !== null) clearTimeout(timer)
    unsubscribe()
  }
}

export interface AutomationsNotice {
  taskId: string
  title: string
  runId: string
  status: string
  session: string
}

interface AutomationsState {
  tasks: AutomationTaskView[]
  /** Run history, only for tasks whose detail page was opened. */
  runs: Record<string, AutomationRunView[]>
  warnings: string[]
  schedulerActive: boolean
  loading: 'idle' | 'loading' | 'failed'
  error: string | null
  notice: AutomationsNotice | null
  requested: Record<string, number>
  refresh(): Promise<void>
  loadRuns(taskId: string): Promise<void>
  create(input: AutomationInput): Promise<AutomationTaskView | null>
  update(id: string, patch: Partial<AutomationInput>): Promise<void>
  remove(id: string): Promise<void>
  setEnabled(id: string, enabled: boolean): Promise<void>
  runNow(id: string): Promise<void>
  stop(id: string): Promise<void>
  clearError(): void
  dismissNotice(): void
  /** Push-event entry point: refresh, reload opened histories, notice. */
  applyEvents(events: AutomationChangedEvent[]): Promise<void>
  reset(): void
}

export const useAutomationsStore = create<AutomationsState>((set, get) => ({
  tasks: [],
  runs: {},
  warnings: [],
  schedulerActive: true,
  loading: 'idle',
  error: null,
  notice: null,
  requested: {},

  async refresh() {
    set({ loading: 'loading' })
    try {
      const reply = await rpcSend({ type: 'automations', op: 'list' })
      const tasks = (reply.tasks as AutomationTaskView[]) ?? []
      // A local run-now marker lives only while the round is actually live:
      // once the server's `current` is gone (done/failed/stopped), keeping
      // the marker would pin the card at 排队中 forever.
      const requested = { ...get().requested }
      for (const task of tasks) {
        if (task.current?.run === undefined && requested[task.id] !== undefined) {
          delete requested[task.id]
        }
      }
      set({
        tasks,
        warnings: (reply.warnings as string[]) ?? [],
        schedulerActive: reply.schedulerActive === true,
        loading: 'idle',
        requested,
      })
    } catch (error) {
      // Keep the last tasks on the page; the failure is visible, not fatal.
      set({
        loading: 'failed',
        error: error instanceof Error ? error.message : String(error),
      })
    }
  },

  async loadRuns(taskId) {
    try {
      const reply = await rpcSend({ type: 'automations', op: 'get', task_id: taskId })
      const runs = (reply.runs as AutomationRunView[]) ?? []
      set({ runs: { ...get().runs, [taskId]: runs } })
    } catch (error) {
      set({ error: error instanceof Error ? error.message : String(error) })
    }
  },

  async create(input) {
    try {
      const reply = await rpcSend({ type: 'automations', op: 'create', ...input })
      const task = reply.task as AutomationTaskView | undefined
      set({ error: null })
      await get().refresh()
      return task ?? null
    } catch (error) {
      set({ error: error instanceof Error ? error.message : String(error) })
      return null
    }
  },

  async update(id, patch) {
    try {
      await rpcSend({ type: 'automations', op: 'update', task_id: id, ...patch })
      set({ error: null })
      await get().refresh()
    } catch (error) {
      set({ error: error instanceof Error ? error.message : String(error) })
    }
  },

  async remove(id) {
    const previous = get().tasks
    set({ tasks: previous.filter((task) => task.id !== id) }) // gone at once
    try {
      await rpcSend({ type: 'automations', op: 'delete', task_id: id })
      set({ error: null })
    } catch (error) {
      set({ tasks: previous, error: error instanceof Error ? error.message : String(error) })
    }
  },

  async setEnabled(id, enabled) {
    const previous = get().tasks
    set({
      tasks: previous.map((task) =>
        task.id === id
          ? { ...task, status: enabled ? 'active' : 'paused' }
          : task,
      ),
    })
    try {
      await rpcSend({ type: 'automations', op: 'set_enabled', task_id: id, enabled })
      set({ error: null })
      await get().refresh()
    } catch (error) {
      set({ tasks: previous, error: error instanceof Error ? error.message : String(error) })
    }
  },

  async runNow(id) {
    // Visible immediately: the card reads `requested` while the ask is in
    // flight and the server's `current` takes over once the round starts.
    set({ requested: { ...get().requested, [id]: Date.now() } })
    try {
      await rpcSend({ type: 'automations', op: 'run_now', task_id: id })
      set({ error: null })
      await get().refresh()
    } catch (error) {
      const rest = { ...get().requested }
      delete rest[id]
      set({ requested: rest, error: error instanceof Error ? error.message : String(error) })
    }
  },

  async stop(id) {
    try {
      await rpcSend({ type: 'automations', op: 'stop', task_id: id })
      set({ error: null })
      await get().refresh()
    } catch (error) {
      set({ error: error instanceof Error ? error.message : String(error) })
    }
  },

  clearError() {
    set({ error: null })
  },

  dismissNotice() {
    set({ notice: null })
  },

  async applyEvents(events) {
    await get().refresh()
    // Reload the opened histories first: the notice wants the finished
    // round's session path, which only exists once `get` has come back.
    await Promise.all(Object.keys(get().runs).map((taskId) => get().loadRuns(taskId)))
    for (const event of events) {
      if (event.reason !== 'run_finished') continue
      const task = get().tasks.find((candidate) => candidate.id === event.task_id)
      const run = get().runs[event.task_id]?.find((row) => row.runId === event.run_id)
      set({
        notice: {
          taskId: event.task_id,
          title: task?.title ?? '',
          runId: event.run_id,
          status: event.status,
          session: run?.session ?? '',
        },
      })
    }
  },

  reset() {
    set({
      tasks: [],
      runs: {},
      warnings: [],
      schedulerActive: true,
      loading: 'idle',
      error: null,
      notice: null,
      requested: {},
    })
  },
}))
