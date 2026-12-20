/** Pure helper functions for the Bot Command Center inspector drawers.
 * Kept DOM- and React-free so `node --test` can pin secret-before-save,
 * canonical BotSpec serialization, importer drafts, and approval state. */

import type {
  BotApprovalTicket,
  BotImportDraft,
  BotImportScanResult,
  BotSummary,
} from '../../state/botStore.ts'
import {
  controlFromSchedule,
  emptyControl,
  type ScheduleControl,
} from '../../state/scheduleControl.ts'

// ------------------------------------------------------------------ Approval

export function approvalRiskKey(risk: string): 'low' | 'medium' | 'high' {
  const lower = risk.toLowerCase()
  if (lower === 'high' || lower === 'critical') return 'high'
  if (lower === 'medium' || lower === 'warn') return 'medium'
  return 'low'
}

export function approvalMinutesLeft(
  iso: string | undefined,
  nowMs = Date.now(),
): number | null {
  if (!iso) return null
  const when = Date.parse(iso)
  if (Number.isNaN(when)) return null
  const ms = when - nowMs
  if (ms <= 0) return 0
  return Math.ceil(ms / 60_000)
}

export function approvalSourceLabel(ticket: BotApprovalTicket): string {
  const parts = (ticket.session_key ?? '').split(':')
  const channel = parts[3]?.trim().toLowerCase() ?? ''
  if (channel === 'desktop-room' || channel === 'desktop' || channel === 'web' || channel === 'room') {
    return 'desktop'
  }
  if (channel.startsWith('feishu')) return 'feishu'
  if (channel.startsWith('dingtalk')) return 'dingtalk'
  if (channel === 'cron' || channel === 'trigger') return 'cron'
  return 'desktop'
}

export function approvalDrawerState(
  ticket: BotApprovalTicket | undefined,
  busyTicket: string | null,
  busyAction: string | null,
): {
  found: boolean
  pending: boolean
  busy: boolean
  decided: boolean
  canDecide: boolean
  state: string
} {
  if (!ticket) {
    return {
      found: false,
      pending: false,
      busy: false,
      decided: false,
      canDecide: false,
      state: '',
    }
  }
  const pending = ticket.state === 'pending'
  const busy =
    busyTicket === ticket.ticket_id || busyAction === `ticket:${ticket.ticket_id}`
  return {
    found: true,
    pending,
    busy,
    decided: !pending,
    canDecide: pending && !busy,
    state: ticket.state,
  }
}

// ------------------------------------------------------------------ Editor

export type BotPermissionMode = 'read_only' | 'ask' | 'auto'

export interface BotChannelDraft {
  id: string
  type: string
  transport: string
  credentials_ref: string
  secret_key: string
  secret_value: string
  raw?: Record<string, unknown>
}

export interface BotTriggerDraft {
  id: string
  schedule: string
  prompt: string
  enabled: boolean
  unattended_policy: string
  deliver_channel_id: string
  deliver_target_id: string
  control: ScheduleControl
  timezone?: string
  raw?: Record<string, unknown>
}

export interface BotEditorForm {
  id: string
  name: string
  description: string
  enabled: boolean
  workspace_root: string
  model: string
  system_prompt: string
  skills_enabled: boolean
  skills_allow_text: string
  extra_skill_dirs_text: string
  permission_mode: BotPermissionMode
  triggers: BotTriggerDraft[]
  channels: BotChannelDraft[]
}

function asObj(value: unknown): Record<string, unknown> | undefined {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : undefined
}

function asStr(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback
}

function splitList(raw: string): string[] {
  return raw
    .split(/[\n,]/)
    .map((s) => s.trim())
    .filter((s) => s !== '')
}

export function parseSkillsAllowText(raw: string): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const item of splitList(raw)) {
    if (!seen.has(item)) {
      seen.add(item)
      out.push(item)
    }
  }
  return out
}

export function toggleSkillInAllowText(raw: string, skillName: string): string {
  const trimmed = skillName.trim()
  if (!trimmed) return raw
  const list = parseSkillsAllowText(raw)
  const exists = list.includes(trimmed)
  const next = exists ? list.filter((item) => item !== trimmed) : [...list, trimmed]
  return next.join(', ')
}

const WEEKDAY_NAME_MAP: Record<string, number> = {
  mon: 1,
  tue: 2,
  wed: 3,
  thu: 4,
  fri: 5,
  sat: 6,
  sun: 7,
}

function parseWeekdayToken(raw: string): number[] {
  const days = new Set<number>()
  for (const partRaw of raw.split(',')) {
    const part = partRaw.trim().toLowerCase()
    if (!part) continue
    if (part.includes('-')) {
      const [loStr = '', hiStr = ''] = part.split('-', 2)
      const lo = WEEKDAY_NAME_MAP[loStr] ?? Number(loStr)
      const hi = WEEKDAY_NAME_MAP[hiStr] ?? Number(hiStr)
      if (Number.isInteger(lo) && Number.isInteger(hi) && lo >= 1 && hi <= 7 && lo <= hi) {
        for (let d = lo; d <= hi; d += 1) days.add(d)
      }
    } else {
      const val = WEEKDAY_NAME_MAP[part] ?? Number(part)
      if (Number.isInteger(val) && val >= 1 && val <= 7) days.add(val)
    }
  }
  return [...days].sort((a, b) => a - b)
}

function pad2(value: string | number): string {
  return String(value).padStart(2, '0')
}

export function controlFromTriggerSchedule(schedule: string): ScheduleControl {
  const trimmed = schedule.trim()
  if (!trimmed) return emptyControl()

  const everyMin = /^every\s+(\d+)m(?:in)?$/i.exec(trimmed)
  if (everyMin) {
    return controlFromSchedule({ kind: 'interval', every: Number(everyMin[1]), unit: 'minute', at_minute: 0 })
  }

  const everyHour = /^every\s+(\d+)h(?:our)?(?:@(\d{1,2}))?$/i.exec(trimmed)
  if (everyHour) {
    return controlFromSchedule({
      kind: 'interval',
      every: Number(everyHour[1]),
      unit: 'hour',
      at_minute: everyHour[2] !== undefined ? Number(everyHour[2]) : 0,
    })
  }

  const daily = /^daily\s+(\d{1,2}):(\d{2})$/i.exec(trimmed)
  if (daily) {
    return controlFromSchedule({ kind: 'daily', at: `${pad2(daily[1]!)}:${daily[2]}` })
  }

  const weekly = /^weekly\s+([\w,+-]+)@(\d{1,2}):(\d{2})$/i.exec(trimmed)
  if (weekly) {
    const days = parseWeekdayToken(weekly[1]!)
    return controlFromSchedule({
      kind: 'weekly',
      days: days.length > 0 ? days : [1, 2, 3, 4, 5],
      at: `${pad2(weekly[2]!)}:${weekly[3]}`,
    })
  }

  const monthly = /^monthly\s+(last|\d{1,2})@(\d{1,2}):(\d{2})$/i.exec(trimmed)
  if (monthly) {
    const dayRaw = monthly[1]!.toLowerCase()
    return controlFromSchedule({
      kind: 'monthly',
      day: dayRaw === 'last' ? 'last' : Number(dayRaw),
      at: `${pad2(monthly[2]!)}:${monthly[3]}`,
    })
  }

  const once = /^once\s+(\d{4}-\d{2}-\d{2})\s+(\d{1,2}):(\d{2})$/i.exec(trimmed)
  if (once) {
    return controlFromSchedule({
      kind: 'once',
      on: `${once[1]} ${pad2(once[2]!)}:${once[3]}`,
    })
  }

  const prefixedCron = /^cron\s+(.*)$/i.exec(trimmed)
  if (prefixedCron) {
    return controlFromSchedule({ kind: 'cron', expr: prefixedCron[1]!.trim() })
  }

  const parts = trimmed.split(/\s+/)
  if (parts.length === 5) {
    const [min, hour, dom, mon, dow] = parts
    if (dom === '*' && mon === '*' && dow === '*' && /^\d+$/.test(hour!) && /^\d+$/.test(min!)) {
      return controlFromSchedule({
        kind: 'daily',
        at: `${pad2(hour!)}:${pad2(min!)}`,
      })
    }
    if (
      dom === '*' &&
      mon === '*' &&
      /^\d+(,\d+)*$/.test(dow!) &&
      /^\d+$/.test(hour!) &&
      /^\d+$/.test(min!)
    ) {
      return controlFromSchedule({
        kind: 'weekly',
        days: dow!.split(',').map((d) => Number(d)).filter((d) => d >= 1 && d <= 7),
        at: `${pad2(hour!)}:${pad2(min!)}`,
      })
    }
  }
  return controlFromSchedule({ kind: 'cron', expr: trimmed })
}

export function triggerScheduleString(control: ScheduleControl): string {
  switch (control.kind) {
    case 'interval': {
      const every = Math.max(1, Math.floor(Number(control.every) || 5))
      if (control.unit === 'hour') {
        const atMinute = Math.min(59, Math.max(0, Math.floor(Number(control.atMinute) || 0)))
        return atMinute > 0 ? `every ${every}h@${atMinute}` : `every ${every}h`
      }
      return `every ${every}m`
    }
    case 'daily': {
      const [hh = '09', mm = '00'] = control.at.split(':')
      return `daily ${pad2(hh)}:${pad2(mm)}`
    }
    case 'weekly': {
      const [hh = '09', mm = '00'] = control.at.split(':')
      const days = control.days.length > 0 ? [...control.days].sort((a, b) => a - b).join(',') : '1'
      return `weekly ${days}@${pad2(hh)}:${pad2(mm)}`
    }
    case 'monthly': {
      const [hh = '09', mm = '00'] = control.at.split(':')
      const dom = control.day === 'last' ? 'last' : String(Number(control.day) || 1)
      return `monthly ${dom}@${pad2(hh)}:${pad2(mm)}`
    }
    case 'once': {
      const on = control.on.trim()
      return on ? `once ${on}` : ''
    }
    case 'cron':
      return control.expr.trim()
  }
}

function defaultTimezone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  } catch {
    return 'UTC'
  }
}

export function createBotEditorForm(bot?: BotSummary): BotEditorForm {
  const spec = asObj(bot?.spec)
  const meta = asObj(spec?.metadata)
  const runtime = asObj(spec?.runtime)
  const workspace = asObj(spec?.workspace)
  const caps = asObj(spec?.capabilities)
  const skills = asObj(caps?.skills)
  const interaction = asObj(spec?.interaction)
  const approval = asObj(interaction?.approval)

  const readOnly = caps?.read_only === true || bot?.read_only === true
  const approvalMode = asStr(approval?.mode, 'ask')
  const permission_mode: BotPermissionMode = readOnly
    ? 'read_only'
    : approvalMode === 'auto'
      ? 'auto'
      : 'ask'

  const allowList = Array.isArray(skills?.allow)
    ? (skills.allow as unknown[]).map((s) => String(s))
    : Array.isArray(bot?.skills)
      ? bot.skills
      : []
  const extraDirs = Array.isArray(skills?.extra_dirs)
    ? (skills.extra_dirs as unknown[]).map((s) => String(s))
    : Array.isArray(bot?.extra_skill_dirs)
      ? bot.extra_skill_dirs
      : []

  const rawTriggers = Array.isArray(spec?.triggers)
    ? (spec.triggers as Record<string, unknown>[])
    : Array.isArray(bot?.triggers)
      ? (bot.triggers as Record<string, unknown>[])
      : []

  const triggers: BotTriggerDraft[] = rawTriggers.map((tr, idx) => {
    const schedule = asStr(tr.schedule)
    const deliver = asObj(tr.deliver_to)
    return {
      id: asStr(tr.id ?? tr.trigger_id, `trigger-${idx + 1}`),
      schedule,
      prompt: asStr(tr.prompt),
      enabled: tr.enabled !== false,
      unattended_policy: asStr(tr.unattended_policy, 'read_only'),
      deliver_channel_id: asStr(deliver?.channel_id),
      deliver_target_id: asStr(deliver?.target_id),
      control: controlFromTriggerSchedule(schedule),
      timezone: asStr(tr.timezone) || undefined,
      raw: { ...tr },
    }
  })

  const rawChannels = Array.isArray(spec?.channels)
    ? (spec.channels as Record<string, unknown>[])
    : Array.isArray(bot?.channels)
      ? (bot.channels as Record<string, unknown>[])
      : []

  const channels: BotChannelDraft[] = rawChannels.map((ch, idx) => {
    const chType = asStr(ch.type, 'feishu')
    const lowerType = chType.toLowerCase()
    const defaultTransport = lowerType === 'dingtalk' ? 'stream' : 'websocket'
    const ref = asStr(ch.credentials_ref)
    const derivedKey = ref.startsWith('secret://') ? ref.slice('secret://'.length) : `${bot?.id || 'bot'}_${lowerType}_${idx + 1}`
    return {
      id: asStr(ch.id, `${lowerType}-${idx + 1}`),
      type: chType,
      transport: asStr(ch.transport, defaultTransport),
      credentials_ref: ref,
      secret_key: derivedKey,
      secret_value: '',
      raw: { ...ch },
    }
  })

  return {
    id: asStr(meta?.id, bot?.id ?? ''),
    name: asStr(meta?.name, bot?.name ?? ''),
    description: asStr(meta?.description, bot?.description ?? ''),
    enabled: meta?.enabled !== undefined ? Boolean(meta.enabled) : bot?.enabled !== false,
    workspace_root: asStr(workspace?.root),
    model: asStr(runtime?.model),
    system_prompt: asStr(runtime?.system_prompt),
    skills_enabled: skills?.enabled !== false,
    skills_allow_text: allowList.join(', '),
    extra_skill_dirs_text: extraDirs.join('\n'),
    permission_mode,
    triggers,
    channels,
  }
}

export function buildCanonicalBotSpec(
  form: BotEditorForm,
  resolvedChannelRefs: Record<string, string>,
  existingSpec?: Record<string, unknown>,
): Record<string, unknown> {
  const prevMeta = asObj(existingSpec?.metadata) ?? {}
  const prevRuntime = asObj(existingSpec?.runtime) ?? {}
  const prevWorkspace = asObj(existingSpec?.workspace) ?? {}
  const prevCaps = asObj(existingSpec?.capabilities) ?? {}
  const prevSkills = asObj(prevCaps.skills) ?? {}
  const prevInteraction = asObj(existingSpec?.interaction) ?? {}
  const prevApproval = asObj(prevInteraction.approval) ?? {}

  const allowList = splitList(form.skills_allow_text)
  const extraDirs = splitList(form.extra_skill_dirs_text)
  const readOnly = form.permission_mode === 'read_only'
  const approvalMode = form.permission_mode === 'auto' ? 'auto' : 'ask'

  const triggers = form.triggers
    .map((tr, idx) => {
      const schedule = (tr.schedule || triggerScheduleString(tr.control)).trim()
      if (!schedule) return null
      const deliver =
        tr.deliver_channel_id.trim() && tr.deliver_target_id.trim()
          ? {
              channel_id: tr.deliver_channel_id.trim(),
              target_id: tr.deliver_target_id.trim(),
            }
          : null
      return {
        ...(tr.raw ?? {}),
        id: tr.id.trim() || `trigger-${idx + 1}`,
        type: asStr(tr.raw?.type, 'cron'),
        schedule,
        timezone: tr.timezone || asStr(tr.raw?.timezone) || defaultTimezone(),
        prompt: tr.prompt,
        deliver_to: deliver,
        unattended_policy: tr.unattended_policy || 'read_only',
        enabled: tr.enabled,
      }
    })
    .filter((tr): tr is NonNullable<typeof tr> => tr !== null)

  const channels = form.channels
    .map((ch) => {
      const id = ch.id.trim()
      if (!id) return null
      const ref = resolvedChannelRefs[id] ?? ch.credentials_ref.trim()
      const defaultTransport = ch.type.toLowerCase() === 'dingtalk' ? 'stream' : 'websocket'
      return {
        ...(ch.raw ?? {}),
        id,
        type: ch.type,
        transport: ch.transport.trim() || defaultTransport,
        credentials_ref: ref,
      }
    })
    .filter((ch): ch is NonNullable<typeof ch> => ch !== null)

  return {
    ...(existingSpec ?? {}),
    apiVersion: asStr(existingSpec?.apiVersion, 'zenbot/v1'),
    kind: 'BotSpec',
    metadata: {
      ...prevMeta,
      id: form.id.trim(),
      name: form.name.trim() || form.id.trim(),
      description: form.description.trim(),
      enabled: form.enabled,
    },
    runtime: {
      ...prevRuntime,
      model: form.model.trim() || null,
      system_prompt: form.system_prompt,
    },
    workspace: {
      ...prevWorkspace,
      root: form.workspace_root.trim() || null,
    },
    capabilities: {
      ...prevCaps,
      read_only: readOnly,
      skills: {
        ...prevSkills,
        enabled: form.skills_enabled,
        allow: allowList.length > 0 ? allowList : null,
        extra_dirs: extraDirs,
      },
    },
    interaction: {
      ...prevInteraction,
      approval: {
        ...prevApproval,
        mode: approvalMode,
      },
    },
    triggers,
    channels,
  }
}

export async function saveBotEditorFlow(
  form: BotEditorForm,
  deps: {
    setSecret(key: string, value: string): Promise<string | null>
    saveBot(spec: Record<string, unknown>): Promise<BotSummary | null>
    getNotice?: () => string | null
  },
  existingSpec?: Record<string, unknown>,
): Promise<{
  ok: boolean
  bot: BotSummary | null
  error?: string
  secretRefs: Record<string, string>
}> {
  if (!form.id.trim()) {
    return { ok: false, bot: null, error: 'Bot ID is required.', secretRefs: {} }
  }
  const secretRefs: Record<string, string> = {}
  const plainValues: string[] = []

  for (const ch of form.channels) {
    const chId = ch.id.trim()
    const rawSecret = ch.secret_value.trim()
    if (!chId || !rawSecret) continue
    plainValues.push(rawSecret)
    const key = ch.secret_key.trim() || `${form.id.trim()}_${ch.type}_${chId}`
    const ref = await deps.setSecret(key, rawSecret)
    if (!ref || !ref.startsWith('secret://')) {
      return {
        ok: false,
        bot: null,
        error: deps.getNotice?.() || `Failed to store secret for channel "${chId}".`,
        secretRefs,
      }
    }
    secretRefs[chId] = ref
  }

  const spec = buildCanonicalBotSpec(form, secretRefs, existingSpec)
  const serialized = JSON.stringify(spec)
  for (const plain of plainValues) {
    if (serialized.includes(plain)) {
      return {
        ok: false,
        bot: null,
        error: 'Refusing to save plaintext secret in BotSpec.',
        secretRefs,
      }
    }
  }

  const bot = await deps.saveBot(spec)
  if (!bot) {
    return {
      ok: false,
      bot: null,
      error: deps.getNotice?.() || 'Failed to save Bot.',
      secretRefs,
    }
  }
  return { ok: true, bot, secretRefs }
}

// ------------------------------------------------------------------ Importer

export interface ImportDraftSelection {
  draft: BotImportDraft
  selected: boolean
  sharedSkills: string[]
}

export function initImportDraftSelections(
  scan: BotImportScanResult,
): ImportDraftSelection[] {
  const shared = Array.isArray(scan.shared_skills) ? scan.shared_skills : []
  return scan.drafts.map((draft) => ({
    draft: { ...draft, skills_allow: [...draft.skills_allow] },
    selected: true,
    sharedSkills: [...shared],
  }))
}

export function toggleImportDraftSelected(
  items: ImportDraftSelection[],
  index: number,
): ImportDraftSelection[] {
  return items.map((item, idx) =>
    idx === index ? { ...item, selected: !item.selected } : item,
  )
}

export function toggleImportDraftSharedSkill(
  items: ImportDraftSelection[],
  index: number,
  skill: string,
): ImportDraftSelection[] {
  return items.map((item, idx) => {
    if (idx !== index) return item
    const has = item.sharedSkills.includes(skill)
    if (has) {
      return {
        ...item,
        sharedSkills: item.sharedSkills.filter((s) => s !== skill),
        draft: {
          ...item.draft,
          skills_allow: item.draft.skills_allow.filter((s) => s !== skill),
        },
      }
    }
    return {
      ...item,
      sharedSkills: [...item.sharedSkills, skill],
    }
  })
}

export function updateImportDraftField(
  items: ImportDraftSelection[],
  index: number,
  patch: Partial<Pick<BotImportDraft, 'name' | 'description' | 'id' | 'system_prompt'>>,
): ImportDraftSelection[] {
  return items.map((item, idx) =>
    idx === index ? { ...item, draft: { ...item.draft, ...patch } } : item,
  )
}

export function buildApplyImportPayload(
  items: ImportDraftSelection[],
): BotImportDraft[] {
  return items
    .filter((item) => item.selected)
    .map((item) => {
      const merged: string[] = []
      for (const s of [...item.draft.skills_allow, ...item.sharedSkills]) {
        if (s && !merged.includes(s)) merged.push(s)
      }
      return {
        ...item.draft,
        skills_allow: merged,
      }
    })
}
