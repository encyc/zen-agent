/** The panel beside the rail: whatever the open destination has to show. The
 * rail names the place — sessions, Automations, Bot — and this column is that
 * place's list: its name and one action in the head, a filter that narrows the
 * list in place, the list itself, and a status line at the foot. Top window
 * controls live in the topbar above; the keys that are the same in every
 * destination (notifications, theme, settings) are on the rail; the work the
 * list chooses lives in the page to the right. */

import { useState, type ComponentType, type ReactNode } from 'react'
import { useAppStore } from '../state/appStore'
import { useSettingsStore } from '../state/stores'
import { showConversation } from '../state/viewNav'
import { useAutomationsStore, taskStatus } from '../state/automationsStore.ts'
import { useBotStore } from '../state/botStore.ts'
import { useT } from '../i18n/locale'
import { StateDot, Tooltip } from './primitives'
import { PlusIcon, RefreshIcon } from './icons'
import { SidebarCoding } from './SidebarCoding'
import { SidebarAutomations } from './SidebarAutomations'
import { SidebarBots } from './SidebarBots'
import { PanelHead, PanelFilter } from './PanelParts'
import { panelDestination, type PanelDestination } from './panelDestination'
import { botRosterState } from './bot/botViewHelpers.ts'
import { useShellConfig } from '../shell/index.ts'
import { useActivityStore } from '../state/sessionActivity.ts'
import css from './Sidebar.module.css'

export function Sidebar() {
  const config = useShellConfig()
  const view = useSettingsStore((state) => state.view)
  const SidebarBody = config.slots?.sidebarBody
  const SidebarFooter = config.slots?.sidebarFooter
  // The destination's list is the default one. A shell that brings its own
  // body owns the column in every view.
  const destination = SidebarBody === undefined ? panelDestination(view) : 'chat'

  return (
    <div className={css.root} data-shell-sidebar data-sidebar-destination={destination}>
      {destination === 'automations' ? (
        <SidebarAutomations />
      ) : destination === 'bot' ? (
        <SidebarBots />
      ) : (
        <SidebarSessions SidebarBody={SidebarBody} />
      )}
      {SidebarFooter !== undefined && <SidebarFooter />}
      <Footer destination={destination} />
    </div>
  )
}

function SidebarSessions({
  SidebarBody,
}: {
  SidebarBody: ComponentType<{ defaultBody: ReactNode }> | undefined
}) {
  const t = useT()
  const config = useShellConfig()
  const showNewChat = config.features?.newChatButton !== false
  const newSession = useAppStore((state) => state.newSession)
  const [query, setQuery] = useState('')

  return (
    <>
      <PanelHead
        title={t('sidebar.sessions')}
        // The tip opens below the key, like the topbar's own: above it is the
        // topbar row, and the panel clips what tries to reach into it.
        action={
          showNewChat && (
            <Tooltip label={`${t('sidebar.new')} ⌘N`} side="bottom" align="end">
              <button
                type="button"
                className={css.create}
                data-sidebar-new
                aria-label={t('sidebar.new')}
                onClick={() => {
                  showConversation()
                  void newSession()
                }}
              >
                <PlusIcon size={14} />
              </button>
            </Tooltip>
          )
        }
      />
      {SidebarBody === undefined && (
        <PanelFilter
          value={query}
          onChange={setQuery}
          label={t('sidebar.search')}
          clearLabel={t('sidebar.clearSearch')}
        />
      )}
      {SidebarBody === undefined ? (
        <SidebarCoding query={query} />
      ) : (
        <SidebarBody defaultBody={<SidebarCoding query="" />} />
      )}
    </>
  )
}

/* Each list counts what is still going on its own terms. The count says how
 * many when the list has scrolled past them; the rows say which. None of
 * these carries a row's marker — a spec counts those. */

function SessionsStatus() {
  const t = useT()
  const running = useActivityStore((state) => Object.keys(state.running).length)
  return (
    <span className={css.footerStatus} data-sidebar-running={running > 0 ? running : undefined}>
      {running > 0 && (
        <>
          <StateDot state="running" size={6} />
          {t('sidebar.runningCount', { count: running })}
        </>
      )}
    </span>
  )
}

function AutomationsStatus() {
  const t = useT()
  const tasks = useAutomationsStore((state) => state.tasks)
  const requested = useAutomationsStore((state) => state.requested)
  const schedulerActive = useAutomationsStore((state) => state.schedulerActive)
  let live = 0
  for (const task of tasks) {
    const status = taskStatus(task, requested[task.id])
    if (status === 'running' || status === 'queued') live += 1
  }
  return (
    <span className={css.footerStatus}>
      {/* A scheduler in another window is the one fact that turns every verb
          in the list into a no-op, so it outranks the count. */}
      {!schedulerActive ? (
        <>
          <StateDot state="warning" size={6} />
          {t('sidebar.schedulerElsewhere')}
        </>
      ) : live > 0 ? (
        <>
          <StateDot state="running" size={6} />
          {t('sidebar.runningCount', { count: live })}
        </>
      ) : null}
    </span>
  )
}

function BotsStatus() {
  const t = useT()
  const bots = useBotStore((state) => state.bots)
  const tickets = useBotStore((state) => state.tickets)
  const pending = tickets.filter((ticket) => ticket.state === 'pending')
  const pendingBotIds = new Set(pending.map((ticket) => ticket.bot_id))
  const running = bots.filter((bot) => botRosterState(bot, pendingBotIds) === 'running').length
  return (
    <span
      className={css.footerStatus}
      data-sidebar-pending={pending.length > 0 ? pending.length : undefined}
    >
      {/* Approvals first: they wait on the user, and a running round does
          not. */}
      {pending.length > 0 ? (
        <>
          <StateDot state="warning" size={6} />
          {t('sidebar.pendingCount', { count: pending.length })}
        </>
      ) : running > 0 ? (
        <>
          <StateDot state="running" size={6} />
          {t('sidebar.runningCount', { count: running })}
        </>
      ) : null}
    </span>
  )
}

function Footer({ destination }: { destination: PanelDestination }) {
  const t = useT()
  const refresh = useAutomationsStore((state) => state.refresh)

  return (
    <div className={css.footer} data-sidebar-footer>
      {destination === 'chat' ? (
        <SessionsStatus />
      ) : destination === 'automations' ? (
        <AutomationsStatus />
      ) : (
        <BotsStatus />
      )}
      {/* The board kept a refresh verb in its header; here it sits beside the
          status it re-reads. The keys that are true in every destination —
          the bell, the theme cycle, settings — are the rail's, not one
          panel's. */}
      {destination === 'automations' && (
        <Tooltip label={t('automations.refresh')} align="end">
          <button
            type="button"
            className={css.footerButton}
            data-automations-refresh
            aria-label={t('automations.refresh')}
            onClick={() => void refresh()}
          >
            <RefreshIcon size={14} />
          </button>
        </Tooltip>
      )}
    </div>
  )
}
