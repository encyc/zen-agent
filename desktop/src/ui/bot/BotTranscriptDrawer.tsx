/** Right-hand inspector drawer displaying a read-only Bot session transcript. */

import { useEffect } from 'react'
import { useT } from '../../i18n/locale.ts'
import { useBotStore } from '../../state/botStore.ts'
import css from './BotPage.module.css'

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

  useEffect(() => {
    if (sessionKey && detailKey !== sessionKey) {
      void useBotStore.getState().openSession(sessionKey)
    }
  }, [sessionKey, detailKey])

  const matches = detail?.session_key === sessionKey
  const rows = matches ? detail.transcript : []

  return (
    <div className={css.drawerStack}>
      <div className={css.drawerReadonlyBanner} role="note">
        <span>{t('bot.session.readonly')}</span>
        <code className={css.drawerSessionKey}>{sessionKey}</code>
      </div>

      {detailError !== null && (
        <p className={css.error}>{t('bot.session.error', { message: detailError })}</p>
      )}

      {!matches && detailError === null && (
        <p className={css.hint}>{t('bot.transcript.loading')}</p>
      )}

      {matches && rows.length === 0 && (
        <p className={css.empty}>{t('bot.session.empty')}</p>
      )}

      {matches && rows.length > 0 && (
        <ol className={css.transcriptList}>
          {rows.map((row, index) => {
            const text = typeof row.text === 'string' ? row.text : JSON.stringify(row, null, 2)
            return (
              <li key={index} className={css.transcriptItem} data-kind={row.kind}>
                <span className={css.transcriptKind}>{row.kind}</span>
                <pre className={css.transcriptText}>{text}</pre>
              </li>
            )
          })}
        </ol>
      )}
    </div>
  )
}
