/** Right-hand inspector drawer for a single Bot approval ticket: tool name,
 * risk badge, arguments preview, countdown, source badge, and decision actions. */

import { useCallback, useEffect, useMemo, useState } from 'react'
import { useT } from '../../i18n/locale.ts'
import {
  useBotStore,
  type BotApprovalTicket,
  type BotDecision,
} from '../../state/botStore.ts'
import { parseApprovalPreview } from '../approval/approvalPreview.ts'
import { DiffBlock } from '../rightbar/DiffBlock.tsx'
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
  const [showRaw, setShowRaw] = useState(false)

  useEffect(() => {
    const timer = window.setInterval(() => setNowMs(Date.now()), 30_000)
    return () => window.clearInterval(timer)
  }, [])

  useEffect(() => {
    setShowRaw(false)
  }, [ticketId])

  const ticket = tickets.find((entry) => entry.ticket_id === ticketId)
  const viewState = approvalDrawerState(ticket, busyTicket, busyAction)

  const preview = useMemo(
    () => (ticket ? parseApprovalPreview(ticket.tool_name, ticket.args_preview || '{}') : null),
    [ticket],
  )

  const decide = useCallback(
    (decision: BotDecision): void => {
      if (!ticket || !viewState.canDecide) return
      void useBotStore.getState().decideTicket(ticket.ticket_id, decision)
    },
    [ticket, viewState.canDecide],
  )

  useEffect(() => {
    if (!ticket || !viewState.canDecide) return
    const onKeyDown = (event: KeyboardEvent): void => {
      const target = event.target as Element | null
      if (target !== null && target.closest('input, textarea, select, [contenteditable]') !== null) {
        return
      }
      if (event.key === 'Enter') {
        if (target !== null && target.closest('button, a, [role="button"]') !== null) return
        event.preventDefault()
        decide('allow')
      } else if (event.key === 'Escape') {
        event.preventDefault()
        decide('deny')
      }
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [ticket, viewState.canDecide, decide])

  if (!ticket || !viewState.found || !preview) {
    return <p className={css.empty}>{t('bot.approval.notFound')}</p>
  }

  const risk = approvalRiskKey(ticket.risk_level)
  const source = approvalSourceLabel(ticket)
  const left = approvalMinutesLeft(ticket.expires_at, nowMs)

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
        <div className={css.drawerSectionHead}>
          <div className={css.fieldLabel}>{t('bot.approval.args')}</div>
          {preview.rawPretty !== null && (
            <button
              type="button"
              className={css.linkBtn}
              aria-expanded={showRaw}
              onClick={() => setShowRaw((value) => !value)}
            >
              {showRaw ? t('approval.hideArgs') : t('approval.showArgs')}
            </button>
          )}
        </div>
        <pre className={css.argsPreview}>{preview.summary}</pre>
        {preview.diff !== null && (
          <div className={css.approvalDiffWrap} data-approval-diff>
            <DiffBlock diff={preview.diff} wrap />
          </div>
        )}
        {preview.diffTruncated && (
          <div className={css.meta}>{t('approval.previewTruncated')}</div>
        )}
        {showRaw && preview.rawPretty !== null && (
          <pre className={css.argsPreview}>{preview.rawPretty}</pre>
        )}
      </div>

      {viewState.pending ? (
        <div className={css.fieldGroup}>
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
          <span className={css.meta}>{t('approval.hint')}</span>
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
