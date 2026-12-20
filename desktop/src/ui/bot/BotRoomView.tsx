/** Collaboration Room center view: top ScheduleRail for today's bot triggers,
 * live streaming message feed with collapsible tool bars and nested delegation
 * cards, and the @mention + default triage composer. */

import { useEffect, useMemo, useRef, useState } from 'react'
import { useLocale, useT } from '../../i18n/locale.ts'
import type { RailEntry } from '../../state/automationsView.ts'
import type {
  BotDelegationEvent,
  BotRoomMessage,
  BotSessionSummary,
  BotSummary,
  BotTriggerSummary,
} from '../../state/botStore.ts'
import { ScheduleRail } from '../automations/ScheduleRail.tsx'
import { ChevronDownIcon, ChevronRightIcon, SendArrowUpIcon } from '../icons.tsx'
import css from './BotPage.module.css'

export interface BotRoomViewProps {
  bots: BotSummary[]
  roomMessages: BotRoomMessage[]
  triggers: BotTriggerSummary[]
  sessions: BotSessionSummary[]
  isExternal: boolean
  onSend(text: string, mentions: string[], defaultBotId?: string): Promise<boolean>
  onOpenTranscript(sessionKey: string): void
}

const RAIL_SPAN_SEC = 86_400

function triggerIdOf(tr: BotTriggerSummary): string {
  return tr.trigger_id ?? tr.id ?? `${tr.bot_id ?? 'bot'}:${tr.schedule}`
}

/** Pure adapter converting BotTriggerSummary rows into ScheduleRail entries. */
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
    if (!tr.enabled) continue
    const id = triggerIdOf(tr)
    const owner = (tr.bot_name ?? (tr.bot_id ? botNames.get(tr.bot_id) : undefined)) || tr.bot_id || ''
    const title = owner ? `${owner} · ${tr.prompt?.slice(0, 24) || fallbackLabel}` : tr.prompt?.slice(0, 28) || fallbackLabel
    const live = (tr.last_status ?? '').toLowerCase() === 'running'
    if (live) {
      entries.push({ taskId: id, title, at: nowSec, pct: 0, live: true })
      continue
    }
    if (!tr.next_run_at) continue
    const dueMs = Date.parse(tr.next_run_at)
    if (Number.isNaN(dueMs)) continue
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

function sourceBadge(
  source: string,
  t: ReturnType<typeof useT>,
): { label: string; tone: string } | null {
  const s = source.toLowerCase()
  if (s === 'feishu' || s === 'lark') return { label: t('bot.room.source.feishu'), tone: 'feishu' }
  if (s === 'dingtalk') return { label: t('bot.room.source.dingtalk'), tone: 'dingtalk' }
  if (s === 'cron' || s === 'trigger' || s === 'schedule') {
    return { label: t('bot.room.source.trigger'), tone: 'cron' }
  }
  if (s === 'user') return { label: t('bot.room.source.user'), tone: 'user' }
  if (s === 'desktop' || s === 'web') return { label: t('bot.room.source.desktop'), tone: 'desktop' }
  return null
}

function extractMentions(text: string, bots: BotSummary[]): string[] {
  const known = new Set(bots.map((b) => b.id))
  const found: string[] = []
  const re = /@([a-zA-Z0-9_-]+)/g
  let match: RegExpExecArray | null
  while ((match = re.exec(text)) !== null) {
    const id = match[1]
    if (id && known.has(id) && !found.includes(id)) {
      found.push(id)
    }
  }
  return found
}

function extractToolItems(card: Record<string, unknown> | null | undefined): string[] {
  if (!card) return []
  const raw = card.tools ?? card.tool_calls
  if (!Array.isArray(raw)) return []
  return raw
    .map((item) => {
      if (typeof item === 'string') return item
      if (item && typeof item === 'object') {
        const obj = item as Record<string, unknown>
        const name = typeof obj.name === 'string' ? obj.name : typeof obj.tool === 'string' ? obj.tool : ''
        const status = typeof obj.status === 'string' ? ` (${obj.status})` : ''
        return name ? `${name}${status}` : ''
      }
      return ''
    })
    .filter((s) => s !== '')
}

function formatClock(iso: string | undefined): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

export function BotRoomView({
  bots,
  roomMessages,
  triggers,
  sessions,
  isExternal,
  onSend,
  onOpenTranscript,
}: BotRoomViewProps): JSX.Element {
  const t = useT()
  const locale = useLocale()
  const enabledBots = useMemo(() => bots.filter((b) => b.enabled !== false), [bots])
  const [defaultBotId, setDefaultBotId] = useState<string>('')
  const [draft, setDraft] = useState('')
  const [sending, setSending] = useState(false)
  const [mentionQuery, setMentionQuery] = useState<string | null>(null)
  const feedEndRef = useRef<HTMLDivElement | null>(null)

  const resolvedDefaultBot =
    defaultBotId && enabledBots.some((b) => b.id === defaultBotId)
      ? defaultBotId
      : enabledBots[0]?.id ?? ''

  const [nowSec, setNowSec] = useState(() => Math.floor(Date.now() / 1000))
  useEffect(() => {
    const timer = window.setInterval(() => setNowSec(Math.floor(Date.now() / 1000)), 30_000)
    return () => window.clearInterval(timer)
  }, [])

  useEffect(() => {
    feedEndRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [roomMessages.length])

  const tz = useMemo(() => {
    try {
      return Intl.DateTimeFormat().resolvedOptions().timeZone || 'Local'
    } catch {
      return 'Local'
    }
  }, [])

  const railEntries = useMemo(
    () =>
      botTriggersToRailEntries(
        triggers,
        bots,
        nowSec,
        RAIL_SPAN_SEC,
        t('bot.room.triggerFallback'),
      ),
    [triggers, bots, nowSec, t],
  )

  const handleOpenRailNode = (taskId: string): void => {
    const tr = triggers.find((item) => triggerIdOf(item) === taskId)
    if (!tr) return
    const sessionKey = typeof tr.session_key === 'string' && tr.session_key ? tr.session_key : undefined
    if (sessionKey) {
      onOpenTranscript(sessionKey)
      return
    }
    const latest = sessions.find((s) => s.bot_id === tr.bot_id)
    if (latest) {
      onOpenTranscript(latest.session_key)
    }
  }

  const handleDraftChange = (value: string): void => {
    setDraft(value)
    const match = /(?:^|\s)@([a-zA-Z0-9_-]*)$/.exec(value)
    setMentionQuery(match ? match[1] ?? '' : null)
  }

  const mentionCandidates = useMemo(() => {
    if (mentionQuery === null) return []
    const q = mentionQuery.toLowerCase()
    return enabledBots.filter(
      (b) => b.id.toLowerCase().includes(q) || (b.name ?? '').toLowerCase().includes(q),
    )
  }, [enabledBots, mentionQuery])

  const insertMention = (botId: string): void => {
    setDraft((prev) => prev.replace(/@([a-zA-Z0-9_-]*)$/, `@${botId} `))
    setMentionQuery(null)
  }

  const submit = async (): Promise<void> => {
    const text = draft.trim()
    if (!text || sending || isExternal) return
    setSending(true)
    const mentions = extractMentions(text, enabledBots)
    const ok = await onSend(text, mentions, mentions.length === 0 ? resolvedDefaultBot || undefined : undefined)
    setSending(false)
    if (ok) {
      setDraft('')
      setMentionQuery(null)
    }
  }

  return (
    <div className={css.room}>
      <div className={css.roomRail}>
        <ScheduleRail
          entries={railEntries}
          next={null}
          now={nowSec}
          span={RAIL_SPAN_SEC}
          locale={locale}
          tz={tz}
          onOpen={handleOpenRailNode}
        />
      </div>

      {isExternal && <div className={css.readonlyBanner}>{t('bot.room.readonlyBanner')}</div>}

      <div className={css.roomFeed}>
        {roomMessages.length === 0 ? (
          <div className={css.roomEmpty}>
            <h2 className={css.roomEmptyTitle}># {t('bot.room.title')}</h2>
            <p className={css.hint}>{t('bot.room.empty')}</p>
          </div>
        ) : (
          <ul className={css.msgList}>
            {roomMessages.map((msg) => (
              <RoomMessageItem
                key={String(msg.id)}
                msg={msg}
                bots={bots}
                onOpenTranscript={onOpenTranscript}
              />
            ))}
          </ul>
        )}
        <div ref={feedEndRef} />
      </div>

      <div className={css.composerWrap}>
        {mentionQuery !== null && mentionCandidates.length > 0 && (
          <ul className={css.mentionMenu} role="listbox">
            {mentionCandidates.map((bot) => (
              <li key={bot.id}>
                <button
                  type="button"
                  className={css.mentionOption}
                  onClick={() => insertMention(bot.id)}
                >
                  <span className={css.mentionId}>@{bot.id}</span>
                  <span className={css.meta}>{bot.name}</span>
                </button>
              </li>
            ))}
          </ul>
        )}

        <div className={css.composerBar}>
          <div className={css.composerMeta}>
            <label className={css.triageLabel}>
              <span>{t('bot.room.defaultTriage')}</span>
              <select
                className={css.triageSelect}
                value={resolvedDefaultBot}
                onChange={(e) => setDefaultBotId(e.target.value)}
                disabled={enabledBots.length === 0 || isExternal}
              >
                {enabledBots.length === 0 && <option value="">—</option>}
                {enabledBots.map((bot) => (
                  <option key={bot.id} value={bot.id}>
                    {bot.name || bot.id}
                  </option>
                ))}
              </select>
            </label>
            <span className={css.mentionHint}>{t('bot.room.mentionHint')}</span>
          </div>

          <div className={css.composerRow}>
            <textarea
              className={css.composerInput}
              rows={2}
              value={draft}
              disabled={isExternal || sending}
              placeholder={t('bot.room.composer.placeholder')}
              onChange={(e) => handleDraftChange(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault()
                  void submit()
                }
              }}
            />
            <button
              type="button"
              className={css.sendBtn}
              disabled={isExternal || sending || !draft.trim()}
              onClick={() => void submit()}
              aria-label={t('bot.room.composer.send')}
            >
              <SendArrowUpIcon size={14} />
              <span>{t('bot.room.composer.send')}</span>
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}

function RoomMessageItem({
  msg,
  bots,
  onOpenTranscript,
}: {
  msg: BotRoomMessage
  bots: BotSummary[]
  onOpenTranscript(sessionKey: string): void
}): JSX.Element {
  const t = useT()
  const [toolsOpen, setToolsOpen] = useState(false)
  const badge = sourceBadge(msg.source, t)
  const tools = extractToolItems(msg.card)
  const botName =
    msg.sender_name ||
    bots.find((b) => b.id === msg.bot_id)?.name ||
    msg.bot_id ||
    msg.sender_id
  const time = formatClock(msg.created_at)
  const sessionKey =
    msg.card && typeof msg.card.session_key === 'string' && msg.card.session_key
      ? msg.card.session_key
      : undefined

  return (
    <li className={css.msgItem} data-source={msg.source}>
      <div className={css.msgHead}>
        <span className={css.msgSender}>{botName}</span>
        {badge && (
          <span className={css.sourceBadge} data-tone={badge.tone}>
            {badge.label}
          </span>
        )}
        {msg.streaming && <span className={css.streamingTag}>{t('bot.room.streaming')}</span>}
        {time && <span className={css.msgTime}>{time}</span>}
        {sessionKey && (
          <button
            type="button"
            className={css.linkBtn}
            onClick={() => onOpenTranscript(sessionKey)}
          >
            {t('bot.room.viewTranscript')}
          </button>
        )}
      </div>

      {msg.text && <div className={css.msgText}>{msg.text}</div>}

      {tools.length > 0 && (
        <div className={css.toolsWrap}>
          <button
            type="button"
            className={css.toolsToggle}
            onClick={() => setToolsOpen((prev) => !prev)}
            aria-expanded={toolsOpen}
          >
            {toolsOpen ? <ChevronDownIcon size={12} /> : <ChevronRightIcon size={12} />}
            <span>
              {t('bot.room.tools')} ({tools.length})
            </span>
          </button>
          {toolsOpen && (
            <ul className={css.toolsList}>
              {tools.map((item, idx) => (
                <li key={idx} className={css.toolItem}>
                  {item}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {msg.delegations && msg.delegations.length > 0 && (
        <div className={css.delegations}>
          {msg.delegations.map((del, idx) => (
            <DelegationCard
              key={`${del.trace_id}-${del.target_bot_id}-${idx}`}
              delegation={del}
              bots={bots}
              onOpenTranscript={onOpenTranscript}
            />
          ))}
        </div>
      )}
    </li>
  )
}

function DelegationCard({
  delegation,
  bots,
  onOpenTranscript,
}: {
  delegation: BotDelegationEvent
  bots: BotSummary[]
  onOpenTranscript(sessionKey: string): void
}): JSX.Element {
  const t = useT()
  const targetName =
    bots.find((b) => b.id === delegation.target_bot_id)?.name || delegation.target_bot_id
  const raw = delegation.status.toLowerCase()
  const statusKey =
    raw === 'completed' || raw === 'done' || raw === 'ok'
      ? 'bot.room.delegation.completed'
      : raw === 'failed' || raw === 'error'
        ? 'bot.room.delegation.failed'
        : raw === 'blocked' || raw === 'denied'
          ? 'bot.room.delegation.blocked'
          : 'bot.room.delegation.running'

  return (
    <div className={css.delegationCard} data-status={raw}>
      <span className={css.delegationTitle}>
        {t('bot.room.delegation.label', { target: targetName })}
      </span>
      <span className={css.delegationStatus} data-status={raw}>
        {t(statusKey)}
      </span>
      {typeof delegation.tokens_used === 'number' && delegation.tokens_used > 0 && (
        <span className={css.meta}>
          {t('bot.room.delegation.tokens', { n: delegation.tokens_used })}
        </span>
      )}
      {delegation.session_key && (
        <button
          type="button"
          className={css.linkBtn}
          onClick={() => onOpenTranscript(delegation.session_key!)}
        >
          {t('bot.room.viewTranscript')}
        </button>
      )}
      {delegation.error && <span className={css.delegationErr}>{delegation.error}</span>}
    </div>
  )
}
