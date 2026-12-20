/** Right-hand inspector drawer for a single Bot approval ticket: tool name,
 * risk badge, arguments preview, countdown, source badge, and decision actions. */

import { useEffect, useState } from 'react'
import { useT } from '../../i18n/locale.ts'
import {
  useBotStore,
  type BotApprovalTicket,
  type BotDecision,
} from '../../state/botStore.ts'
import {
  approvalDrawerState,
  approvalMinutesLeft,
  approvalRiskKey,
  approvalSourceLabel,
} from './botDrawerHelpers.ts'
import css from './BotPage.module.css'

export interface BotApprovalDrawerProps {
  ticketId: string
  tickets: BotApprovalTicket[]
  busyTicket: string | null
  busyAction: string | null
}

function sourceTone(source: string): 'feishu' | 'dingtalk' | 'cron' | 'default' {
  if (source === 'feishu' || source === 'dingtalk') return source
  if (source === 'cron' || source === 'trigger') return 'cron'
  return 'default'
}

export function BotApprovalDrawer({
  ticketId,
  tickets,
  busyTicket,
  busyAction,
}: BotApprovalDrawerProps): JSX.Element {
  const t = useT()
  const [nowMs, setNowMs] = useState(() => Date.now())

  useEffect(() => {
    const timer = window.setInterval(() => setNowMs(Date.now()), 30_000)
    return () => window.clearInterval(timer)
  }, [])

  const ticket = tickets.find((entry) => entry.ticket_id === ticketId)
  const viewState = approvalDrawerState(ticket, busyTicket, busyAction)

  if (!ticket || !viewState.found) {
    return <p className={css.empty}>{t('bot.approval.notFound')}</p>
  }

  const risk = approvalRiskKey(ticket.risk_level)
  const source = approvalSourceLabel(ticket)
  const left = approvalMinutesLeft(ticket.expires_at, nowMs)

  const decide = (decision: BotDecision): void => {
    if (!viewState.canDecide) return
    void useBotStore.getState().decideTicket(ticket.ticket_id, decision)
  }

  return (
    <div className={css.drawerStack} data-approval-state={ticket.state}>
      <div className={css.drawerCard}>
        <div className={css.drawerRowLine}>
          <span className={css.drawerTool}>{ticket.tool_name}</span>
          <span className={css.riskBadge} data-risk={risk}>
            {t(`bot.ticket.risk.${risk}`)}
          </span>
        </div>

        <div className={css.drawerMetaLine}>
          <span className={css.sourceBadge} data-tone={sourceTone(source)}>
            {t(`bot.room.source.${source}` as 'bot.room.source.desktop')}
          </span>
          <span className={css.meta}>{ticket.bot_id}</span>
          {viewState.pending && left !== null && (
            <span className={css.meta}>
              {left === 0 ? t('bot.ticket.expired') : t('bot.ticket.expires', { mins: left })}
            </span>
          )}
        </div>

        <div className={css.meta} style={{ wordBreak: 'break-all' }}>
          {ticket.session_key}
        </div>
      </div>

      <div className={css.fieldGroup}>
        <div className={css.fieldLabel}>{t('bot.approval.args')}</div>
        <pre className={css.argsPreview}>{ticket.args_preview || '{}'}</pre>
      </div>

      {viewState.pending ? (
        <div className={css.drawerActions}>
          <button
            type="button"
            className={css.primary}
            disabled={!viewState.canDecide}
            onClick={() => decide('allow')}
          >
            {t('bot.approval.allowOnce')}
          </button>
          <button
            type="button"
            className={css.secondary}
            disabled={!viewState.canDecide}
            onClick={() => decide('always')}
          >
            {t('bot.approval.allowSession')}
          </button>
          <button
            type="button"
            className={css.danger}
            disabled={!viewState.canDecide}
            onClick={() => decide('deny')}
          >
            {t('bot.approval.deny')}
          </button>
        </div>
      ) : (
        <div className={css.drawerResolved} role="status">
          <span>{t(`bot.ticket.state.${ticket.state}`)}</span>
          {ticket.decided_by !== undefined && ticket.decided_by !== null && (
            <span className={css.meta}>
              {t('bot.ticket.decidedBy', { who: ticket.decided_by })}
            </span>
          )}
        </div>
      )}
    </div>
  )
}
