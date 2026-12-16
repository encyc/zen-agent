/** The Bot page: local Bot Gateway status, its sessions (read-only), and the
 * pending approval queue. Read-only except deciding a ticket. */

import { useEffect, useMemo, useState } from 'react'
import { useT } from '../../i18n/locale.ts'
import { useSettingsStore } from '../../state/stores.ts'
import { showConversation } from '../../state/viewNav.ts'
import {
  useBotStore,
  type BotApprovalTicket,
  type BotDecision,
  type BotSessionSummary,
} from '../../state/botStore.ts'
import { ArrowLeftIcon, RefreshIcon } from '../icons.tsx'
import css from './BotPage.module.css'

const POLL_MS = 2000

function minutesLeft(iso: string | undefined): number | null {
  if (iso === undefined) return null
  const when = Date.parse(iso)
  if (Number.isNaN(when)) return null
  const ms = when - Date.now()
  if (ms <= 0) return 0
  return Math.ceil(ms / 60_000)
}

export function BotPage(): JSX.Element {
  const t = useT()
  const view = useSettingsStore((state) => state.view)
  const streaming = view === 'bot'
  const status = useBotStore((state) => state.status)
  const statusLoaded = useBotStore((state) => state.statusLoaded)
  const sessions = useBotStore((state) => state.sessions)
  const sessionsError = useBotStore((state) => state.sessionsError)
  const detail = useBotStore((state) => state.detail)
  const detailKey = useBotStore((state) => state.detailKey)
  const detailError = useBotStore((state) => state.detailError)
  const tickets = useBotStore((state) => state.tickets)
  const ticketsLoaded = useBotStore((state) => state.ticketsLoaded)
  const ticketsError = useBotStore((state) => state.ticketsError)
  const busyTicket = useBotStore((state) => state.busyTicket)
  const notice = useBotStore((state) => state.notice)
  const [ticketFilter, setTicketFilter] = useState<'pending' | 'all'>('pending')

  const running = status?.running === true

  useEffect(() => {
    void useBotStore.getState().refreshStatus(streaming)
    void useBotStore.getState().refreshSessions()
    void useBotStore.getState().refreshTickets(ticketFilter)
  }, [streaming, ticketFilter])

  useEffect(() => {
    const timer = window.setInterval(() => {
      void useBotStore.getState().refreshStatus(false)
      void useBotStore.getState().refreshSessions()
      void useBotStore.getState().refreshTickets(ticketFilter)
    }, POLL_MS)
    return () => window.clearInterval(timer)
  }, [ticketFilter])

  return (
    <div className={css.page}>
      <div className={css.head}>
        <button type="button" className={css.back} onClick={() => showConversation()}>
          <ArrowLeftIcon size={14} />
          <span>{t('bot.back')}</span>
        </button>
        <div>
          <h1 className={css.title}>{t('bot.title')}</h1>
          <p className={css.subtitle}>{t('bot.subtitle')}</p>
        </div>
        <button
          type="button"
          className={css.refresh}
          onClick={() => {
            void useBotStore.getState().refreshStatus(false)
            void useBotStore.getState().refreshSessions()
            void useBotStore.getState().refreshTickets(ticketFilter)
          }}
        >
          <RefreshIcon size={14} />
          <span>{t('bot.refresh')}</span>
        </button>
      </div>

      <section className={css.card}>
        <div className={css.cardHead}>
          <h2 className={css.cardTitle}>{t('bot.section.status')}</h2>
          <span className={`${css.pill} ${running ? css.pillOk : css.pillOff}`}>
            {running ? t('bot.status.running') : t('bot.status.offline')}
          </span>
        </div>
        {statusLoaded && !running && <p className={css.hint}>{t('bot.status.hint')}</p>}
      </section>

      <section className={css.card}>
        <div className={css.cardHead}>
          <h2 className={css.cardTitle}>{t('bot.section.approvals')}</h2>
          <div className={css.tabs}>
            {(['pending', 'all'] as const).map((key) => (
              <button
                key={key}
                type="button"
                className={ticketFilter === key ? css.tabActive : css.tab}
                onClick={() => setTicketFilter(key)}
              >
                {t(key === 'pending' ? 'bot.approvals.filter.pending' : 'bot.approvals.filter.all')}
              </button>
            ))}
          </div>
        </div>
        {notice !== null && <p className={css.error}>{notice}</p>}
        {ticketsError !== null && (
          <p className={css.error}>{t('bot.tickets.error', { message: ticketsError })}</p>
        )}
        {ticketsLoaded && tickets.length === 0 && ticketsError === null && (
          <p className={css.empty}>{t('bot.tickets.empty')}</p>
        )}
        <ul className={css.list}>
          {tickets.map((ticket) => (
            <TicketRow key={ticket.ticket_id} ticket={ticket} busy={busyTicket === ticket.ticket_id} />
          ))}
        </ul>
      </section>

      <section className={css.card}>
        <div className={css.cardHead}>
          <h2 className={css.cardTitle}>{t('bot.section.sessions')}</h2>
        </div>
        {sessionsError !== null && (
          <p className={css.error}>{t('bot.sessions.error', { message: sessionsError })}</p>
        )}
        {detailKey !== null ? (
          <SessionDetail
            sessionKey={detailKey}
            detail={detail}
            error={detailError}
            onClose={() => useBotStore.getState().closeSession()}
          />
        ) : sessions.length === 0 ? (
          <p className={css.empty}>{t('bot.sessions.empty')}</p>
        ) : (
          <ul className={css.list}>
            {sessions.map((session) => (
              <SessionRow key={session.session_key} session={session} />
            ))}
          </ul>
        )}
      </section>
    </div>
  )
}

function TicketRow({ ticket, busy }: { ticket: BotApprovalTicket; busy: boolean }): JSX.Element {
  const t = useT()
  const pending = ticket.state === 'pending'
  const left = minutesLeft(ticket.expires_at)

  const decide = (decision: BotDecision): void => {
    void useBotStore
      .getState()
      .decide(ticket.ticket_id, decision)
      .then((ok) => {
        if (ok) void useBotStore.getState().refreshTickets('pending')
      })
  }

  return (
    <li className={css.ticket}>
      <div className={css.ticketHead}>
        <span className={css.tool}>{ticket.tool_name}</span>
        <span className={css.risk} data-risk={ticket.risk_level}>
          {t(`bot.ticket.risk.${riskKey(ticket.risk_level)}`)}
        </span>
        <span className={css.meta}>
          {ticket.bot_id} · {ticket.session_key}
        </span>
        {left !== null && pending && (
          <span className={css.metaRight}>
            {left === 0 ? t('bot.ticket.expired') : t('bot.ticket.expires', { mins: left })}
          </span>
        )}
      </div>
      <pre className={css.args}>{ticket.args_preview}</pre>
      <div className={css.ticketFoot}>
        {pending ? (
          <>
            <button
              type="button"
              className={css.primary}
              disabled={busy}
              onClick={() => decide('allow')}
            >
              {t('bot.ticket.allow')}
            </button>
            <button type="button" className={css.secondary} disabled={busy} onClick={() => decide('always')}>
              {t('bot.ticket.always')}
            </button>
            <button type="button" className={css.danger} disabled={busy} onClick={() => decide('deny')}>
              {t('bot.ticket.deny')}
            </button>
          </>
        ) : (
          <span className={css.meta}>
            {t(`bot.ticket.state.${ticket.state}`)}
            {ticket.decided_by !== undefined && ticket.decided_by !== null && (
              <> · {t('bot.ticket.decidedBy', { who: ticket.decided_by })}</>
            )}
          </span>
        )}
      </div>
    </li>
  )
}

function riskKey(risk: string): 'low' | 'medium' | 'high' {
  if (risk === 'high') return 'high'
  if (risk === 'medium') return 'medium'
  return 'low'
}

function SessionRow({ session }: { session: BotSessionSummary }): JSX.Element {
  const sessionKey = session.session_key
  return (
    <li className={css.session}>
      <button
        type="button"
        className={css.sessionButton}
        onClick={() => void useBotStore.getState().openSession(sessionKey)}
      >
        <span className={css.sessionId}>{session.chat_id !== '' ? session.chat_id : sessionKey}</span>
        <span className={css.meta}>
          {session.bot_id} · {session.channel_id} · {session.updated_at}
        </span>
      </button>
    </li>
  )
}

function SessionDetail({
  sessionKey,
  detail,
  error,
  onClose,
}: {
  sessionKey: string
  detail: ReturnType<typeof useBotStore.getState>['detail']
  error: string | null
  onClose(): void
}): JSX.Element {
  const t = useT()
  const rows = useMemo(() => detail?.transcript ?? [], [detail])
  return (
    <div className={css.detail}>
      <div className={css.detailHead}>
        <button type="button" className={css.secondary} onClick={onClose}>
          {t('bot.session.back')}
        </button>
        <span className={css.meta}>{sessionKey}</span>
        <span className={css.readonly}>{t('bot.session.readonly')}</span>
      </div>
      {error !== null && <p className={css.error}>{t('bot.session.error', { message: error })}</p>}
      {detail !== null && rows.length === 0 && <p className={css.empty}>{t('bot.session.empty')}</p>}
      <ol className={css.transcript}>
        {rows.map((row, index) => {
          const text = typeof row.text === 'string' ? row.text : JSON.stringify(row)
          return (
            <li key={index} className={css.message} data-kind={row.kind}>
              <span className={css.messageKind}>{row.kind}</span>
              <span className={css.messageText}>{text}</span>
            </li>
          )
        })}
      </ol>
    </div>
  )
}
