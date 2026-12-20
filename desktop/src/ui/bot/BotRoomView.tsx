/* eslint-disable jsx-a11y/no-static-element-interactions, jsx-a11y/click-events-have-key-events */
/** Collaboration Room center view: top ScheduleRail for today's bot triggers,
 * live streaming message feed with collapsible tool bars and nested delegation
 * cards, and the @mention + default triage composer. */

import { useEffect, useMemo, useRef, useState, type MouseEvent } from 'react'
import clsx from 'clsx'
import { useLocale, useT } from '../../i18n/locale.ts'
import { openExternal } from '../../rpc/client.ts'
import type {
  BotDelegationEvent,
  BotRoomMessage,
  BotSessionSummary,
  BotSummary,
  BotTriggerSummary,
} from '../../state/botStore.ts'
import { ScheduleRail } from '../automations/ScheduleRail.tsx'
import { useMarkdown } from '../chat/markdown.ts'
import { externalLinkAction } from '../chat/markdownLinks.ts'
import chatCss from '../chat/AssistantNodeView.module.css'
import { copyText } from '../clipboard.ts'
import { BotIcon, PanelRightIcon } from '../icons.tsx'
import { StateDot, TextShimmer } from '../primitives.tsx'
import { BotComposer } from './BotComposer.tsx'
import {
  RAIL_SPAN_SEC,
  botTriggersToRailEntries,
  triggerIdOf,
} from './botViewHelpers.ts'
import css from './BotPage.module.css'

export { botTriggersToRailEntries }

export interface BotRoomViewProps {
  bots: BotSummary[]
  roomMessages: BotRoomMessage[]
  triggers: BotTriggerSummary[]
  sessions: BotSessionSummary[]
  isExternal: boolean
  onSend(text: string, mentions: string[], defaultBotId?: string, images?: string[]): Promise<boolean>
  onOpenTranscript(sessionKey: string): void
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
  if (s === 'user' || s === 'desktop_user') return { label: t('bot.room.source.user'), tone: 'user' }
  if (s === 'desktop' || s === 'web') return { label: t('bot.room.source.desktop'), tone: 'desktop' }
  return null
}

function stripLeadingMentions(text: string): string {
  const cleaned = text.replace(/^(?:@[A-Za-z0-9._-]+\s+)+/, '').trim()
  return cleaned || text.trim()
}

function isBotMessage(msg: BotRoomMessage): boolean {
  return msg.source === 'bot' || (msg.source !== 'user' && msg.source !== 'desktop_user' && Boolean(msg.bot_id))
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
  const feedRef = useRef<HTMLDivElement | null>(null)
  const feedEndRef = useRef<HTMLDivElement | null>(null)
  const stickToBottomRef = useRef(true)

  const resolvedDefaultBot =
    defaultBotId && enabledBots.some((b) => b.id === defaultBotId)
      ? defaultBotId
      : enabledBots[0]?.id ?? ''

  const [nowSec, setNowSec] = useState(() => Math.floor(Date.now() / 1000))
  useEffect(() => {
    const timer = window.setInterval(() => setNowSec(Math.floor(Date.now() / 1000)), 30_000)
    return () => window.clearInterval(timer)
  }, [])

  const lastMsg = roomMessages[roomMessages.length - 1]
  const lastStreaming = Boolean(lastMsg?.streaming)
  const tailSignal = `${roomMessages.length}:${lastMsg?.id ?? ''}:${lastMsg?.text.length ?? 0}:${lastMsg?.delegations?.length ?? 0}`

  const handleFeedScroll = (): void => {
    const el = feedRef.current
    if (!el) return
    const gap = el.scrollHeight - el.scrollTop - el.clientHeight
    stickToBottomRef.current = gap <= 72
  }

  useEffect(() => {
    if (!stickToBottomRef.current) return
    feedEndRef.current?.scrollIntoView({
      behavior: lastStreaming ? 'auto' : 'smooth',
      block: 'end',
    })
  }, [tailSignal, lastStreaming])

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

  const [sending, setSending] = useState(false)

  const handleComposerSend = async (
    text: string,
    mentions: string[],
    defaultId?: string,
    images?: string[],
  ): Promise<boolean> => {
    stickToBottomRef.current = true
    setSending(true)
    try {
      return await onSend(text, mentions, defaultId, images)
    } finally {
      setSending(false)
    }
  }

  const { visibleMessages, taskByTrace } = useMemo(() => {
    const botTraces = new Set<string>()
    const tasks = new Map<string, string>()
    for (const msg of roomMessages) {
      if (isBotMessage(msg)) {
        if (msg.trace_id) botTraces.add(msg.trace_id)
      } else if (msg.trace_id && msg.text.trim()) {
        if (!tasks.has(msg.trace_id)) {
          tasks.set(msg.trace_id, stripLeadingMentions(msg.text))
        }
      }
    }
    const visible = roomMessages.filter((msg) => {
      if (!isBotMessage(msg) && msg.trace_id && botTraces.has(msg.trace_id)) {
        return false
      }
      return true
    })
    return { visibleMessages: visible, taskByTrace: tasks }
  }, [roomMessages])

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

      <div className={css.roomFeed} ref={feedRef} onScroll={handleFeedScroll}>
        {visibleMessages.length === 0 ? (
          <div className={css.roomEmpty}>
            <h2 className={css.roomEmptyTitle}># {t('bot.room.title')}</h2>
            <p className={css.hint}>{t('bot.room.empty')}</p>
          </div>
        ) : (
          <ul className={css.msgList}>
            {visibleMessages.map((msg) => (
              <RoomMessageItem
                key={String(msg.id)}
                msg={msg}
                taskText={msg.trace_id ? taskByTrace.get(msg.trace_id) : undefined}
                bots={bots}
                onOpenTranscript={onOpenTranscript}
              />
            ))}
          </ul>
        )}
        <div ref={feedEndRef} />
      </div>

      <div className={css.composerWrap}>
        <BotComposer
          bots={bots}
          enabledBots={enabledBots}
          defaultBotId={resolvedDefaultBot}
          onDefaultBotChange={setDefaultBotId}
          draft={draft}
          onDraftChange={setDraft}
          onSend={handleComposerSend}
          isExternal={isExternal}
          sending={sending}
        />
      </div>
    </div>
  )
}

function cardStatusDot(
  msg: BotRoomMessage,
): 'running' | 'ok' | 'error' | 'warning' | 'idle' {
  if (msg.streaming) return 'running'
  const raw =
    msg.card && typeof msg.card.status_badge === 'string'
      ? msg.card.status_badge.toLowerCase()
      : ''
  if (raw === 'error' || raw === 'failed') return 'error'
  if (raw === 'aborted' || raw === 'awaiting_approval') return 'warning'
  if (raw === 'running' || raw === 'streaming') return 'running'
  if (raw === 'done' || raw === 'completed' || raw === 'ok') return 'ok'
  return msg.source === 'bot' ? 'idle' : 'ok'
}

function RoomMessageItem({
  msg,
  taskText,
  bots,
  onOpenTranscript,
}: {
  msg: BotRoomMessage
  taskText?: string
  bots: BotSummary[]
  onOpenTranscript(sessionKey: string): void
}): JSX.Element {
  const t = useT()
  const [expanded, setExpanded] = useState(false)
  const badge = sourceBadge(msg.source, t)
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
  const dotState = cardStatusDot(msg)
  const statusBadge =
    msg.card && typeof msg.card.status_badge === 'string' ? msg.card.status_badge : ''
  const isError = dotState === 'error'
  const isBotCard = isBotMessage(msg)
  const cardClickable = Boolean(sessionKey && isBotCard)
  const resultText = msg.text.trim()
  const isLongResult =
    isBotCard &&
    !msg.streaming &&
    (resultText.length > 480 || resultText.split('\n').length > 9)
  const mdLabels = useMemo(
    () => ({ copy: t('chat.copy'), copied: t('chat.copied') }),
    [t],
  )
  const markdownHtml = useMarkdown(isBotCard ? resultText : '', mdLabels)

  const handleMarkdownClick = (event: MouseEvent<HTMLDivElement>): void => {
    const target = event.target
    if (!(target instanceof HTMLElement)) return
    const anchor = target.closest<HTMLAnchorElement>('a[href]')
    if (anchor !== null) {
      const href = anchor.getAttribute('href')
      const action = externalLinkAction(href)
      if (action !== null) {
        event.preventDefault()
        if (action === 'browser' && href !== null) {
          void openExternal(href).catch(() => {})
        }
        return
      }
    }
    const button = target.closest<HTMLElement>('[data-copy-code]')
    if (button === null) return
    const code = button.closest('.md-code-block')?.querySelector('code')
    if (code === null || code === undefined) return
    void copyText(code.textContent ?? '').then((ok) => {
      if (!ok) return
      button.dataset.copied = 'true'
      window.setTimeout(() => {
        delete button.dataset.copied
      }, 1500)
    })
  }

  const headerContent = (
    <>
      {isBotCard && <StateDot state={dotState} size={7} />}
      <span className={css.msgSender}>{botName}</span>
      {badge && (
        <span className={css.sourceBadge} data-tone={badge.tone}>
          {badge.label}
        </span>
      )}
      {msg.streaming ? (
        <TextShimmer className={css.streamingTag}>{t('bot.room.streaming')}</TextShimmer>
      ) : (
        isBotCard &&
        statusBadge && (
          <span className={css.msgStatusTag} data-tone={dotState}>
            {statusBadge}
          </span>
        )
      )}
      {time && <span className={css.msgTime}>{time}</span>}
      {sessionKey && (
        <span className={css.msgOpenHint}>
          <PanelRightIcon size={12} />
          <span>{t('bot.room.viewTranscript')}</span>
        </span>
      )}
    </>
  )

  return (
    <li
      className={css.msgItem}
      data-source={msg.source}
      data-status={dotState}
    >
      {cardClickable ? (
        <button
          type="button"
          className={css.msgHeadBtn}
          onClick={() => onOpenTranscript(sessionKey!)}
        >
          {headerContent}
        </button>
      ) : (
        <div className={css.msgHead}>{headerContent}</div>
      )}

      {isBotCard && taskText && (
        <div className={css.taskRow}>
          <span className={css.taskLabel}>{t('bot.room.taskLabel')}</span>
          <span className={css.taskText}>{taskText}</span>
        </div>
      )}

      {isBotCard ? (
        <div className={css.resultSection}>
          {resultText ? (
            <>
              <div
                className={clsx(
                  css.msgMarkdown,
                  chatCss.markdown,
                  isLongResult && !expanded && css.resultCollapsed,
                )}
                data-error={isError ? 'true' : undefined}
                data-selectable
                onClick={handleMarkdownClick}
                dangerouslySetInnerHTML={{ __html: markdownHtml }}
              />
              {isLongResult && (
                <button
                  type="button"
                  className={css.resultToggleBtn}
                  onClick={() => setExpanded((prev) => !prev)}
                >
                  {expanded ? t('bot.room.collapseResult') : t('bot.room.expandResult')}
                </button>
              )}
            </>
          ) : msg.streaming ? (
            <TextShimmer className={css.resultRunning}>{t('bot.room.runningHint')}</TextShimmer>
          ) : null}
        </div>
      ) : (
        resultText && (
          <div className={css.msgText} data-error={isError ? 'true' : undefined}>
            {resultText}
          </div>
        )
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

  const dotState: 'running' | 'ok' | 'error' | 'warning' =
    raw === 'completed' || raw === 'done' || raw === 'ok'
      ? 'ok'
      : raw === 'failed' || raw === 'error'
        ? 'error'
        : raw === 'blocked' || raw === 'denied'
          ? 'warning'
          : 'running'
  const isRunning = dotState === 'running'

  const inner = (
    <>
      <BotIcon size={13} />
      <StateDot state={dotState} size={7} />
      <span className={css.delegationTitle}>
        {isRunning ? (
          <TextShimmer>{t('bot.room.delegation.label', { target: targetName })}</TextShimmer>
        ) : (
          t('bot.room.delegation.label', { target: targetName })
        )}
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
        <span className={css.msgOpenHint}>
          <PanelRightIcon size={12} />
          <span>{t('bot.room.viewTranscript')}</span>
        </span>
      )}
      {delegation.error && <span className={css.delegationErr}>{delegation.error}</span>}
    </>
  )

  return delegation.session_key ? (
    <button
      type="button"
      className={css.delegationCardBtn}
      data-status={raw}
      onClick={() => onOpenTranscript(delegation.session_key!)}
    >
      {inner}
    </button>
  ) : (
    <div className={css.delegationCard} data-status={raw}>
      {inner}
    </div>
  )
}
