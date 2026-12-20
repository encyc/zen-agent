/** RPC client: id-correlated requests over the Tauri bridge, plus an event
 * fan-out for the streamed `rpc:frame` frames. */

import { invoke } from '@tauri-apps/api/core'
import { listen, type UnlistenFn } from '@tauri-apps/api/event'
import type { ServerFrame } from './types.ts'
import { PROTOCOL_VERSION } from './types.ts'
import { startFailureOf, type RuntimeProbe } from '../state/startFailure.ts'
import { forgetLastProjectCwd } from '../state/lastCwd.ts'

export interface StartOptions {
  bin?: string
  cwd?: string
  args?: string[]
}

/** The Tauri side of the client, behind a seam: node tests install a fake
 * because the real bridge only exists inside a webview. */
export interface Bridge {
  invoke<T>(command: string, args?: Record<string, unknown>): Promise<T>
  listen<T>(event: string, handler: (event: { payload: T }) => void): Promise<UnlistenFn>
  /** Restart the app in place (after an installed update). */
  relaunch(): Promise<void>
}

let bridge: Bridge = {
  invoke: (command, args) => invoke(command, args),
  listen: (event, handler) => listen(event, handler),
  relaunch: () => invoke('relaunch_app'),
}

/** Restart the app after an installed update, through the same bridge seam as
 * every other shell command. */
export function relaunchApp(): Promise<void> {
  return bridge.relaunch()
}

/** Open an http(s) URL in the system browser (audit P2: model markdown never
 * navigates the app window). The shell command validates the scheme again. */
export function openExternal(url: string): Promise<void> {
  return bridge.invoke('open_external', { url })
}

/** Test seam: swap the Tauri bridge (the real one needs a webview). */
export function _useBridge(next: Bridge): void {
  bridge = next
}

/** The shell's answer to `get_initial_state`: both boot-time policy flags in
 * one round-trip (camelCase keys come straight from Rust). */
export interface InitialState {
  updatesDisabled: boolean
  selfUpdatable: boolean
}

/** Where the shell looks for the runtime, and what it reports there.
 *
 * The command is `Result<RuntimeProbe, String>`: a resolve is the Ok answer, a
 * rejection is the shell's error string (the diagnostics card shows "unknown"
 * instead of a probe it never got). */
export function runtimeProbe(): Promise<RuntimeProbe> {
  return bridge.invoke<RuntimeProbe>('runtime_probe')
}

/** The two boot flags every launch reads: env-disabled updates and whether
 * this install can replace itself. One invoke, not two. */
export function initialState(): Promise<InitialState> {
  return bridge.invoke<InitialState>('get_initial_state')
}

type EventHandler = (frame: ServerFrame) => void
type BotEventHandler = (frame: Record<string, unknown>) => void

let botEventListener: BotEventHandler | null = null

/** Register a global listener for streamed host-level `bot_event` frames. */
export function setBotEventListener(handler: BotEventHandler | null): void {
  botEventListener = handler
}

export interface ExtTarget {
  project?: string
  session?: string
}

export interface ExtEventNotification {
  ns: string
  op: string
  data: Record<string, unknown>
  project?: string
  session?: string
}

/** Kinds whose request must stay session-free: host-level ops that route by
 * other fields, and `terminal`, whose `session` is a shell token — tagging it
 * would break every terminal op. Caller-set `session` fields always win. */
export const SESSION_TAG_EXEMPT = new Set([
  'hello',
  'project',
  'terminal',
  'runs',
  'shutdown',
  // `automations` names the project it targets and mints its own session: a
  // session tag would pin a new job to the transcript on screen, and the
  // project override below would retarget a row from another project.
  'automations',
  // `bot` is a host-level bridge into the Bot Gateway's store and control
  // socket; it carries no project or session of its own.
  'bot',
])

/** Kinds that name their own project, so the active slot must not overwrite it.
 * The memory switch is per project by definition and the settings page asks for
 * every project at once: letting the active project's root win here made all of
 * them read (and write) the open project's switch. */
export const PROJECT_OVERRIDE_EXEMPT = new Set([
  'automations',
  'bot',
  'memory_state',
  'memory_set',
])

/** Per-process salt + shared counter: two windows share one sidecar pending
 * map, and both used to mint `r1, r2, …` — a collision handed one window's
 * answer to the other. The salt never contains `:` (the host reads an id
 * prefix as a slot key). */
const ID_SALT = Math.random().toString(36).slice(2, 6)
let nextRequestId = 0
const nextId = () => `r${ID_SALT}${(nextRequestId += 1)}`

export class RpcClient {
  /** The project every routed request belongs to; null until the host names
   * its active slot (a v2 server leaves requests untagged). */
  private project: string | null = null
  /** The on-screen session, provided by the shell: session-scoped requests
   * name it so the host serves this session even when another slot is active
   * (a detached session window, a background sibling). */
  private sessionProvider: () => string | null = () => null
  private handlers = new Set<EventHandler>()
  private botEventHandlers = new Set<BotEventHandler>()
  private stderrHandlers = new Set<(line: string) => void>()
  private exitHandlers = new Set<(code: number | null, pid?: number) => void>()
  /** The in-flight listener registration: concurrent starts await one setup
   * instead of each adding its own copy of every handler. */
  private wiring: Promise<void> | null = null

  setProject(root: string | null): void {
    this.project = root === null || root === '' ? null : root
  }

  activeProject(): string | null {
    return this.project
  }

  setSessionProvider(get: () => string | null): void {
    this.sessionProvider = get
  }

  async start(options: StartOptions = {}): Promise<{ pid: number; cwdDropped: boolean }> {
    // A replaced child comes up at a new root; the handshake re-adopts it.
    this.project = null
    if (this.wiring === null) {
      // A failed registration must not poison every later start: drop the
      // cached promise so a retry registers again.
      this.wiring = this.listenAll().catch((error: unknown) => {
        this.wiring = null
        throw error
      })
    }
    await this.wiring
    try {
      const report = await bridge.invoke<{ pid: number; cwdDropped?: boolean }>('rpc_start', {
        options: {
          bin: options.bin ?? null,
          cwd: options.cwd ?? null,
          args: options.args ?? [],
        },
      })
      if (report.cwdDropped === true) {
        // The shell dropped a stale cwd: forget it, or the next boot fails
        // the same way. The cwd helpers live outside the store now, so this
        // needs no late-bound import to stay clear of the boot cycle.
        forgetLastProjectCwd()
      }
      return { pid: report.pid, cwdDropped: report.cwdDropped === true }
    } catch (error) {
      // `rpc_start` rejects with a structured reason when the runtime is gone;
      // anything else keeps travelling as the string it always was.
      const failure = startFailureOf(error)
      throw failure ?? error
    }
  }

  /** Attach the three stream listeners without spawning anything: a window
   * that *adopts* a running sidecar (a detached session window) never calls
   * `start`, so without this its `rpc:frame` handler would never fire and the
   * transcript would freeze at the boot snapshot. Idempotent with `start` —
   * whichever runs first wins, the other joins the same registration. */
  async ensureListening(): Promise<void> {
    if (this.wiring === null) {
      this.wiring = this.listenAll().catch((error: unknown) => {
        this.wiring = null
        throw error
      })
    }
    await this.wiring
  }

  /** Register the three stream listeners once; the promise is what makes a
   * concurrent `start()` join the same registration.
   *
   * A partial failure releases what it already attached: the retry must not
   * leave the first attempt's `rpc:frame` listener alive, or every frame would
   * reach the handlers twice. */
  private async listenAll(): Promise<void> {
    const attached: UnlistenFn[] = []
    try {
      attached.push(
        await bridge.listen<{ frame: ServerFrame }>('rpc:frame', (event) => {
          const frame = event.payload.frame
          if (
            frame !== null &&
            typeof frame === 'object' &&
            (frame as { type?: unknown }).type === 'bot_event'
          ) {
            const botFrame = frame as unknown as Record<string, unknown>
            botEventListener?.(botFrame)
            for (const handler of this.botEventHandlers) handler(botFrame)
          }
          for (const handler of this.handlers) handler(frame)
        }),
      )
      attached.push(
        await bridge.listen<{ line: string }>('rpc:stderr', (event) => {
          for (const handler of this.stderrHandlers) handler(event.payload.line)
        }),
      )
      attached.push(
        await bridge.listen<{ code: number | null; pid?: number }>('rpc:exit', (event) => {
          for (const handler of this.exitHandlers) handler(event.payload.code, event.payload.pid)
        }),
      )
    } catch (error) {
      for (const unlisten of attached) {
        try {
          unlisten()
        } catch {
          // A listener that cannot be released must not mask the registration
          // error that sent us here.
        }
      }
      throw error
    }
  }

  async stop(): Promise<void> {
    await bridge.invoke('rpc_stop').catch(() => {})
  }

  /** Whether the shell already runs a sidecar: a detached session window
   * adopts it instead of spawning a second runtime. A bridge without the
   * command (the scripted dev bridge) answers "not running". */
  async alive(): Promise<boolean> {
    try {
      return (await bridge.invoke<boolean>('rpc_alive')) === true
    } catch {
      return false
    }
  }

  /** Verify the wire contract before any domain request.
   *
   * Rejects with a structured failure (the same shape `rpc_start` rejects
   * with) so the app's diagnostics card can render a version mismatch.
   * Resolves with the host's active project root, which every routed request
   * then names. */
  async handshake(): Promise<string> {
    const frame = await this.send<{
      type?: unknown
      message?: unknown
      protocol_version?: unknown
      active?: unknown
    }>({
      type: 'hello',
    })
    if (frame.type === 'error') {
      const detail =
        typeof frame.message === 'string' && frame.message.trim() !== ''
          ? frame.message.trim()
          : 'zen rpc exited before handshake'
      throw new Error(detail)
    }
    if (frame.protocol_version !== PROTOCOL_VERSION) {
      throw {
        code: 'protocol_mismatch',
        bin: 'zen',
        osError: `client speaks protocol ${PROTOCOL_VERSION}, server answered ${String(frame.protocol_version)}`,
      }
    }
    const active = typeof frame.active === 'string' ? frame.active : ''
    this.setProject(active)
    return active
  }

  /** Send one request and resolve with its result frame, typed `T` by the
   * caller from `rpc/types.ts`.
   *
   * This is the one place an untyped bridge answer becomes a domain frame:
   * callers still gate on `ok` (and `type`) before reading `T`'s fields, and a
   * transport failure still rejects. */
  send<T = Record<string, unknown>>(payload: Record<string, unknown>, timeoutMs?: number): Promise<T> {
    const id = nextId()
    // `hello` and `project` are host-level ops; everything else is served by
    // a slot and must name it.
    // A kind that names its own project keeps it: overwriting here silently
    // retargeted cross-project requests at the active slot.
    const routed =
      payload.type !== 'hello' &&
      payload.type !== 'project' &&
      !PROJECT_OVERRIDE_EXEMPT.has(String(payload.type)) &&
      !('project' in payload) &&
      this.project !== null
    // Session-scoped requests name the on-screen session so the host serves
    // this session's slot even when another one is active. A caller that
    // already set `session` (a pane, a specific transcript) wins; kinds whose
    // `session` field means something else stay untouched.
    const session = this.sessionProvider()
    const tagSession =
      !SESSION_TAG_EXEMPT.has(String(payload.type)) &&
      !('session' in payload) &&
      !('project' in payload) &&
      typeof session === 'string' &&
      session !== ''
    return bridge.invoke<T>('rpc_send', {
      payload: {
        ...payload,
        ...(routed ? { project: this.project } : {}),
        ...(tagSession ? { session } : {}),
        id,
      },
      timeoutMs: timeoutMs ?? null,
    })
  }

  /** Invoke a Host- or Slot-scoped ``ext`` RPC operation. */
  async ext<T = Record<string, unknown>>(
    ns: string,
    op: string,
    params?: Record<string, unknown>,
    target?: ExtTarget,
  ): Promise<T> {
    const frame = await this.send<Record<string, unknown>>({
      type: 'ext',
      ns,
      op,
      ...(params !== undefined ? { params } : {}),
      ...(target?.project !== undefined ? { project: target.project } : {}),
      ...(target?.session !== undefined ? { session: target.session } : {}),
    })
    if (frame.type === 'error' || frame.ok === false) {
      const msg = typeof frame.message === 'string' && frame.message !== ''
        ? frame.message
        : `ext ${ns}.${op} failed`
      const err = new Error(msg) as Error & {
        code?: string
        params?: Record<string, unknown>
      }
      if (typeof frame.code === 'string') err.code = frame.code
      if (frame.params !== null && typeof frame.params === 'object') {
        err.params = frame.params as Record<string, unknown>
      }
      throw err
    }
    return (frame.data ?? {}) as T
  }

  /** Subscribe to ``ext_event`` frames matching ``ns`` (and optional ``op``).
   *
   * The backend puts the namespace, the event name and the payload on the
   * event frame itself — `{ type: 'ext_event', ns, event, data }` — so this
   * reads them from there. (`event` is the app's event NAME, not a nested
   * frame; `op` in the notification mirrors it under the name the spec uses.)
   */
  onExtEvent(
    ns: string,
    op: string | null,
    handler: (event: ExtEventNotification) => void,
  ): () => void {
    return this.onFrame((frame) => {
      if (frame.type !== 'event') return
      const ev = frame.event
      if (ev.type !== 'ext_event') return
      const eventNs = typeof ev.ns === 'string' ? ev.ns : ''
      const eventOp = typeof ev.event === 'string' ? ev.event : ''
      if (eventNs !== ns) return
      if (op !== null && eventOp !== op) return
      const rawData = ev.data
      const data =
        rawData !== null && typeof rawData === 'object' && !Array.isArray(rawData)
          ? (rawData as Record<string, unknown>)
          : {}
      handler({
        ns: eventNs,
        op: eventOp,
        data,
        ...(typeof frame.project === 'string' ? { project: frame.project } : {}),
        ...(typeof frame.session === 'string' ? { session: frame.session } : {}),
      })
    })
  }

  onBotEvent(handler: BotEventHandler): () => void {
    this.botEventHandlers.add(handler)
    return () => this.botEventHandlers.delete(handler)
  }

  onFrame(handler: EventHandler): () => void {
    this.handlers.add(handler)
    return () => this.handlers.delete(handler)
  }

  onStderr(handler: (line: string) => void): () => void {
    this.stderrHandlers.add(handler)
    return () => this.stderrHandlers.delete(handler)
  }

  onExit(handler: (code: number | null, pid?: number) => void): () => void {
    this.exitHandlers.add(handler)
    return () => this.exitHandlers.delete(handler)
  }
}
