/** The Bot Command Center page: three-column layout (top status bar, left
 * roster & attention rail, center Collaboration Room / Bot detail view, and
 * right inspector drawer slot wired by Task 7). */

import { useEffect } from 'react'
import { useT, type MessageKey } from '../../i18n/locale.ts'
import {
  useBotStore,
  type BotWorkbenchDrawer,
} from '../../state/botStore.ts'
import { XIcon } from '../icons.tsx'
import { BotApprovalDrawer } from './BotApprovalDrawer.tsx'
import { BotDetailView } from './BotDetailView.tsx'
import { BotEditorDrawer } from './BotEditorDrawer.tsx'
import { BotImportDrawer } from './BotImportDrawer.tsx'
import { BotRoster } from './BotRoster.tsx'
import { BotRoomView } from './BotRoomView.tsx'
import { BotTopBar } from './BotTopBar.tsx'
import { BotTranscriptDrawer } from './BotTranscriptDrawer.tsx'
import { isExternalEngine } from './botViewHelpers.ts'
import css from './BotPage.module.css'

function drawerTitleKey(drawer: Exclude<BotWorkbenchDrawer, null>): MessageKey {
  switch (drawer.kind) {
    case 'approval':
      return 'bot.drawer.approval'
    case 'transcript':
      return 'bot.drawer.transcript'
    case 'editor':
      return drawer.botId ? 'bot.drawer.editor.edit' : 'bot.drawer.editor.create'
    case 'importer':
      return 'bot.drawer.importer'
  }
}

export function BotPage(): JSX.Element {
  const t = useT()
  const engineStatus = useBotStore((state) => state.engineStatus)
  const bots = useBotStore((state) => state.bots)
  const selectedView = useBotStore((state) => state.selectedView)
  const drawer = useBotStore((state) => state.drawer)
  const roomMessages = useBotStore((state) => state.roomMessages)
  const triggers = useBotStore((state) => state.triggers)
  const sessions = useBotStore((state) => state.sessions)
  const tickets = useBotStore((state) => state.tickets)
  const busyAction = useBotStore((state) => state.busyAction)
  const busyTicket = useBotStore((state) => state.busyTicket)
  const notice = useBotStore((state) => state.notice)

  useEffect(() => {
    void useBotStore.getState().bootstrap()
  }, [])

  const isExternal = isExternalEngine(engineStatus)

  const selectedBot =
    typeof selectedView === 'object'
      ? bots.find((b) => b.id === selectedView.botId)
      : undefined

  return (
    <div className={css.shell}>
      <BotTopBar
        engineStatus={engineStatus}
        bots={bots}
        busyAction={busyAction}
        onStart={() => void useBotStore.getState().startEngine()}
        onStop={() => void useBotStore.getState().stopEngine()}
        onImport={() => useBotStore.getState().openDrawer({ kind: 'importer' })}
        onCreate={() => useBotStore.getState().openDrawer({ kind: 'editor', botId: null })}
      />

      {notice !== null && (
        <div className={css.noticeBar} role="status">
          <span className={css.noticeText}>{notice}</span>
          <button
            type="button"
            className={css.iconBtn}
            onClick={() => useBotStore.getState().clearNotice()}
            aria-label={t('bot.drawer.close')}
          >
            <XIcon size={12} />
          </button>
        </div>
      )}

      <div className={css.body} data-has-drawer={drawer !== null || undefined}>
        <BotRoster
          bots={bots}
          tickets={tickets}
          triggers={triggers}
          selectedView={selectedView}
          onSelectView={(view) => useBotStore.getState().selectView(view)}
          onOpenTicket={(ticketId) =>
            useBotStore.getState().openDrawer({ kind: 'approval', ticketId })
          }
        />

        <main className={css.center}>
          {selectedView === 'room' ? (
            <BotRoomView
              bots={bots}
              roomMessages={roomMessages}
              triggers={triggers}
              sessions={sessions}
              isExternal={isExternal}
              onSend={(text, mentions, defaultBotId, images) =>
                useBotStore.getState().sendRoomMessage(text, mentions, defaultBotId, images)
              }
              onOpenTranscript={(sessionKey) =>
                useBotStore.getState().openDrawer({ kind: 'transcript', sessionKey })
              }
            />
          ) : (
            <BotDetailView
              bot={selectedBot}
              triggers={triggers}
              sessions={sessions}
              engineStatus={engineStatus}
              busyAction={busyAction}
              isExternal={isExternal}
              onToggle={(botId, enabled) => void useBotStore.getState().toggleBot(botId, enabled)}
              onEdit={(botId) =>
                useBotStore.getState().openDrawer({ kind: 'editor', botId })
              }
              onRunTrigger={(triggerId, botId) =>
                void useBotStore.getState().runTriggerNow(triggerId, botId)
              }
              onOpenTranscript={(sessionKey) =>
                useBotStore.getState().openDrawer({ kind: 'transcript', sessionKey })
              }
            />
          )}
        </main>

        {drawer !== null && (
          <aside className={css.drawer} aria-label={t(drawerTitleKey(drawer))}>
            <div className={css.drawerHead}>
              <h2 className={css.drawerTitle}>{t(drawerTitleKey(drawer))}</h2>
              <button
                type="button"
                className={css.iconBtn}
                onClick={() => useBotStore.getState().closeDrawer()}
                aria-label={t('bot.drawer.close')}
                title={t('bot.drawer.close')}
              >
                <XIcon size={14} />
              </button>
            </div>
            <div className={css.drawerBody} data-drawer-slot={drawer.kind}>
              {drawer.kind === 'approval' && (
                <BotApprovalDrawer
                  ticketId={drawer.ticketId}
                  tickets={tickets}
                  busyTicket={busyTicket}
                  busyAction={busyAction}
                />
              )}
              {drawer.kind === 'transcript' && (
                <BotTranscriptDrawer sessionKey={drawer.sessionKey} />
              )}
              {drawer.kind === 'editor' && (
                <BotEditorDrawer
                  botId={drawer.botId}
                  bots={bots}
                  onSaved={(saved) => {
                    useBotStore.getState().selectView({ botId: saved.id })
                    useBotStore.getState().closeDrawer()
                  }}
                  onDeleted={() => {
                    useBotStore.getState().closeDrawer()
                  }}
                />
              )}
              {drawer.kind === 'importer' && (
                <BotImportDrawer
                  onApplied={() => {
                    useBotStore.getState().closeDrawer()
                  }}
                />
              )}
            </div>
          </aside>
        )}
      </div>
    </div>
  )
}
