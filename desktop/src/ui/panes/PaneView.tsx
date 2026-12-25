/** One session pane: header (drag handle, running dot, pop-out, stop, close),
 * the shared transcript view over the pane's own chat store, and the slim
 * composer that addresses this pane's session. Clicking a pane focuses it —
 * the resume the sidebar click does — so the topbar, sidebar and status poll
 * follow the pane the person is reading. */

import { useState, type DragEvent } from 'react'
import { useAppStore } from '../../state/appStore'
import { usePanesStore, type SessionPane } from '../../state/sessionPanes'
import { detachSession, outsideDrop, windowBounds } from '../../state/detachWindow'
import { useApprovalStore, useAskStore, useSessionStore, useSettingsStore } from '../../state/stores'
import { pendingForProject } from '../../state/pendingProject'
import { useT } from '../../i18n/locale'
import { useViewModeStore } from '../../state/viewMode'
import { SessionView } from '../trace/SessionView'
import { NoticeBanner } from '../NoticeBanner'
import { InputBar } from '../composer/InputBar'
import { StopIcon, XIcon } from '../icons'
import { StateDot, Tooltip } from '../primitives'
import { useChatBand } from '../useChatBand'
import { PaneComposer } from './PaneComposer'
import css from './panes.module.css'

export function PaneView({ pane }: { pane: SessionPane }) {
  const t = useT()
  const isCurrent = useSessionStore((state) => state.currentPath === pane.path)
  const project = useAppStore((state) => state.project)
  const approvalQueue = useApprovalStore((state) => state.queue)
  const askQueue = useAskStore((state) => state.queue)
  const composable = useViewModeStore((state) => state.composable(pane.path))
  const needsBadge = !isCurrent || !composable
  const pendingApproval =
    needsBadge &&
    pendingForProject(approvalQueue, project, pane.path).some(
      (entry) => entry.session === pane.path,
    )
  const pendingAsk =
    needsBadge &&
    pendingForProject(askQueue, project, pane.path).some(
      (entry) => entry.session === pane.path,
    )
  const locale = useSettingsStore((state) => state.locale)
  const [dragging, setDragging] = useState(false)
  // A pane owns half (or a third) of the center column: it measures its own
  // conversation band instead of inheriting the shell's.
  const bodyRef = useChatBand<HTMLDivElement>()
  const panes = usePanesStore.getState()

  const focus = () => {
    void usePanesStore.getState().focus(pane.path)
  }
  const revealAttention = () => {
    if (!composable) useViewModeStore.getState().setMode(pane.path, 'chat')
    focus()
  }
  const close = () => usePanesStore.getState().close(pane.path)
  const stop = () => usePanesStore.getState().cancel(pane.path)

  const onDragStart = (event: DragEvent<HTMLDivElement>) => {
    event.dataTransfer.setData('application/x-zen-session', pane.path)
    event.dataTransfer.effectAllowed = 'move'
    setDragging(true)
  }
  // A header drag that ends outside the shell window pops the session out
  // into its own window; the desktop shell creates it and this window drops
  // the pane. In a plain browser the creation fails and the notice explains.
  const onDragEnd = (event: DragEvent<HTMLDivElement>) => {
    setDragging(false)
    if (
      !outsideDrop(
        { screenX: event.screenX, screenY: event.screenY, dataTypes: [...event.dataTransfer.types] },
        windowBounds(),
      ) ||
      !event.dataTransfer.types.includes('application/x-zen-session')
    ) {
      return
    }
    void detachSession({
      session: pane.path,
      title: pane.title,
      project: useAppStore.getState().project,
      locale,
    }).then((opened) => {
      if (opened) close()
    })
  }
  const popOut = () => {
    void detachSession({
      session: pane.path,
      title: pane.title,
      project: useAppStore.getState().project,
      locale,
    }).then((opened) => {
      if (opened) close()
    })
  }

  return (
    <section
      className={css.pane}
      data-pane={pane.path}
      data-pane-active={isCurrent || undefined}
      data-pane-dragging={dragging || undefined}
      onPointerDown={(event) => {
        // Clicking a header action (stop/pop-out/close) must not focus first.
        if (!isCurrent && !(event.target instanceof Element && event.target.closest('button'))) {
          focus()
        }
      }}
    >
      <header
        className={css.header}
        data-pane-header
        draggable
        onDragStart={onDragStart}
        onDragEnd={onDragEnd}
        title={t('panes.popOut')}
      >
        <button
          type="button"
          className={css.title}
          onClick={focus}
          title={pane.title}
        >
          {pane.title}
        </button>
        {pendingApproval && (
          <button
            type="button"
            className={css.attentionBadge}
            data-pane-approval-badge
            title={t('panes.needsApproval')}
            onClick={revealAttention}
          >
            <StateDot state="warning" />
            <span>{t('panes.needsApproval')}</span>
          </button>
        )}
        {!pendingApproval && pendingAsk && (
          <button
            type="button"
            className={css.attentionBadge}
            data-pane-ask-badge
            title={t('panes.needsAnswer')}
            onClick={revealAttention}
          >
            <StateDot state="warning" />
            <span>{t('panes.needsAnswer')}</span>
          </button>
        )}
        {pane.busy && (
          <StateDot
            state="running"
            size={7}
            className={css.running}
            data-pane-running
            title={t('session.running')}
            aria-label={t('session.running')}
          />
        )}
        {!pane.live && pane.loaded && (
          <span className={css.staticBadge} data-pane-static>
            {t('panes.staticHint')}
          </span>
        )}
        {pane.busy && (
          <Tooltip label={t('panes.stop')}>
            <button
              type="button"
              className={css.action}
              data-pane-stop
              aria-label={t('panes.stop')}
              onClick={() => void stop()}
            >
              <StopIcon size={12} />
            </button>
          </Tooltip>
        )}
        <Tooltip label={t('panes.popOut')}>
          <button
            type="button"
            className={css.action}
            data-pane-popout
            aria-label={t('panes.popOut')}
            onClick={popOut}
          >
            <PopOutGlyph />
          </button>
        </Tooltip>
        <Tooltip label={t('panes.close')}>
          <button
            type="button"
            className={css.action}
            data-pane-close
            aria-label={t('panes.close')}
            onClick={close}
          >
            <XIcon size={12} />
          </button>
        </Tooltip>
      </header>
      <div className={css.body} ref={bodyRef}>
        <SessionView
          sessionPath={pane.path}
          chat={pane.chat}
          busy={pane.busy}
          askCard={isCurrent}
          onLoadOlder={() => panes.loadOlder(pane.path)}
          onRetry={() => void panes.runCommand(pane.path, 'retry', '')}
          emptyState={<div className={css.empty}>{t('panes.empty')}</div>}
        />
        {!pane.loaded && (
          <div className={css.notResident} data-pane-not-resident>
            <span>{t('panes.notResident')}</span>
            <button type="button" className={css.loadButton} data-pane-load onClick={focus}>
              {t('panes.load')}
            </button>
          </div>
        )}
        {!composable ? null : isCurrent ? (
          // The focused pane gets the real composer — approval/ask cards,
          // images, mentions, model picker — in flow at the pane's bottom.
          // Unfocused panes keep the slim per-session composer.
          <PaneDock />
        ) : (
          <PaneComposer pane={pane} />
        )}
      </div>
    </section>
  )
}

/** The full composer dock for the focused pane: the same NoticeBanner and
 * InputBar the single view floats — but in flow at the pane's bottom, not
 * floating over the transcript, so nothing needs to reserve its height. */
function PaneDock() {
  return (
    <div className={css.paneDock} data-pane-dock>
      <NoticeBanner />
      <InputBar />
    </div>
  )
}

/** The pop-out glyph: one window leaving another. Drawn inline so the icon
 * sheet stays untouched for one glyph. */
function PopOutGlyph() {
  return (
    <svg width="12" height="12" viewBox="0 0 12 12" fill="none" aria-hidden>
      <rect x="1" y="3" width="7" height="8" rx="1.2" stroke="currentColor" strokeWidth="1.1" />
      <path d="M4.5 3V2a1 1 0 0 1 1-1H10a1 1 0 0 1 1 1v5.5a1 1 0 0 1-1 1H9.5" stroke="currentColor" strokeWidth="1.1" />
    </svg>
  )
}
