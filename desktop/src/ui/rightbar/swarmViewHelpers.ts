/** Pure view helpers for SwarmPanel: state dot tones, counts, @mention
 * autocomplete detection/filtering/insertion, and safe HTML mention highlighting. */

import type { SwarmBoardMessage, SwarmMemberRecord } from '../../rpc/types.ts'

export type DotTone = 'running' | 'idle' | 'warning' | 'error'

export function memberDotState(state: SwarmMemberRecord['state']): DotTone {
  switch (state) {
    case 'working':
      return 'running'
    case 'waiting':
      return 'idle'
    case 'stopped':
      return 'warning'
    case 'killed':
      return 'error'
  }
}

export function activeMemberCounts(members: readonly SwarmMemberRecord[]): {
  total: number
  alive: number
  working: number
} {
  let alive = 0
  let working = 0
  for (const member of members) {
    if (member.state !== 'killed') alive += 1
    if (member.state === 'working') working += 1
  }
  return { total: members.length, alive, working }
}

export function shortModelName(model: string): string {
  const slash = model.lastIndexOf('/')
  return slash >= 0 && slash < model.length - 1 ? model.slice(slash + 1) : model
}

/** Provider Router provenance on a roster entry (see MemberRecord). */
export type TieredMember = SwarmMemberRecord & {
  tier?: string
  route_fallback?: string
}

/** The tier badge text for a member, or '' when no tier actually applied. */
export function memberTierBadge(member: TieredMember): string {
  return (member.tier ?? '').trim()
}

/** Roster tooltip: name/state/model/workspace plus tier and fallback hints. */
export function memberTooltip(
  member: TieredMember,
  stateLabel: string,
  workspaceLabel = '',
): string {
  const short = shortModelName(member.model)
  const base =
    workspaceLabel === ''
      ? `${member.name} (${stateLabel}) — ${short}`
      : `${member.name} (${stateLabel}) — ${short} / ${workspaceLabel}`
  const parts = [base]
  const tier = memberTierBadge(member)
  const fallback = (member.route_fallback ?? '').trim()
  if (tier !== '') parts.push(`tier: ${tier}`)
  if (fallback !== '') parts.push(`fallback: ${fallback}`)
  return parts.join(' · ')
}

export interface MentionTrigger {
  start: number
  query: string
}

/** Detect an active `@query` token ending at `cursor` (preceded by start or whitespace). */
export function extractAtMentionQuery(text: string, cursor: number): MentionTrigger | null {
  const safeCursor = Math.max(0, Math.min(cursor, text.length))
  const before = text.slice(0, safeCursor)
  const match = /(^|[\s([{"'])@([a-zA-Z0-9_-]*)$/.exec(before)
  if (match === null) return null
  const prefixLen = match[1].length
  const start = match.index + prefixLen
  return { start, query: match[2] }
}

export function filterMentionCandidates(
  members: readonly SwarmMemberRecord[],
  query: string,
): string[] {
  const q = query.trim().toLowerCase()
  const pool: string[] = ['all', 'coordinator']
  for (const member of members) {
    if (member.state !== 'killed' && !pool.includes(member.name)) {
      pool.push(member.name)
    }
  }
  if (q === '') return pool
  return pool.filter((name) => name.toLowerCase().includes(q))
}

export function insertMention(
  text: string,
  cursor: number,
  trigger: MentionTrigger,
  target: string,
): { text: string; cursor: number } {
  const replacement = `@${target} `
  const nextText = text.slice(0, trigger.start) + replacement + text.slice(cursor)
  return { text: nextText, cursor: trigger.start + replacement.length }
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/** Highlight `@name` mentions in sanitized Markdown HTML while skipping `<code>` and `<pre>`. */
export function highlightMentionsInHtml(html: string, mentions: readonly string[]): string {
  const names = [...new Set(mentions.filter((name) => name !== ''))]
  if (names.length === 0) return html
  const pattern = new RegExp(
    `(^|[^a-zA-Z0-9_-])(@(?:${names.map(escapeRegExp).join('|')}))(?![a-zA-Z0-9_-])`,
    'g',
  )
  // Split into HTML tags vs text segments, tracking code/pre nesting depth.
  const parts = html.split(/(<[^>]+>)/g)
  let codeDepth = 0
  return parts
    .map((part) => {
      if (part.startsWith('<')) {
        const lower = part.toLowerCase()
        if (/^<(code|pre)(\s|>)/.test(lower)) codeDepth += 1
        else if (/^<\/(code|pre)>/.test(lower)) codeDepth = Math.max(0, codeDepth - 1)
        return part
      }
      if (codeDepth > 0) return part
      return part.replace(pattern, '$1<span class="swarm-mention">$2</span>')
    })
    .join('')
}

export type BoardCardTone = 'brief' | 'done' | 'error' | 'system' | 'message'

export type BoardFilter = 'all' | 'done' | 'error'

/** Classify a board message for semantic card styling and badge display. */
export function classifyBoardMessage(
  message: Pick<SwarmBoardMessage, 'kind' | 'text'>,
): BoardCardTone {
  if (message.kind === 'error') return 'error'
  if (message.kind === 'system') return 'system'
  if (message.kind === 'brief') return 'brief'
  if (/(?:^|\s)\[done\](?:\s|$|:)/i.test(message.text)) return 'done'
  return 'message'
}

/** Filter board messages by semantic view filter. */
export function filterBoardMessages(
  messages: readonly SwarmBoardMessage[],
  filter: BoardFilter,
): SwarmBoardMessage[] {
  if (filter === 'all') return [...messages]
  return messages.filter((msg) => classifyBoardMessage(msg) === filter)
}

/** Extract a clean single-line preview for collapsed board cards. */
export function summarizeBoardMessage(text: string, maxChars = 110): string {
  const withoutFences = text.replace(/```[\s\S]*?```/g, ' [code] ')
  const lines = withoutFences
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line !== '')
  if (lines.length === 0) return ''
  let summary = lines.join(' ')
  // Strip leading @mentions and status tags like [done] / [stall] already shown in header.
  summary = summary.replace(/^(?:@[a-zA-Z0-9_-]+\s+)+/, '')
  summary = summary.replace(/^\[(?:done|stall)\]\s*:?\s*/i, '')
  // Strip common Markdown syntax tokens for clean plain-text preview.
  summary = summary
    .replace(/^#{1,6}\s+/, '')
    .replace(/^\s*[-*+]\s+/, '')
    .replace(/`([^`]+)`/g, '$1')
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/__([^_]+)__/g, '$1')
    .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
    .replace(/\s+/g, ' ')
    .trim()
  if (summary === '') summary = lines[0]
  if (summary.length <= maxChars) return summary
  return `${summary.slice(0, Math.max(1, maxChars - 1)).trimEnd()}…`
}

/** Format an epoch timestamp (seconds or milliseconds) as HH:MM. */
export function formatBoardTime(ts: number): string {
  if (!Number.isFinite(ts) || ts <= 0) return ''
  const ms = ts < 1_000_000_000_000 ? ts * 1000 : ts
  const date = new Date(ms)
  if (Number.isNaN(date.getTime())) return ''
  const hh = String(date.getHours()).padStart(2, '0')
  const mm = String(date.getMinutes()).padStart(2, '0')
  return `${hh}:${mm}`
}
