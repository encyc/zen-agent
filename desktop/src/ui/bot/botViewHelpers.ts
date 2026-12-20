/** Pure helper functions for the Bot Command Center UI.
 * Kept DOM- and store-free so `node --test` can pin backend contract parsing. */

import type { RailEntry } from '../../state/automationsView.ts'
import type {
  BotChannelHealth,
  BotEngineStatus,
  BotSummary,
  BotTriggerSummary,
} from '../../state/botStore.ts'

export type ChannelDotTone = 'ok' | 'warn' | 'err' | 'off'

export const RAIL_SPAN_SEC = 86_400

export function triggerIdOf(tr: BotTriggerSummary): string {
  return tr.trigger_id ?? tr.id ?? `${tr.bot_id ?? 'bot'}:${tr.schedule}`
}

/** Whether a bot is currently running (supports both `runtime_state` and legacy `state`). */
export function isBotRunning(bot: BotSummary | null | undefined): boolean {
  if (!bot) return false
  return bot.runtime_state === 'running' || bot.state === 'running'
}

export type BotRosterState = 'running' | 'waiting_approval' | 'error' | 'disabled' | 'idle'

/** The one state a roster row shows. Waiting on a person outranks a running
 * round — the approval is the thing only the user can move forward — and a
 * disabled bot is disabled whatever its runtime last said. */
export function botRosterState(
  bot: BotSummary,
  pendingBotIds: ReadonlySet<string>,
): BotRosterState {
  if (bot.enabled === false) return 'disabled'
  if (pendingBotIds.has(bot.id)) return 'waiting_approval'
  const raw = (bot.runtime_state ?? '').toLowerCase()
  if (raw === 'waiting_approval') return 'waiting_approval'
  if (raw === 'running' || raw === 'busy' || raw === 'thinking') return 'running'
  if (raw === 'error' || raw === 'failed') return 'error'
  return 'idle'
}

/** The clock of a bot's next scheduled round (HH:mm), or null when no enabled
 * trigger of its own is due. The row shows this one time; the day's rail in
 * the room has the rest. */
export function nextRunLabel(botId: string, triggers: BotTriggerSummary[]): string | null {
  let bestMs = Infinity
  for (const tr of triggers) {
    if (tr.bot_id !== botId || tr.enabled === false) continue
    const ms = parseTriggerTimeMs(triggerNextRunRaw(tr))
    if (ms !== null && ms < bestMs) {
      bestMs = ms
    }
  }
  if (!Number.isFinite(bestMs)) return null
  const date = new Date(bestMs)
  if (Number.isNaN(date.getTime())) return null
  return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
}

/** Whether the engine is in read-only external bridge mode (`zen bot up`). */
export function isExternalEngine(status: BotEngineStatus | null): boolean {
  if (!status) return false
  const mode = status.mode ?? ''
  const source = status.source ?? ''
  return (
    mode === 'external_bridge' ||
    mode === 'external_readonly' ||
    source === 'external_bridge' ||
    source === 'external'
  )
}

/** Map a channel health status (including `healthy` / `stopped`) to a dot tone. */
export function channelTone(health: BotChannelHealth | undefined): ChannelDotTone {
  if (!health) return 'off'
  const status = health.status.toLowerCase()
  if (
    status === 'connected' ||
    status === 'running' ||
    status === 'healthy' ||
    status === 'ok' ||
    status === 'ready'
  ) {
    return 'ok'
  }
  if (
    status === 'reconnecting' ||
    status === 'rate_limited' ||
    status === 'starting' ||
    status === 'degraded'
  ) {
    return 'warn'
  }
  if (status === 'error' || status === 'failed' || status === 'missing_dependency') {
    return 'err'
  }
  return 'off'
}

/** Parse trigger timestamp strings, stripping trailing `" (in 123.4s)"` suffixes
 * emitted by `TriggerScheduler.list_triggers()`. */
export function parseTriggerTimeMs(raw: unknown): number | null {
  if (typeof raw !== 'string') return null
  const cleaned = raw.trim().replace(/\s*\(in\s+[^)]*\)\s*$/i, '')
  if (!cleaned) return null
  const ms = Date.parse(cleaned)
  return Number.isNaN(ms) ? null : ms
}

export function triggerNextRunRaw(tr: BotTriggerSummary): string | undefined {
  if (typeof tr.next_run_at === 'string' && tr.next_run_at) return tr.next_run_at
  if (typeof tr.next_fire_at === 'string' && tr.next_fire_at) return tr.next_fire_at
  return undefined
}

export function triggerLastStatus(tr: BotTriggerSummary): string {
  const raw = tr.last_status ?? tr.last_state
  return typeof raw === 'string' ? raw : ''
}

/** Merge live runtime rows from `triggers.list` with static metadata from
 * `bot.triggers` (prompt, enabled, etc.) keyed by `trigger_id` / `id`. */
export function mergeBotTriggers(
  bot: BotSummary,
  liveTriggers: BotTriggerSummary[],
): BotTriggerSummary[] {
  const specTriggers = (bot.triggers ?? []).map((tr) => ({ ...tr, bot_id: bot.id }))
  const liveForBot = liveTriggers.filter((tr) => tr.bot_id === bot.id)
  if (liveForBot.length === 0) return specTriggers
  if (specTriggers.length === 0) return liveForBot

  const byId = new Map<string, BotTriggerSummary>()
  for (const spec of specTriggers) {
    byId.set(triggerIdOf(spec), spec)
  }
  const seen = new Set<string>()
  const merged: BotTriggerSummary[] = []
  for (const live of liveForBot) {
    const id = triggerIdOf(live)
    seen.add(id)
    const spec = byId.get(id)
    merged.push(
      spec
        ? {
            ...spec,
            ...live,
            prompt: live.prompt ?? spec.prompt,
            enabled: live.enabled !== undefined ? live.enabled : spec.enabled,
          }
        : live,
    )
  }
  for (const spec of specTriggers) {
    const id = triggerIdOf(spec)
    if (!seen.has(id)) merged.push(spec)
  }
  return merged
}

/** Convert `BotTriggerSummary` rows into `ScheduleRail` entries. */
export function botTriggersToRailEntries(
  triggers: BotTriggerSummary[],
  bots: BotSummary[],
  nowSec: number,
  spanSec = RAIL_SPAN_SEC,
  fallbackLabel = 'trigger',
): RailEntry[] {
  const botNames = new Map(bots.map((b) => [b.id, b.name || b.id]))
  const entries: RailEntry[] = []
  for (const tr of triggers) {
    if (tr.enabled === false) continue
    const id = triggerIdOf(tr)
    const owner =
      (tr.bot_name ?? (tr.bot_id ? botNames.get(tr.bot_id) : undefined)) ||
      tr.bot_id ||
      ''
    const label = tr.prompt?.slice(0, 24) || tr.schedule || fallbackLabel
    const title = owner ? `${owner} · ${label}` : label
    const live = triggerLastStatus(tr).toLowerCase() === 'running'
    if (live) {
      entries.push({ taskId: id, title, at: nowSec, pct: 0, live: true })
      continue
    }
    const dueMs = parseTriggerTimeMs(triggerNextRunRaw(tr))
    if (dueMs === null) continue
    const dueSec = Math.floor(dueMs / 1000)
    if (dueSec <= nowSec || dueSec > nowSec + spanSec) continue
    entries.push({
      taskId: id,
      title,
      at: dueSec,
      pct: Math.min(100, Math.max(0, ((dueSec - nowSec) / spanSec) * 100)),
      live: false,
    })
  }
  return entries.sort((a, b) => a.at - b.at)
}

function formatToolItem(item: unknown): string {
  if (typeof item === 'string') return item
  if (item && typeof item === 'object') {
    const obj = item as Record<string, unknown>
    const name =
      typeof obj.name === 'string'
        ? obj.name
        : typeof obj.tool === 'string'
          ? obj.tool
          : ''
    if (!name) return ''
    const parts: string[] = []
    if (typeof obj.status === 'string' && obj.status) parts.push(obj.status)
    if (typeof obj.duration_ms === 'number' && Number.isFinite(obj.duration_ms)) {
      parts.push(`${Math.round(obj.duration_ms)}ms`)
    }
    return parts.length > 0 ? `${name} (${parts.join(', ')})` : name
  }
  return ''
}

/** Extract tool progress strings from a `RichCardIR` snapshot (`card.sections`
 * with `kind === 'tool_progress_list'`), falling back to `card.tools` /
 * `card.tool_calls`. */
export function extractToolItems(card: Record<string, unknown> | null | undefined): string[] {
  if (!card) return []
  const sections = card.sections
  if (Array.isArray(sections)) {
    const fromSections: string[] = []
    for (const sec of sections) {
      if (!sec || typeof sec !== 'object') continue
      const section = sec as Record<string, unknown>
      if (section.kind !== 'tool_progress_list' || !Array.isArray(section.items)) continue
      for (const item of section.items) {
        const formatted = formatToolItem(item)
        if (formatted) fromSections.push(formatted)
      }
    }
    if (fromSections.length > 0) return fromSections
  }
  const raw = card.tools ?? card.tool_calls
  if (!Array.isArray(raw)) return []
  return raw.map(formatToolItem).filter((s) => s !== '')
}

/** Read workspace root and model from `bot_spec_to_dict()` output (`spec.workspace.root`
 * and `spec.runtime.model`), with legacy flat fallbacks. */
export function extractBotWorkspaceAndModel(
  bot: BotSummary,
  defaultModelLabel: string,
): { workspace: string; model: string } {
  const spec = bot.spec as Record<string, unknown> | undefined
  const workspaceObj =
    spec && typeof spec.workspace === 'object' && spec.workspace
      ? (spec.workspace as Record<string, unknown>)
      : undefined
  const runtimeObj =
    spec && typeof spec.runtime === 'object' && spec.runtime
      ? (spec.runtime as Record<string, unknown>)
      : undefined
  const legacyModelObj =
    spec && typeof spec.model === 'object' && spec.model
      ? (spec.model as Record<string, unknown>)
      : undefined

  const workspace =
    (workspaceObj && typeof workspaceObj.root === 'string' && workspaceObj.root) ||
    (spec && typeof spec.workspace_root === 'string' && spec.workspace_root) ||
    (typeof bot.path === 'string' ? bot.path : '') ||
    '—'
  const model =
    (runtimeObj && typeof runtimeObj.model === 'string' && runtimeObj.model) ||
    (legacyModelObj && typeof legacyModelObj.name === 'string' && legacyModelObj.name) ||
    (spec && typeof spec.model === 'string' && spec.model) ||
    defaultModelLabel

  return { workspace, model }
}
