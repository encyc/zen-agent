/** The client owns the current session: a list refresh never moves the view,
 * adoption happens only where a caller asks for it (or the view's session is
 * gone), and a view nobody holds records `resident: false` — no status
 * polling, and the session a delete removed hands the view to the slot's
 * current session. The scripted host below is the fixture every later
 * view-switch test rides. */

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { _useBridge, type Bridge } from '../src/rpc/client.ts'
import { useAppStore, _resetClientForTests } from '../src/state/appStore.ts'
import { sessionSnapshots } from '../src/state/viewSwitch.ts'
import { useChatStore } from '../src/state/chatStore.ts'
import {
  useComposerStore,
  useSessionStore,
  useSettingsStore,
  useStatusStore,
} from '../src/state/stores.ts'

const PROJECT = '/work/p'
const A = `${PROJECT}/sessions/a.jsonl`
const B = `${PROJECT}/sessions/b.jsonl`
const C = `${PROJECT}/sessions/c.jsonl`
const FRESH = `${PROJECT}/sessions/fresh.jsonl`

interface Row {
  kind: string
  id: string
  text: string
  timestamp: number
}

interface ScriptedOptions {
  /** The sessions a slot holds; the first one is the slot's current session. */
  held?: string[]
  /** Session files nobody holds. */
  files?: Record<string, Row[]>
  refuseResume?: boolean
  /** The `session resume` answer waits on this before landing. */
  resumeGate?: Promise<void>
  /** A command request waits on this before answering. */
  commandGate?: Promise<void>
  /** Command names that answer with a refusal frame instead of a result. */
  refuseCommands?: string[]
  /** A transcript for a named session waits on its gate before answering. */
  transcriptGates?: Record<string, Promise<void>>
}

interface WireLog {
  requests: Record<string, unknown>[]
}

function scripted(options: ScriptedOptions = {}): Bridge & { log: WireLog; held: Set<string> } {
  const log: WireLog = { requests: [] }
  const held = new Set<string>(options.held ?? [A])
  const files = new Map<string, Row[]>(Object.entries(options.files ?? {}))
  // Lazy name → full path resolution for the fake's own state changes.
  const all = () => [...held, ...files.keys()]
  const current = () => [...held][0] ?? ''
  const bridge: Bridge = {
    async invoke<T>(command: string, args?: Record<string, unknown>): Promise<T> {
      const payload = (args?.payload ?? {}) as Record<string, unknown>
      log.requests.push(payload)
      const id = String(payload.id ?? '')
      const ok = (extra: Record<string, unknown> = {}) =>
        ({ type: 'result', id, ok: true, project: PROJECT, ...extra }) as T
      if (payload.type === 'transcript') {
        const session = typeof payload.session === 'string' && payload.session !== ''
          ? payload.session
          : current()
        const gate = options.transcriptGates?.[session]
        if (gate !== undefined) await gate
        if (held.has(session)) {
          return ok({
            session,
            transcript: [],
            notices: [],
            compactions: [],
            hasMoreBefore: false,
            total: 0,
            resident: true,
          }) as T
        }
        const rows = files.get(session)
        if (rows !== undefined) {
          return ok({
            session,
            transcript: rows,
            notices: [],
            compactions: [],
            hasMoreBefore: false,
            total: rows.length,
            resident: false,
          }) as T
        }
        return { type: 'error', id, code: 'session_invalid', message: 'no resident slot for session' } as T
      }
      if (payload.type === 'session' && payload.op === 'list') {
        const sessions = all().map((path) => ({
          path,
          name: path.split('/').pop()?.replace(/\.jsonl$/, '') ?? path,
          title: path.split('/').pop()?.replace(/\.jsonl$/, '') ?? path,
          project: 'p',
          project_path: PROJECT,
          messages: 1,
          current: path === current(),
          pinned: false,
          created_at: 1,
          updated_at: 1,
          model: '',
          derived_from: '',
        }))
        return ok({ scope: payload.scope, sessions }) as T
      }
      if (payload.type === 'session' && payload.op === 'resume') {
        const path = String(payload.path)
        if (options.refuseResume === true) {
          return { type: 'error', id, code: 'project_busy', message: 'all 4 project slots are busy' } as T
        }
        if (options.resumeGate !== undefined) await options.resumeGate
        held.delete(path)
        held.add(path)
        // Make `path` the slot's current session: first in the set.
        const rest = [...held].filter((entry) => entry !== path)
        held.clear()
        held.add(path)
        for (const entry of rest) held.add(entry)
        return ok({ path }) as T
      }
      if (payload.type === 'session' && payload.op === 'new') {
        held.delete(FRESH)
        const rest = [...held]
        held.clear()
        held.add(FRESH)
        for (const entry of rest) held.add(entry)
        return ok({ path: FRESH }) as T
      }
      if (payload.type === 'session' && payload.op === 'fork') {
        const path = `${PROJECT}/sessions/fork.jsonl`
        const rest = [...held]
        held.clear()
        held.add(path)
        for (const entry of rest) held.add(entry)
        return ok({ path }) as T
      }
      if (payload.type === 'session' && payload.op === 'delete') {
        const path = String(payload.path)
        held.delete(path)
        files.delete(path)
        return ok({ path }) as T
      }
      if (
        payload.type === 'prompt' ||
        payload.type === 'command' ||
        payload.type === 'model' ||
        payload.type === 'mode' ||
        payload.type === 'follow_up' ||
        payload.type === 'steer'
      ) {
        const session =
          typeof payload.session === 'string' && payload.session !== ''
            ? payload.session
            : current()
        if (!held.has(session)) {
          return {
            type: 'error',
            id,
            code: 'session_invalid',
            message: 'no resident slot for session',
          } as T
        }
        if (payload.type === 'command') {
          if (options.commandGate !== undefined) await options.commandGate
          if (options.refuseCommands?.includes(String(payload.name)) === true) {
            return {
              type: 'error',
              id,
              message: 'cannot compact while the agent is working',
            } as T
          }
        }
        if (payload.type === 'command' && payload.name === 'new') {
          const rest = [...held]
          held.clear()
          held.add(FRESH)
          for (const entry of rest) held.add(entry)
          return ok({ reset_transcript: true, message: '新会话' }) as T
        }
        if (payload.type === 'command' && payload.name === 'compact') {
          return ok({ reset_transcript: true, message: '已压缩' }) as T
        }
        return ok({ session }) as T
      }
      if (payload.type === 'status') {
        return ok({
          session: typeof payload.session === 'string' && payload.session !== ''
            ? payload.session
            : current(),
          running: false,
          mode: 'auto',
          model: 'm',
          model_ref: 'p/m',
          thinking: 'high',
          pending: [],
          todos: [],
          usage: { input: 0, output: 0, cache_read: 0, cache_write: 0, cost: 0 },
        }) as T
      }
      return ok() as T
    },
    async listen<_T>(): Promise<() => void> {
      return () => {}
    },
    async relaunch(): Promise<void> {},
  }
  return { ...(bridge as Bridge), log, held }
}

function reset(host: Bridge & { held: Set<string> }, current: string | null): void {
  _useBridge(host)
  _resetClientForTests()
  // The real shell names the on-screen session on every session-scoped
  // request through the client's provider (ensureFrameWiring); tests wire
  // the same seam so tags behave as they do in production.
  useAppStore.getState().client().setSessionProvider(() => useSessionStore.getState().currentPath)
  useChatStore.getState().reset()
  useComposerStore.getState().setDraft('')
  useComposerStore.getState().clearImages()
  useStatusStore.getState().set(null as never)
  useSessionStore.getState().setSessions([])
  useSessionStore.getState().setCurrent(current)
  useSessionStore.getState().setResident(current !== null && host.held.has(current))
  sessionSnapshots.clear()
  useAppStore.setState({ project: PROJECT, connection: 'ready', busy: false, switching: null, pid: 7 })
}

function kinds(host: Bridge & { log: WireLog }): string[] {
  return host.log.requests.map((request) =>
    request.type === 'session'
      ? `session:${request.op}`
      : request.type === 'command'
        ? `command:${request.name}`
        : String(request.type),
  )
}

test('a session list refresh never moves the view', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, B)
  await useAppStore.getState().refreshSessions()
  assert.equal(useSessionStore.getState().currentPath, B)
  assert.equal(useSessionStore.getState().sessions.length, 2)
})

test('an explicit adoption follows the slot current session', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, B)
  await useAppStore.getState().refreshSessions({ adopt: true })
  assert.equal(useSessionStore.getState().currentPath, A)
})

test('a view whose session left the listing follows the slot current session', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, B)
  // The file vanished elsewhere (another window deleted it): the next listing no longer has it.
  await host.invoke('rpc_send', { payload: { type: 'session', id: 'x', op: 'delete', path: B } })
  await useAppStore.getState().refreshSessions()
  assert.equal(useSessionStore.getState().currentPath, A)
})

test('a fresh session without a file stays the view', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  await useAppStore.getState().newSession() // fresh is held, not listed
  await useAppStore.getState().refreshSessions()
  assert.equal(useSessionStore.getState().currentPath, FRESH)
})

test('a cold boot with no view adopts the session its transcript names', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  useSessionStore.getState().setCurrent(null)
  assert.equal(await useAppStore.getState().refreshTranscript(), true)
  assert.equal(useSessionStore.getState().currentPath, A)
  assert.equal(useSessionStore.getState().resident, true)
})

test('no status request leaves for a view no slot holds', async () => {
  const host = scripted({
    held: [A],
    files: { [B]: [{ kind: 'user', id: 'b1', text: 'b 的行', timestamp: 1 }] },
  })
  reset(host, B)
  await useAppStore.getState().refreshTranscript()
  assert.equal(useSessionStore.getState().resident, false)
  await useAppStore.getState().refreshStatus()
  assert.equal(host.log.requests.filter((request) => request.type === 'status').length, 0)
})

test('deleting the session on screen moves the view; deleting another row keeps it', async () => {
  const host = scripted({ held: [A], files: { [B]: [], [C]: [] } })
  reset(host, B)
  await useAppStore.getState().deleteSession(C)
  assert.equal(useSessionStore.getState().currentPath, B)
  await useAppStore.getState().deleteSession(B)
  assert.equal(useSessionStore.getState().currentPath, A)
})

/** A Map-backed localStorage stub (the shape tests/prefs.test.ts uses), so
 * replay tests can pin saved choices without touching a real storage. */
function withPrefs(entries: Record<string, string>): () => void {
  const store = new Map(Object.entries(entries))
  const fake = {
    getItem: (key: string) => (store.has(key) ? (store.get(key) as string) : null),
    setItem: (key: string, value: string) => void store.set(key, value),
    removeItem: (key: string) => void store.delete(key),
  }
  const saved = (globalThis as { localStorage?: unknown }).localStorage
  ;(globalThis as { localStorage?: unknown }).localStorage = fake
  return () => {
    ;(globalThis as { localStorage?: unknown }).localStorage = saved
  }
}

test('a stale residency is rebound and the prompt goes through', async () => {
  // The view still reads as held, but its slot is gone (LRU, another window's
  // resume): the host refuses the first prompt and the bind-retry lands it.
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, B)
  useSessionStore.getState().setResident(true)
  useComposerStore.getState().setDraft('hi')
  await useAppStore.getState().submit()
  assert.deepEqual(
    kinds(host).filter((kind) => !['status', 'models', 'commands'].includes(kind)),
    ['prompt', 'session:resume', 'prompt'],
  )
  const prompts = host.log.requests.filter((request) => request.type === 'prompt')
  assert.equal(prompts.length, 2, 'refused once, then sent once — never twice')
  assert.ok(prompts.every((request) => request.session === B))
  assert.equal(useComposerStore.getState().draft, '')
})

test('a second Enter during a bind sends nothing more', async () => {
  let release!: () => void
  const host = scripted({
    held: [A],
    files: { [B]: [] },
    resumeGate: new Promise<void>((resolve) => {
      release = resolve
    }),
  })
  reset(host, B)
  useComposerStore.getState().setDraft('first')
  const first = useAppStore.getState().submit()
  const second = useAppStore.getState().submit()
  assert.equal(useAppStore.getState().switching?.kind, 'session')
  release()
  await Promise.all([first, second])
  assert.equal(kinds(host).filter((kind) => kind === 'session:resume').length, 1)
  assert.equal(kinds(host).filter((kind) => kind === 'prompt').length, 1)
})

test('a refused bind keeps the draft', async () => {
  const host = scripted({ held: [A], files: { [B]: [] }, refuseResume: true })
  reset(host, B)
  useComposerStore.getState().setDraft('keep me')
  await useAppStore.getState().submit()
  assert.equal(kinds(host).includes('prompt'), false)
  assert.equal(useComposerStore.getState().draft, 'keep me')
  assert.equal(useAppStore.getState().switching, null)
})

test('binding a fresh runtime replays the saved choices before the prompt', async () => {
  const restore = withPrefs({ 'zen.pref.mode': 'plan', 'zen.pref.model': 'p/m2', 'zen.pref.thinking': 'low' })
  try {
    const host = scripted({ held: [A], files: { [B]: [] } })
    reset(host, B)
    useComposerStore.getState().setDraft('hi')
    await useAppStore.getState().submit()
    assert.deepEqual(
      kinds(host).filter((kind) => !['status', 'models', 'commands'].includes(kind)),
      ['session:resume', 'mode', 'model', 'command:thinking', 'prompt'],
    )
  } finally {
    restore()
  }
})

test('/new adopts the listed session before refetching its transcript', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  await useAppStore.getState().runCommand('new', '')
  const kindsSoFar = kinds(host)
  const listAt = kindsSoFar.indexOf('session:list')
  const transcriptAt = kindsSoFar.lastIndexOf('transcript')
  assert.ok(listAt >= 0 && transcriptAt > listAt, 'the listing lands before the transcript it names')
  assert.equal(host.log.requests[transcriptAt]?.session, FRESH)
  assert.equal(useSessionStore.getState().currentPath, FRESH)
})

// ---- viewing (Task 7): a click paints a session without binding it --------

test('viewing a session costs one transcript request and no resume', async () => {
  const host = scripted({
    held: [A],
    files: { [B]: [{ kind: 'user', id: 'b1', text: 'b 的行', timestamp: 1 }] },
  })
  reset(host, A)
  await useAppStore.getState().openSession(B)
  assert.deepEqual(kinds(host), ['transcript'])
  assert.equal(useSessionStore.getState().currentPath, B)
  assert.equal(useSessionStore.getState().resident, false)
  assert.equal(useChatStore.getState().nodes.length, 1, 'painted from the file')
  assert.equal(useChatStore.getState().nodes[0]?.kind, 'user')
  assert.equal(useAppStore.getState().busy, false)
  assert.equal(useStatusStore.getState().status, null)
})

/** The automations page replaces the conversation (App swaps the whole
 * center column). A session row is still the way back: every click on one
 * must land in the chat view, including a click on the row already selected
 * (that one sends no request, so the view flip is the only visible answer). */
test('a session row leaves the automations page for the conversation', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  useSettingsStore.getState().setView('automations')
  await useAppStore.getState().openSession(B)
  assert.equal(useSettingsStore.getState().view, 'chat')
})

test('clicking the selected session from another page still returns to chat', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  useSettingsStore.getState().setView('automations')
  await useAppStore.getState().openSession(A)
  assert.deepEqual(kinds(host), [])
  assert.equal(useSettingsStore.getState().view, 'chat')
})
test('clicking the session on screen again sends nothing', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  await useAppStore.getState().openSession(A)
  assert.deepEqual(kinds(host), [])
})

test('a held session is viewed with its status', async () => {
  const host = scripted({ held: [A, B], files: {} })
  reset(host, A)
  await useAppStore.getState().openSession(B)
  assert.deepEqual(kinds(host), ['transcript', 'status'])
  assert.equal(useSessionStore.getState().resident, true)
})

test('a late snapshot for a session the person already left does not paint', async () => {
  let release!: () => void
  const host = scripted({
    held: [A],
    files: {
      [B]: [{ kind: 'user', id: 'b1', text: 'b 的行', timestamp: 1 }],
      [C]: [{ kind: 'user', id: 'c1', text: 'c 的行', timestamp: 1 }],
    },
    transcriptGates: {
      [B]: new Promise<void>((resolve) => {
        release = resolve
      }),
    },
  })
  reset(host, A)
  const toB = useAppStore.getState().openSession(B)
  await useAppStore.getState().openSession(C)
  release()
  await toB
  assert.deepEqual(useChatStore.getState().nodes.map((node) => node.id), ['c1'])
  assert.equal(useSessionStore.getState().currentPath, C)
})

test('a refused snapshot clears the previous conversation', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  useChatStore
    .getState()
    .applyEvent({ type: 'message_start', message: { role: 'user', text: 'a 的旧行' } } as never)
  await useAppStore.getState().openSession(C) // C has no file and no slot
  assert.deepEqual(useChatStore.getState().nodes, [])
})

test('a bind that finishes after the person moved on does not pull the view back', async () => {
  let release!: () => void
  const host = scripted({
    held: [A],
    files: { [B]: [], [C]: [{ kind: 'user', id: 'c1', text: 'c 的行', timestamp: 1 }] },
    resumeGate: new Promise<void>((resolve) => {
      release = resolve
    }),
  })
  reset(host, B)
  useComposerStore.getState().setDraft('for b')
  const sending = useAppStore.getState().submit()
  await useAppStore.getState().openSession(C)
  release()
  await sending
  assert.equal(useSessionStore.getState().currentPath, C)
  assert.equal(host.log.requests.find((request) => request.type === 'prompt')?.session, B)
})

// ---- Task 8: the remaining writes bind; reads and cancels do not ----------

test('a session op on an unheld view binds first', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, B)
  await useAppStore.getState().clearPending()
  assert.deepEqual(
    kinds(host).filter((kind) => !['status', 'models', 'commands'].includes(kind)).slice(0, 2),
    ['session:resume', 'session:clear_pending'],
  )
  assert.equal(host.log.requests.find((request) => request.op === 'clear_pending')?.session, B)
})

test('rename and pin bind first, and only once', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, B)
  await useAppStore.getState().renameSession(B, '新名字')
  assert.deepEqual(
    kinds(host).filter((kind) => !['status', 'models', 'commands'].includes(kind)).slice(0, 2),
    ['session:resume', 'command:rename'],
  )
  await useAppStore.getState().togglePin(B, true)
  // Held since the rename: the pin goes straight out, with no second bind.
  assert.ok(kinds(host).includes('command:pin'))
  assert.equal(kinds(host).filter((kind) => kind === 'session:resume').length, 1)
})

test('rename and pin on a row that is not on screen never bind', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  await useAppStore.getState().renameSession(B, '新名字')
  await useAppStore.getState().togglePin(B, false)
  const addressed = host.log.requests
    .filter((request) => request.type === 'session' && request.op !== 'list')
    .map((request) => [request.op, request.path, request.title ?? request.pinned])
  assert.deepEqual(addressed, [
    ['rename', B, '新名字'],
    ['pin', B, true],
  ])
  assert.equal(kinds(host).includes('session:resume'), false)
  assert.equal(useSessionStore.getState().currentPath, A)
})

test('forking another row forks in place and keeps the view', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  await useAppStore.getState().forkSession(B)
  const fork = host.log.requests.find(
    (request) => request.type === 'session' && request.op === 'fork',
  )
  assert.equal(fork?.path, B)
  assert.equal(kinds(host).includes('session:resume'), false)
  assert.ok(kinds(host).includes('session:list'), 'the new row needs a refresh')
  assert.equal(useSessionStore.getState().currentPath, A)
})

test('cancel never binds', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, B)
  await useAppStore.getState().cancel()
  assert.deepEqual(kinds(host), ['cancel'])
})

test('new carries its own target and never binds first', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, B)
  await useAppStore.getState().newSession()
  assert.equal(kinds(host)[0], 'session:new')
})

// ---- Task 9: per-session snapshot cache (instant back-and-forth) ----------

test('returning to a session paints its cached pane before the snapshot', async () => {
  let release!: () => void
  const host = scripted({
    held: [B],
    files: {
      [A]: [{ kind: 'user', id: 'a1', text: 'a 的行', timestamp: 1 }],
      [B]: [],
    },
    transcriptGates: {
      [A]: new Promise<void>((resolve) => {
        release = resolve
      }),
    },
  })
  reset(host, A)
  useChatStore
    .getState()
    .applyEvent({ type: 'message_start', message: { role: 'user', text: 'a 的行' } } as never)
  await useAppStore.getState().openSession(B)
  const back = useAppStore.getState().openSession(A)
  // A's snapshot is still in flight; the cached pane is already on screen.
  assert.equal(useChatStore.getState().nodes[0]?.kind, 'user')
  release()
  await back
  // The snapshot revalidates to the file's own rows — the cached pane bought
  // the first paint, not the last word.
  assert.deepEqual(useChatStore.getState().nodes.map((node) => node.id), ['a1'])
})

// ---- a command card survives the transcript refresh it triggers -----------

test('a reset_transcript command keeps its card after the transcript refresh', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  await useAppStore.getState().runCommand('compact', '')
  const nodes = useChatStore.getState().nodes
  const card = nodes.find((node) => node.kind === 'command')
  assert.ok(card, 'the /compact card survived the refresh')
  assert.equal(card.name, 'compact')
  assert.equal(card.message, '已压缩')
})

test('a reset_transcript card lands after the transcript it describes', async () => {
  const host = scripted({ held: [A], files: { [A]: [{ kind: 'user', id: 'a1', text: '行', timestamp: 1 }] } })
  reset(host, A)
  await useAppStore.getState().runCommand('compact', '')
  const nodes = useChatStore.getState().nodes
  assert.equal(nodes[nodes.length - 1]?.kind, 'command')
})

test('a card is dropped when the view moved while the command ran', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  const running = useAppStore.getState().runCommand('compact', '')
  useSessionStore.getState().setCurrent(B)
  await running
  assert.equal(useChatStore.getState().nodes.some((node) => node.kind === 'command'), false)
})

test('/new keeps its card too', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  await useAppStore.getState().runCommand('new', '')
  assert.ok(useChatStore.getState().nodes.some((node) => node.kind === 'command'))
})

// ---- a slow command acknowledges itself before it answers -----------------

test('a slow command shows a pending card before it answers', async () => {
  let release!: () => void
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  const host = scripted({ held: [A], files: { [B]: [] }, commandGate: gate })
  reset(host, A)
  const running = useAppStore.getState().runCommand('compact', '')
  await new Promise((resolve) => setTimeout(resolve, 0))
  const pending = useChatStore.getState().nodes.find((node) => node.kind === 'command')
  assert.ok(pending, 'the card is on screen before the command answers')
  assert.equal(pending.pending, true)
  assert.equal(pending.message, null)
  release()
  await running
  const settled = useChatStore.getState().nodes.find((node) => node.kind === 'command')
  assert.equal(settled.pending, false)
  assert.equal(settled.message, '已压缩')
})

test('a refused slow command settles its pending card instead of adding a second', async () => {
  const host = scripted({ held: [A], files: { [B]: [] }, refuseCommands: ['compact'] })
  reset(host, A)
  await useAppStore.getState().runCommand('compact', '')
  const cards = useChatStore.getState().nodes.filter((node) => node.kind === 'command')
  assert.equal(cards.length, 1)
  assert.equal(cards[0].pending, false)
  assert.equal(cards[0].message, 'cannot compact while the agent is working')
})

test('a fast command gets no pending card', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  await useAppStore.getState().runCommand('help', '')
  const cards = useChatStore.getState().nodes.filter((node) => node.kind === 'command')
  assert.equal(cards.length, 1)
  assert.notEqual(cards[0].pending, true)
})

// ---- the follow-up lane carries attached images ---------------------------

test('a follow-up carries the attached images and clears the composer', async () => {
  const host = scripted({ held: [A], files: {} })
  reset(host, A)
  const dataUrl = 'data:image/png;base64,iVBORw0KGgo='
  useComposerStore.getState().addImages([dataUrl])
  useComposerStore.getState().setDraft('看这张图')
  await useAppStore.getState().followUp('看这张图')
  const frame = host.log.requests.find((request) => request.type === 'follow_up')
  assert.ok(frame, 'the follow-up reached the wire')
  assert.deepEqual(frame.images, [dataUrl])
  assert.equal(useComposerStore.getState().images.length, 0)
  assert.equal(useComposerStore.getState().draft, '')
})

test('a refused follow-up hands the attachments and the text back', async () => {
  const host = scripted({ held: [A], files: { [B]: [] }, refuseResume: true })
  reset(host, B)
  const dataUrl = 'data:image/png;base64,iVBORw0KGgo='
  useComposerStore.getState().addImages([dataUrl])
  useComposerStore.getState().setDraft('看这张图')
  await useAppStore.getState().followUp('看这张图')
  assert.equal(kinds(host).includes('follow_up'), false)
  assert.equal(useComposerStore.getState().images.length, 1)
  assert.equal(useComposerStore.getState().images[0]?.path, dataUrl)
  assert.equal(useComposerStore.getState().draft, '看这张图')
})
