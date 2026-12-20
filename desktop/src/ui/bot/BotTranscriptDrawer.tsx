/** Right-hand inspector drawer displaying a read-only Bot session transcript
 * by reusing the exact same nodesFromViews + MessageItem / AssistantNodeView /
 * ToolRowView / SkillMessage pipeline as SubagentTranscript and ChatView. */

import { useEffect, useMemo, useRef } from 'react'
import { useT } from '../../i18n/locale.ts'
import { useBotStore } from '../../state/botStore.ts'
import { nodesFromViews, type ChatNode } from '../../state/chatStore.ts'
import { BotIcon, RefreshIcon } from '../icons.tsx'
import { AssistantNodeView } from '../chat/AssistantNodeView.tsx'
import { SkillMessage, UserMessage } from '../chat/MessageItem.tsx'
import { ToolRowView } from '../chat/ToolRowView.tsx'
import { NoticeRow } from '../chat/AuxRows.tsx'
import subCss from '../rightbar/SubagentTranscript.module.css'
import css from './BotPage.module.css'

const TRANSCRIPT_POLL_MS = 1500

export interface BotTranscriptDrawerProps {
  sessionKey: string
}

export function BotTranscriptDrawer({
  sessionKey,
}: BotTranscriptDrawerProps): JSX.Element {
  const t = useT()
  const detail = useBotStore((state) => state.detail)
  const detailKey = useBotStore((state) => state.detailKey)
  const detailError = useBotStore((state) => state.detailError)
  const scrollRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (!sessionKey) return
    if (detailKey !== sessionKey) {
      void useBotStore.getState().openSession(sessionKey)
    }
    const timer = window.setInterval(() => {
      void useBotStore.getState().openSession(sessionKey)
    }, TRANSCRIPT_POLL_MS)
    return () => window.clearInterval(timer)
  }, [sessionKey, detailKey])

  const matches = detail?.session_key === sessionKey
  const nodes = useMemo(
    () =>
      matches
        ? nodesFromViews(detail.transcript as unknown as Parameters<typeof nodesFromViews>[0])
        : [],
    [matches, detail],
  )

  return (
    <div className={subCss.root} data-testid="bot-transcript-drawer">
      <div className={subCss.status}>
        <div className={subCss.headline}>
          <span className={subCss.agentIcon} aria-hidden>
            <BotIcon size={13} />
          </span>
          <span className={subCss.name} title={detail?.bot_id || sessionKey}>
            {detail?.bot_id || sessionKey}
          </span>
          <button
            type="button"
            className={css.linkBtn}
            onClick={() => void useBotStore.getState().openSession(sessionKey)}
          >
            <RefreshIcon size={12} />
            <span>{t('bot.refresh')}</span>
          </button>
        </div>
        <div className={subCss.meta}>
          <code className={css.drawerSessionKey}>{sessionKey}</code>
        </div>
      </div>

      <div ref={scrollRef} className={subCss.scroll} role="log" aria-live="polite">
        <div className={subCss.rows}>
          {detailError !== null && (
            <p className={css.error}>{t('bot.session.error', { message: detailError })}</p>
          )}

          {!matches && detailError === null && (
            <p className={subCss.empty}>{t('bot.transcript.loading')}</p>
          )}

          {matches && nodes.length === 0 && (
            <p className={subCss.empty}>{t('bot.session.empty')}</p>
          )}

          {matches &&
            nodes.map((node) => <BotTranscriptRow key={node.id} node={node} />)}
        </div>
      </div>

      <footer className={subCss.footer}>{t('bot.session.readonly')}</footer>
    </div>
  )
}

function BotTranscriptRow({ node }: { node: ChatNode }): JSX.Element | null {
  switch (node.kind) {
    case 'user':
      return <UserMessage text={node.text} steering={node.steering} />
    case 'assistant':
      return <AssistantNodeView node={node} />
    case 'tool':
      return <ToolRowView node={node} />
    case 'skill':
      return <SkillMessage name={node.name} args={node.args} body={node.body} />
    case 'notice':
      return <NoticeRow variant={node.variant} text={node.text} tokensBefore={node.tokensBefore} />
    case 'failure':
      return <NoticeRow variant="info" text={node.text} />
    default:
      return null
  }
}
