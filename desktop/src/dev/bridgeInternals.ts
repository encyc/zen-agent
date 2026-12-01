/** The scripted bridge's Tauri IPC surface: `invoke`/`listen` and the process
 * lifecycle commands the shell calls directly (no JSONL RPC in between). */

import type { BridgeContext } from './bridgeTypes.ts'

export interface BridgeInternalsInput {
  ctx: BridgeContext
  callbacks: Map<number, (payload: unknown) => void>
  listeners: Map<string, ((payload: unknown) => void)[]>
  /** The fake's id sequences; shared so a later `listen` outlives this object. */
  counters: { callback: number; event: number; pid: number }
  respond: (payload: Record<string, unknown>) => Promise<Record<string, unknown>>
}

export function createInternals({ ctx, callbacks, listeners, counters, respond }: BridgeInternalsInput) {
  const state = ctx.state
  return {
    // The api package reads these for getCurrentWindow/getCurrentWebviewWindow;
    // boot calls the latter to show the window after the first paint.
    metadata: {
      currentWindow: { label: 'main' },
      currentWebview: { label: 'main' },
    },
    transformCallback(callback: (payload: unknown) => void) {
      const id = counters.callback
      counters.callback += 1
      callbacks.set(id, callback)
      return id
    },
    unregisterCallback(id: number) {
      callbacks.delete(id)
    },
    async invoke(
      cmd: string,
      args: Record<string, unknown> & { payload?: Record<string, unknown> },
    ) {
      if (cmd === 'plugin:event|listen') {
        const handler = callbacks.get(args.handler as number)
        if (handler !== undefined) {
          const event = String(args.event)
          const list = listeners.get(event) ?? []
          list.push(handler)
          listeners.set(event, list)
        }
        return counters.event++
      }
      if (cmd === 'plugin:event|unlisten') return null
      if (cmd === 'rpc_start') {
        const options = (args.options ?? {}) as {
          cwd?: string | null
          args?: string[]
        }
        const pid = counters.pid
        counters.pid += 1
        const flags = options.args ?? []
        state.starts.push({ cwd: options.cwd ?? null, pid, args: flags })
        // The real child opens the resumed session while it boots, so the
        // list's `current` flag must agree with the spawn flags.
        const resumeAt = flags.indexOf('--resume')
        const resumed =
          resumeAt >= 0 && flags[resumeAt + 1] !== undefined ? flags[resumeAt + 1] : ''
        const cwd = options.cwd ?? ''
        if (cwd !== '') {
          state.activeRoot = cwd
          ctx.slotSessions.set(cwd, resumed !== '' ? resumed : (state.heldSession ?? '/sessions/a.jsonl'))
          ctx.currentSessionPath = ctx.slotSessions.get(cwd) ?? ctx.currentSessionPath
        }
        if (state.startHangs === true) {
          await new Promise<never>(() => {})
        }
        return { pid }
      }
      if (cmd === 'rpc_stop') return null
      if (cmd === 'get_initial_state') {
        return {
          updatesDisabled: state.updatesDisabled ?? false,
          selfUpdatable: state.selfUpdatable ?? true,
        }
      }
      // `runtime_probe` is a `Result<RuntimeProbe, String>`: the Ok branch.
      if (cmd === 'runtime_probe') {
        return { resolved: '/app/zen', exists: true, version: '0.0.0-e2e' }
      }
      // The shell shows its window after the ready frame paints.
      if (cmd === 'plugin:window|show') {
        state.showCalls = (state.showCalls ?? 0) + 1
        return null
      }
      if (cmd === 'plugin:dialog|open') return state.dialogSelection
      if (cmd === 'plugin:path|resolve_directory') return '/Users/e2e'
      if (cmd === 'rpc_send') {
        const payload = args.payload ?? {}
        state.calls.push(payload)
        // The fake's status answers track the frames the client sent, so a
        // mode switch reads back on the next status poll.
        if (payload.type === 'mode' && typeof payload.mode === 'string') {
          ctx.currentMode = payload.mode
        }
        return respond(payload)
      }
      throw new Error(`unexpected invoke: ${cmd}`)
    },
  }
}
