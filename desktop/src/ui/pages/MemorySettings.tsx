/** Project-memory switch: whether the model may touch this project's notes.
 *
 * Off is the shipped default — a project opts in. The server resolves the
 * switch from three layers (launch flag, local pref, the project's committed
 * `[memory] enabled`), so this panel shows the resolved state AND which layer
 * decided: a local override that disagrees with the committed config must not
 * render as "this project never opted in".
 *
 * The switch writes the local pref only; the committed file stays the
 * project's own declaration, edited by hand when a team wants to share it. */

import { useCallback, useEffect, useState } from 'react'
import { useAppStore } from '../../state/appStore'
import { agentsMdNudge, describeMemoryState } from '../../state/memorySwitch'
import type { MessageKey } from '../../i18n/messages'
import { useT } from '../../i18n/locale'
import css from './MemorySettings.module.css'

interface MemoryStateFrame {
  type: 'result'
  ok: boolean
  enabled?: boolean
  source?: string
  entries?: number
}

export function MemorySettings() {
  const t = useT()
  const [on, setOn] = useState(false)
  const [sourceKey, setSourceKey] = useState<MessageKey>('settings.memorySource.default')
  const [entries, setEntries] = useState(0)
  const [notice, setNotice] = useState<MessageKey | null>(null)
  const [nudge, setNudge] = useState<MessageKey | null>(null)
  // ``loaded`` and "the reply said off" are different facts: rendering the
  // default "off / off by default" for a project whose config enables memory
  // would hand the user a switch showing the wrong starting position.
  const [loaded, setLoaded] = useState(false)
  const [loadFailed, setLoadFailed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [saveFailed, setSaveFailed] = useState(false)

  const apply = useCallback(
    (frame: MemoryStateFrame) => {
      const view = describeMemoryState({
        enabled: frame.enabled === true,
        source: String(frame.source ?? 'default'),
        entries: Number(frame.entries ?? 0),
      })
      setOn(view.on)
      setSourceKey(view.sourceKey)
      setEntries(view.entries)
      setNotice(view.notice)
      setNudge(agentsMdNudge({ enabled: view.on, source: String(frame.source ?? 'default'), entries: view.entries }))
    },
    [],
  )

  useEffect(() => {
    let cancelled = false
    void useAppStore
      .getState()
      .client()
      .send<MemoryStateFrame>({ type: 'memory_state' })
      .then((frame) => {
        if (cancelled) return
        if (frame.type !== 'result' || frame.ok !== true) {
          setLoadFailed(true)
          return
        }
        apply(frame)
        setLoaded(true)
      })
      .catch(() => {
        if (!cancelled) setLoadFailed(true)
      })
    return () => {
      cancelled = true
    }
  }, [apply])

  async function flip(enabled: boolean) {
    if (busy) return
    setBusy(true)
    setSaveFailed(false)
    try {
      const frame = await useAppStore.getState().client().send<MemoryStateFrame>({
        type: 'memory_set',
        enabled,
      })
      if (frame.type !== 'result' || frame.ok !== true) {
        setSaveFailed(true)
        return
      }
      apply(frame)
      setLoaded(true)
    } catch {
      setSaveFailed(true)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className={css.cardBlock} data-memory-settings>
      <div className={css.cardHeadline}>
        <h2 className={css.cardHeading}>{t('settings.memory')}</h2>
        <p className={css.cardCaption}>{t('settings.memoryHint')}</p>
      </div>
      <div className={css.panel}>
        {loadFailed && !loaded ? (
          <p className={css.error} data-memory-load-failed>
            {t('settings.memoryLoadFailed')}
          </p>
        ) : (
          <div className={css.row}>
            <div className={css.copy}>
              <span className={css.title}>
                {on ? t('settings.memoryOn') : t('settings.memoryOff')}
              </span>
              <span className={css.source} data-memory-source>
                {t(sourceKey)}
              </span>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={on}
              aria-label={t('settings.memory')}
              className={css.switch}
              disabled={!loaded || busy}
              onClick={() => void flip(!on)}
            >
              <span className={css.switchThumb} />
            </button>
          </div>
        )}
        {notice !== null && (
          <p className={css.notice} data-memory-notice>
            {t(notice, { count: entries })}
          </p>
        )}
        {nudge !== null && (
          <p className={css.hint} data-memory-agents-md-hint>
            {t(nudge)}
          </p>
        )}
        {saveFailed && (
          <p className={css.error}>{t('settings.memoryToggleFailed')}</p>
        )}
      </div>
    </section>
  )
}
