/** Left rail for the Bot Command Center: pinned pending approvals (collapsed
 * when 0), # Collaboration Room entry, and the live team roster. */

import { useState } from 'react'
import { useT } from '../../i18n/locale.ts'
import type {
  BotApprovalTicket,
  BotSelectedView,
  BotSummary,
  BotTriggerSummary,
} from '../../state/botStore.ts'
import { ChatIcon, ChevronDownIcon, ChevronRightIcon, WarningIcon } from '../icons.tsx'
import { parseTriggerTimeMs, triggerNextRunRaw } from './botViewHelpers.ts'
import css from './BotPage.module.css'

export interface BotRosterProps {
  bots: BotSummary[]
  tickets: BotApprovalTicket[]
  triggers: BotTriggerSummary[]
  selectedView: BotSelectedView
  onSelectView(view: BotSelectedView): void
  onOpenTicket(ticketId: string): void
}

type RosterState = 'running' | 'waiting_approval' | 'error' | 'disabled' | 'idle'

function botRosterState(bot: BotSummary, pendingBotIds: Set<string>): RosterState {
  if (bot.enabled === false) return 'disabled'
  if (pendingBotIds.has(bot.id)) return 'waiting_approval'
  const raw = (bot.runtime_state ?? '').toLowerCase()
  if (raw === 'waiting_approval') return 'waiting_approval'
  if (raw === 'running' || raw === 'busy' || raw === 'thinking') return 'running'
  if (raw === 'error' || raw === 'failed') return 'error'
  return 'idle'
}

function nextRunLabel(botId: string, triggers: BotTriggerSummary[]): string | null {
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

export function BotRoster({
  bots,
  tickets,
  triggers,
  selectedView,
  onSelectView,
  onOpenTicket,
}: BotRosterProps): JSX.Element {
  const t = useT()
  const pendingTickets = tickets.filter((tk) => tk.state === 'pending')
  const pendingBotIds = new Set(pendingTickets.map((tk) => tk.bot_id))
  const [approvalsOpen, setApprovalsOpen] = useState(true)

  const selectedBotId = typeof selectedView === 'object' ? selectedView.botId : null

  return (
    <aside className={css.roster}>
      {pendingTickets.length > 0 && (
        <section className={css.attentionBox}>
          <button
            type="button"
            className={css.attentionHead}
            onClick={() => setApprovalsOpen((prev) => !prev)}
            aria-expanded={approvalsOpen}
          >
            <WarningIcon size={13} />
            <span className={css.attentionTitle}>
              {t('bot.roster.attention', { n: pendingTickets.length })}
            </span>
            <span className={css.attentionChevron}>
              {approvalsOpen ? <ChevronDownIcon size={12} /> : <ChevronRightIcon size={12} />}
            </span>
          </button>
          {approvalsOpen && (
            <ul className={css.attentionList}>
              {pendingTickets.map((ticket) => (
                <li key={ticket.ticket_id}>
                  <button
                    type="button"
                    className={css.attentionItem}
                    onClick={() => onOpenTicket(ticket.ticket_id)}
                  >
                    <span className={css.attentionTool}>{ticket.tool_name}</span>
                    <span className={css.attentionMeta}>
                      {ticket.bot_id}
                      {' · '}
                      {t(
                        ticket.risk_level === 'high'
                          ? 'bot.ticket.risk.high'
                          : ticket.risk_level === 'medium'
                            ? 'bot.ticket.risk.medium'
                            : 'bot.ticket.risk.low',
                      )}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      <nav className={css.rosterNav} aria-label={t('bot.topbar.title')}>
        <button
          type="button"
          className={selectedView === 'room' ? css.rosterItemActive : css.rosterItem}
          onClick={() => onSelectView('room')}
        >
          <ChatIcon size={13} />
          <span className={css.rosterItemLabel}># {t('bot.roster.room')}</span>
        </button>

        <div className={css.rosterSectionHead}>
          {t('bot.roster.team', { n: bots.length })}
        </div>

        {bots.length === 0 ? (
          <p className={css.rosterEmpty}>{t('bot.roster.empty')}</p>
        ) : (
          <ul className={css.rosterList}>
            {bots.map((bot) => {
              const state = botRosterState(bot, pendingBotIds)
              const active = selectedBotId === bot.id
              const nextTime = nextRunLabel(bot.id, triggers)
              const stateText = t(`bot.roster.state.${state}`)
              const tooltipParts = [bot.name || bot.id, stateText]
              if (nextTime) tooltipParts.push(t('bot.roster.nextRun', { time: nextTime }))
              if (bot.last_error) tooltipParts.push(bot.last_error)
              return (
                <li key={bot.id}>
                  <button
                    type="button"
                    className={active ? css.rosterItemActive : css.rosterItem}
                    onClick={() => onSelectView({ botId: bot.id })}
                    title={tooltipParts.join(' · ')}
                  >
                    <span className={css.rosterDot} data-state={state} aria-hidden />
                    <span className={css.rosterName}>{bot.name || bot.id}</span>
                    {nextTime && <span className={css.rosterMeta}>{nextTime}</span>}
                  </button>
                </li>
              )
            })}
          </ul>
        )}
      </nav>
    </aside>
  )
}
