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
import { BotIcon, ChevronDownIcon, ChevronRightIcon, PanelRightIcon } from '../icons.tsx'
import { StateDot, TextShimmer } from '../primitives.tsx'
import { BotComposer } from './BotComposer.tsx'
import {
  RAIL_SPAN_SEC,
  botTriggersToRailEntries,
  extractToolItems,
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
  const dotState = cardStatusDot(msg)
  const statusBadge =
    msg.card && typeof msg.card.status_badge === 'string' ? msg.card.status_badge : ''
  const isError = dotState === 'error'
  const isBotCard = msg.source === 'bot' || Boolean(msg.bot_id)
  const activeTool = msg.streaming && tools.length > 0 ? tools[tools.length - 1] : undefined
  const cardClickable = Boolean(sessionKey && isBotCard)
  const mdLabels = useMemo(
    () => ({ copy: t('chat.copy'), copied: t('chat.copied') }),
    [t],
  )
  const markdownHtml = useMarkdown(isBotCard ? msg.text : '', mdLabels)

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
        <TextShimmer className={css.streamingTag}>
          {activeTool ? activeTool : t('bot.room.streaming')}
        </TextShimmer>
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

      {msg.text &&
        (isBotCard ? (
          <div
            className={clsx(css.msgMarkdown, chatCss.markdown)}
            data-error={isError ? 'true' : undefined}
            data-selectable
            onClick={handleMarkdownClick}
            dangerouslySetInnerHTML={{ __html: markdownHtml }}
          />
        ) : (
          <div className={css.msgText} data-error={isError ? 'true' : undefined}>
            {msg.text}
          </div>
        ))}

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
