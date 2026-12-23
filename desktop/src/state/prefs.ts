/** The user's session choices that must outlive the runtime process.
 *
 * The runtime is cwd-bound: switching projects replaces the `zen rpc` child,
 * and a fresh child comes up with fresh defaults (ask mode, catalog model, no
 * thinking level). These three choices belong to the person, not the folder,
 * so they live in localStorage and are replayed onto every new child. Nothing
 * here talks to the wire — `appStore` owns that — which keeps it testable
 * without Tauri. */

import type { Mode } from '../rpc/types.ts'
import { getSpawnConfig } from '../shell/spawn.ts'

export const MODE_KEY = 'zen.pref.mode'
export const MODEL_KEY = 'zen.pref.model'
export const THINKING_KEY = 'zen.pref.thinking'

/** THINKING_LEVELS in `zenagent/app/commands/registry.py`. */
export const THINKING_LEVELS = ['off', 'low', 'medium', 'high', 'max'] as const

export interface SessionPrefs {
  mode: Mode | null
  model: string | null
  thinking: string | null
}

/** What a freshly spawned child answers `status` with, before any replay. */
export interface LiveChoices {
  mode?: string | null
  model?: string | null
  thinking?: string | null
}

const MODES: readonly string[] = ['plan', 'ask', 'auto']

function storage(): Storage | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage
  } catch {
    return null
  }
}

function read(key: string): string | null {
  try {
    const value = storage()?.getItem(key)
    return value === undefined || value === null || value === '' ? null : value
  } catch {
    return null
  }
}

function write(key: string, value: string | null): void {
  try {
    if (value === null || value === '') storage()?.removeItem(key)
    else storage()?.setItem(key, value)
  } catch {
    // A full or disabled storage costs the replay, not the session.
  }
}

export function loadPrefs(): SessionPrefs {
  const stored = read(MODE_KEY)
  const mode = stored
  const thinking = read(THINKING_KEY)
  return {
    mode: mode !== null && MODES.includes(mode) ? (mode as Mode) : null,
    model: read(MODEL_KEY),
    thinking:
      thinking !== null && (THINKING_LEVELS as readonly string[]).includes(thinking)
        ? thinking
        : null,
  }
}

/** The label for the saved model pref: the bare id of a `provider/model` ref
 * (the composer shows it while the view has no status to read). */
export function prefModelLabel(ref: string | null): string {
  if (ref === null) return ''
  const slash = ref.lastIndexOf('/')
  return slash >= 0 ? ref.slice(slash + 1) : ref
}

export function savePref(field: keyof SessionPrefs, value: string | null): void {
  const key = field === 'mode' ? MODE_KEY : field === 'model' ? MODEL_KEY : THINKING_KEY
  write(key, value)
}

/** Extra attempts the child gets per assistant call.
 *
 * The runtime only retries while nothing has been shown yet (see
 * `zenagent/retry.py`), so this costs no streaming: a dropped connection
 * before the first token is retried invisibly instead of ending the run with
 * "Cannot reach the model provider". A flaky uplink loses a connect for a few
 * seconds at a time, which one extra attempt does not cover. */
export const SPAWN_RETRIES = 10

/** The flags every child gets.
 *
 * `--mode ask` is the released-binary-compatible default (old zen binaries
 * crash without an explicit mode); the user's own mode travels as a replay
 * frame once the child is up, so a stale pref can never fail a spawn.
 *
 * **No `--no-mcp`.** The shell ships an MCP settings page (add/test/remove) and
 * a Plugins page; both act through this child's runtime, so a child with MCP
 * off makes every server in them unreachable and every plugin "ready" but
 * unusable. MCP servers are the one thing the GUI must be able to switch on.
 *
 * `resume` opens that session as the child boots: a project switch then
 * arrives with its transcript already attached, instead of booting a blank
 * session and replacing it with an RPC resume one round trip later. */
export function spawnArgs(resume?: string | null): string[] {
  const { app, args } = getSpawnConfig()
  if (args) {
    const flags = [...args]
    if (app !== undefined && app !== '') flags.push('--app', app)
    if (resume) flags.push('--resume', resume)
    return flags
  }
  const flags = ['--mode', 'ask', '--retries', String(SPAWN_RETRIES)]
  if (resume) flags.push('--resume', resume)
  // Scheduling lives in the desktop backend by design: every child this app
  // spawns owns the machine-level scheduler lock (spec §7.4).
  // `--no-default-model` opens with no model selected instead of silently
  // claiming the catalog default: the chip then says "选择模型" until the
  // person picks one, and a send fails with the no-model notice.
  flags.push(
    '--automations',
    '--builtin-browser',
    '--desktop-charts',
    '--no-default-model',
  )
  if (app !== undefined && app !== '') flags.push('--app', app)
  return flags
}

/** The frames that bring a fresh child onto the user's last choices.
 *
 * Order matters: a model switch may reset the thinking level, so thinking is
 * replayed last. Mode is a pure runtime flag and goes first. The stored model
 * is a ``provider/model`` ref — a bare id can exist under several providers
 * (opencode-go mirrors deepseek's ids), and replaying it would silently pick
 * the catalog's first provider. */
export function replayFrames(
  prefs: SessionPrefs,
  live: LiveChoices,
): Record<string, unknown>[] {
  const frames: Record<string, unknown>[] = []
  if (prefs.mode !== null && prefs.mode !== live.mode) {
    frames.push({ type: 'mode', mode: prefs.mode })
  }
  if (prefs.model !== null && prefs.model !== live.model) {
    frames.push({ type: 'model', model_id: prefs.model })
  }
  if (prefs.thinking !== null && prefs.thinking !== (live.thinking ?? 'off')) {
    frames.push({ type: 'command', name: 'thinking', argument: prefs.thinking })
  }
  return frames
}
