/** The Bot destination's list: what needs a person first — the approvals
 * waiting on them — then the room, then the team. The page beside it does
 * the work; this column only chooses what it shows. A bot's state is one dot,
 * and a dot waiting on a person outranks a dot that is merely busy. */

import { useMemo, useState } from 'react'
import { useT } from '../i18n/locale'
import { useBotStore } from '../state/botStore.ts'
import { botRosterState, nextRunLabel, type BotRosterState } from './bot/botViewHelpers.ts'
import { StateDot, Tooltip } from './primitives'
import { ChevronDownIcon, PlusIcon } from './icons'
import { PanelFilter, PanelHead } from './PanelParts'
import css from './Sidebar.module.css'

/** The light a roster state paints with. A switched-off bot keeps the plain
 * ring: a grey light would read as idle, which is a different thing. */
const DOT: Record<BotRosterState, 'running' | 'warning' | 'error' | 'idle'> = {
  running: 'running',
  waiting_approval: 'warning',
  error: 'error',
  disabled: 'idle',
  idle: 'idle',
}

const includes = (haystack: string | undefined, needle: string): boolean =>
  needle === '' || (haystack ?? '').toLowerCase().includes(needle)

export function SidebarBots() {
  const t = useT()
  const bots = useBotStore((state) => state.bots)
  const tickets = useBotStore((state) => state.tickets)
  const triggers = useBotStore((state) => state.triggers)
  const selectedView = useBotStore((state) => state.selectedView)
  const [query, setQuery] = useState('')
  const [approvalsOpen, setApprovalsOpen] = useState(true)
  const needle = query.trim().toLowerCase()
  const filtering = needle !== ''

  const pending = useMemo(() => tickets.filter((ticket) => ticket.state === 'pending'), [tickets])
  const pendingBotIds = useMemo(() => new Set(pending.map((ticket) => ticket.bot_id)), [pending])
  const shownTickets = filtering
    ? pending.filter(
        (ticket) => includes(ticket.tool_name, needle) || includes(ticket.bot_id, needle),
      )
    : pending
  const shownBots = filtering
    ? bots.filter(
        (bot) => includes(bot.name, needle) || includes(bot.id, needle) || includes(bot.description, needle),
      )
    : bots
  const roomLabel = t('bot.roster.room')
  const roomShown = includes(roomLabel, needle)
  const selectedBotId = typeof selectedView === 'object' ? selectedView.botId : null

  return (
    <>
      <PanelHead
        title={t('panel.bot.title')}
        action={
          <Tooltip label={t('bot.drawer.editor.create')} side="bottom" align="end">
            <button
              type="button"
              className={css.create}
              data-bot-create
              aria-label={t('bot.drawer.editor.create')}
              onClick={() => useBotStore.getState().openDrawer({ kind: 'editor', botId: null })}
            >
              <PlusIcon size={14} />
            </button>
          </Tooltip>
        }
      />
      <PanelFilter
        value={query}
        onChange={setQuery}
        label={t('sidebar.searchBots')}
        clearLabel={t('sidebar.clearSearch')}
        inputData={{ 'data-bot-search': '' }}
      />
      <div className={css.body} data-bot-list>
        {shownTickets.length > 0 && (
          <section data-bot-approvals={shownTickets.length}>
            <div className={css.sectionHead}>
              <button
                type="button"
                className={css.sectionToggle}
                aria-expanded={approvalsOpen || filtering}
                aria-label={t('bot.roster.attention', { n: shownTickets.length })}
                onClick={() => setApprovalsOpen((open) => !open)}
              >
                <ChevronDownIcon
                  size={12}
                  className={css.sectionChevron}
                  data-collapsed={!approvalsOpen && !filtering ? true : undefined}
                />
                <span className={css.sectionLabel}>
                  {t('bot.roster.attention', { n: shownTickets.length })}
                </span>
              </button>
            </div>
            {/* A filter forces the section open: a match nobody can see is
                the same as no match. */}
            {(approvalsOpen || filtering) &&
              shownTickets.map((ticket) => (
                <button
                  key={ticket.ticket_id}
                  type="button"
                  className={css.row}
                  data-bot-approval={ticket.ticket_id}
                  onClick={() =>
                    useBotStore.getState().openDrawer({ kind: 'approval', ticketId: ticket.ticket_id })
                  }
                >
                  <StateDot state="warning" size={7} />
                  <span className={css.rowText}>
                    <span className={css.rowTitle}>{ticket.tool_name}</span>
                  </span>
                  <span className={css.rowTime}>
                    {t(
                      ticket.risk_level === 'high'
                        ? 'bot.ticket.risk.high'
                        : ticket.risk_level === 'medium'
                          ? 'bot.ticket.risk.medium'
                          : 'bot.ticket.risk.low',
                    )}
                  </span>
                </button>
              ))}
          </section>
        )}

        {roomShown && (
          <button
            type="button"
            className={css.row}
            data-bot-room
            data-current={selectedView === 'room' || undefined}
            onClick={() => useBotStore.getState().selectView('room')}
          >
            <span className={css.rowText}>
              <span className={css.rowTitle}>{`# ${roomLabel}`}</span>
            </span>
          </button>
        )}

        {(shownBots.length > 0 || !filtering) && (
          <div className={css.sectionHead} data-rule>
            <span className={css.sectionLabel}>{t('bot.roster.team', { n: shownBots.length })}</span>
            <span className={css.sectionRule} aria-hidden />
          </div>
        )}

        {shownBots.map((bot) => {
          const state = botRosterState(bot, pendingBotIds)
          const nextTime = nextRunLabel(bot.id, triggers)
          // The row is one line; everything it left out is its tooltip.
          const tooltipParts = [bot.name || bot.id, t(`bot.roster.state.${state}`)]
          if (nextTime) tooltipParts.push(t('bot.roster.nextRun', { time: nextTime }))
          if (bot.last_error) tooltipParts.push(bot.last_error)
          return (
            <button
              key={bot.id}
              type="button"
              className={css.row}
              data-bot-row={bot.id}
              data-state={state}
              data-current={selectedBotId === bot.id || undefined}
              title={tooltipParts.join(' · ')}
              onClick={() => useBotStore.getState().selectView({ botId: bot.id })}
            >
              <StateDot state={DOT[state]} size={7} />
              <span className={css.rowText}>
                <span className={css.rowTitle}>{bot.name || bot.id}</span>
              </span>
              {nextTime && <span className={css.rowTime}>{nextTime}</span>}
            </button>
          )
        })}

        {shownBots.length === 0 && (
          <div className={css.listEmpty} data-bot-list-empty>
            {t(filtering ? 'sidebar.noMatchBots' : 'bot.roster.empty')}
          </div>
        )}
      </div>
    </>
  )
}
