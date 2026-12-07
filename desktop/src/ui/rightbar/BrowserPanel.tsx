/** Built-in browser mirror & takeover panel in the docked right rail.
 *
 * Subscribes to the current session's `browser` events only while mounted;
 * unmounting or switching sessions explicitly unwatches the captured session
 * path and releases takeover so the agent never stalls. */

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ClipboardEvent,
  type FormEvent,
  type PointerEvent,
  type WheelEvent,
} from 'react'
import clsx from 'clsx'
import { useAppStore } from '../../state/appStore'
import { setBuiltinBrowserPref, useBrowserStore } from '../../state/browserStore'
import { useSessionStore } from '../../state/stores'
import { frameBelongsTo, frameSessionBelongsTo } from '../../rpc/frames'
import { useT } from '../../i18n/locale'
import {
  base64ToBlob,
  classifyKeyDown,
  extractModifiers,
  fitViewportRect,
  hostnameOrTitle,
  mapPointerToViewport,
} from './browserInput'
import css from './BrowserPanel.module.css'

const LEASE_RENEW_MS = 30_000

function focusComposer(): void {
  const target = document.querySelector<HTMLElement>(
    '[data-composer-input], textarea[data-testid="composer-input"], textarea',
  )
  target?.focus()
}

export function BrowserPanel() {
  const t = useT()
  const project = useAppStore((state) => state.project)
  const busy = useAppStore((state) => state.busy)
  const cancelRun = useAppStore((state) => state.cancel)
  const currentSession = useSessionStore((state) => state.currentPath)
  const view = useBrowserStore((state) => state.view)
  const builtinEnabled = useBrowserStore((state) => state.builtinEnabled)
  const applyPending = useBrowserStore((state) => state.applyPending)

  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const inputRef = useRef<HTMLInputElement | null>(null)
  const composingRef = useRef(false)
  const decodingRef = useRef(false)
  const pendingFrameRef = useRef<{ width: number; height: number; data: string } | null>(null)
  const moveQueueRef = useRef<{ x: number; y: number } | null>(null)
  const moveRafRef = useRef(0)
  const sessionRef = useRef<string | null>(currentSession)
  sessionRef.current = currentSession

  const [hasFrame, setHasFrame] = useState(false)
  const [promptText, setPromptText] = useState('')
  const [switchingExternal, setSwitchingExternal] = useState(false)

  const sendForSession = useCallback(
    (payload: Record<string, unknown>, explicitSession?: string | null) => {
      const targetSession = explicitSession !== undefined ? explicitSession : sessionRef.current
      const client = useAppStore.getState().client()
      return client.send({
        ...payload,
        ...(targetSession !== null && targetSession !== '' ? { session: targetSession } : {}),
      })
    },
    [],
  )

  const drawFrame = useCallback(
    async (frame: { width: number; height: number; data: string }) => {
      const canvas = canvasRef.current
      if (canvas === null) return
      const ctx = canvas.getContext('2d')
      if (ctx === null) return
      try {
        const blob = base64ToBlob(frame.data, 'image/jpeg')
        const bitmap = await createImageBitmap(blob)
        try {
          const dpr = window.devicePixelRatio || 1
          const cw = Math.max(1, Math.round(canvas.clientWidth * dpr))
          const ch = Math.max(1, Math.round(canvas.clientHeight * dpr))
          if (canvas.width !== cw || canvas.height !== ch) {
            canvas.width = cw
            canvas.height = ch
          }
          ctx.clearRect(0, 0, cw, ch)
          const fit = fitViewportRect(cw, ch, { width: frame.width, height: frame.height })
          ctx.drawImage(bitmap, fit.offsetX, fit.offsetY, fit.drawWidth, fit.drawHeight)
          setHasFrame(true)
        } finally {
          bitmap.close()
        }
      } catch {
        // Ignore malformed frame payloads rather than breaking the panel.
      }
    },
    [],
  )

  const pumpFrame = useCallback(
    (frame: { width: number; height: number; data: string }) => {
      pendingFrameRef.current = frame
      if (decodingRef.current) return
      const drain = async () => {
        decodingRef.current = true
        try {
          while (pendingFrameRef.current !== null) {
            const next = pendingFrameRef.current
            pendingFrameRef.current = null
            await drawFrame(next)
          }
        } finally {
          decodingRef.current = false
        }
      }
      void drain()
    },
    [drawFrame],
  )

  // Subscribe & watch for the captured session; cleanup explicitly unwatches
  // THAT exact session so switching A -> B never leaves A stuck in takeover.
  useEffect(() => {
    const watchedSession = currentSession
    const watchedProject = project
    const client = useAppStore.getState().client()
    let alive = true
    setHasFrame(false)

    const sendWatch = () => {
      void client
        .send<{ type?: string; ok?: boolean; state?: Record<string, unknown> }>({
          type: 'browser_watch',
          ...(watchedSession !== null && watchedSession !== '' ? { session: watchedSession } : {}),
        })
        .then((res) => {
          if (!alive) return
          if (res.type === 'result' && res.ok && res.state !== undefined) {
            useBrowserStore.getState().applyStateEvent(res.state, { allowAutoOpen: false })
          }
        })
        .catch(() => {})
    }

    const off = client.onFrame((frame) => {
      if (!alive || frame.type !== 'event' || frame.event?.type !== 'browser') return
      if (!frameBelongsTo(frame, watchedProject)) return
      if (!frameSessionBelongsTo(frame, watchedSession)) return
      if (frame.event.kind === 'frame' && typeof frame.event.data === 'string') {
        pumpFrame({
          width: typeof frame.event.width === 'number' ? frame.event.width : 1280,
          height: typeof frame.event.height === 'number' ? frame.event.height : 800,
          data: frame.event.data,
        })
      }
    })

    sendWatch()
    const timer = window.setInterval(sendWatch, LEASE_RENEW_MS)

    return () => {
      alive = false
      window.clearInterval(timer)
      if (moveRafRef.current !== 0) {
        cancelAnimationFrame(moveRafRef.current)
        moveRafRef.current = 0
      }
      moveQueueRef.current = null
      pendingFrameRef.current = null
      off()
      void client
        .send({
          type: 'browser_unwatch',
          ...(watchedSession !== null && watchedSession !== '' ? { session: watchedSession } : {}),
        })
        .catch(() => {})
    }
  }, [currentSession, project, pumpFrame])

  const setTakeover = useCallback(
    (on: boolean) => {
      const watched = sessionRef.current
      void sendForSession({ type: 'browser_takeover', on }, watched)
        .then((res) => {
          const frame = res as { type?: string; ok?: boolean; state?: Record<string, unknown> }
          if (frame.type === 'result' && frame.ok && frame.state !== undefined) {
            useBrowserStore.getState().applyStateEvent(frame.state, { allowAutoOpen: false })
          }
        })
        .catch(() => {})
      if (on) {
        requestAnimationFrame(() => inputRef.current?.focus({ preventScroll: true }))
      } else {
        focusComposer()
      }
    },
    [sendForSession],
  )

  // Capture-phase keyboard handling during takeover: Esc exits takeover and
  // stops propagation so App.tsx never cancels the run or exits fullscreen.
  useEffect(() => {
    if (!view.takeover || view.dialog !== null) return
    const onKeyDown = (event: KeyboardEvent) => {
      const disposition = classifyKeyDown(event)
      if (disposition === 'escape') {
        event.preventDefault()
        event.stopPropagation()
        setTakeover(false)
        return
      }
      if (disposition === 'paste' || disposition === 'ignore') {
        return
      }
      event.preventDefault()
      event.stopPropagation()
      void sendForSession({
        type: 'browser_key',
        event_type: 'down',
        key: event.key,
        code: event.code,
        modifiers: extractModifiers(event),
      }).catch(() => {})
    }
    const onKeyUp = (event: KeyboardEvent) => {
      const disposition = classifyKeyDown(event)
      if (disposition !== 'control') return
      event.preventDefault()
      event.stopPropagation()
      void sendForSession({
        type: 'browser_key',
        event_type: 'up',
        key: event.key,
        code: event.code,
        modifiers: extractModifiers(event),
      }).catch(() => {})
    }
    document.addEventListener('keydown', onKeyDown, true)
    document.addEventListener('keyup', onKeyUp, true)
    return () => {
      document.removeEventListener('keydown', onKeyDown, true)
      document.removeEventListener('keyup', onKeyUp, true)
    }
  }, [sendForSession, setTakeover, view.dialog, view.takeover])

  const mapEventPoint = (clientX: number, clientY: number) => {
    const canvas = canvasRef.current
    if (canvas === null) return null
    return mapPointerToViewport(clientX, clientY, canvas.getBoundingClientRect(), view.viewport)
  }

  const interactive = view.phase === 'live' && view.takeover && view.dialog === null

  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    if (!interactive) return
    const pt = mapEventPoint(event.clientX, event.clientY)
    if (pt === null) return
    moveQueueRef.current = pt
    if (moveRafRef.current === 0) {
      moveRafRef.current = requestAnimationFrame(() => {
        moveRafRef.current = 0
        const next = moveQueueRef.current
        moveQueueRef.current = null
        if (next === null) return
        void sendForSession({
          type: 'browser_input',
          events: [{ kind: 'move', x: next.x, y: next.y }],
        }).catch(() => {})
      })
    }
  }

  const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (!interactive) return
    inputRef.current?.focus({ preventScroll: true })
    const pt = mapEventPoint(event.clientX, event.clientY)
    if (pt === null) return
    void sendForSession({
      type: 'browser_input',
      events: [{ kind: 'down', x: pt.x, y: pt.y, button: event.button }],
    }).catch(() => {})
  }

  const onPointerUp = (event: PointerEvent<HTMLDivElement>) => {
    if (!interactive) return
    const pt = mapEventPoint(event.clientX, event.clientY)
    if (pt === null) return
    void sendForSession({
      type: 'browser_input',
      events: [{ kind: 'up', x: pt.x, y: pt.y, button: event.button }],
    }).catch(() => {})
  }

  const onWheel = (event: WheelEvent<HTMLDivElement>) => {
    if (!interactive) return
    const pt = mapEventPoint(event.clientX, event.clientY)
    if (pt === null) return
    void sendForSession({
      type: 'browser_input',
      events: [
        { kind: 'wheel', x: pt.x, y: pt.y, deltaX: event.deltaX, deltaY: event.deltaY },
      ],
    }).catch(() => {})
  }

  const onHiddenInput = (event: FormEvent<HTMLInputElement>) => {
    if (!interactive || composingRef.current) return
    const value = event.currentTarget.value
    if (value !== '') {
      event.currentTarget.value = ''
      void sendForSession({ type: 'browser_text', text: value }).catch(() => {})
    }
  }

  const onPaste = (event: ClipboardEvent<HTMLInputElement>) => {
    if (!interactive) return
    const text = event.clipboardData.getData('text/plain')
    if (text !== '') {
      event.preventDefault()
      void sendForSession({ type: 'browser_text', text }).catch(() => {})
    }
  }

  const answerDialog = (accept: boolean) => {
    void sendForSession({
      type: 'browser_dialog',
      accept,
      ...(view.dialog?.kind === 'prompt' ? { text: promptText } : {}),
    }).catch(() => {})
    setPromptText('')
  }

  const switchToExternalWindow = async () => {
    if (switchingExternal) return
    setSwitchingExternal(true)
    try {
      await setBuiltinBrowserPref(useAppStore.getState().client(), false)
    } finally {
      setSwitchingExternal(false)
    }
  }

  const addressLabel = hostnameOrTitle(view.url, view.title) || t('browser.title')
  const showOverlay =
    view.phase === 'off' ||
    view.phase === 'starting' ||
    view.phase === 'unavailable' ||
    (view.phase === 'live' && !hasFrame && view.url === null)

  return (
    <div className={css.pane} data-browser-pane data-browser-phase={view.phase}>
      <div className={css.topbar}>
        <div className={css.meta}>
          <span
            className={clsx(
              css.dot,
              view.phase === 'live' && css.dotLive,
              view.phase === 'starting' && css.dotStarting,
              view.phase === 'unavailable' && css.dotUnavailable,
            )}
            aria-hidden
          />
          <span className={css.address} title={view.url ?? addressLabel}>
            {addressLabel}
          </span>
          {view.tempProfile ? (
            <span className={css.badge} title={t('browser.tempProfileHint')}>
              temp
            </span>
          ) : null}
        </div>
        <div className={css.controls}>
          {view.phase === 'live' ? (
            <button
              type="button"
              className={clsx(css.button, view.takeover && css.buttonPrimary)}
              data-browser-takeover-btn
              onClick={() => setTakeover(!view.takeover)}
            >
              {view.takeover ? t('browser.release') : t('browser.takeover')}
            </button>
          ) : null}
        </div>
      </div>

      {applyPending ? (
        <div className={css.pendingBar} data-browser-pending>
          {builtinEnabled ? t('browser.pendingBuiltin') : t('browser.pendingExternal')}
        </div>
      ) : null}

      <div
        className={clsx(css.stage, interactive && css.stageInteractive)}
        onPointerMove={onPointerMove}
        onPointerDown={onPointerDown}
        onPointerUp={onPointerUp}
        onWheel={onWheel}
        onContextMenu={(event) => {
          if (interactive) event.preventDefault()
        }}
      >
        <canvas
          ref={canvasRef}
          className={css.canvas}
          aria-label={t('browser.canvasLabel')}
          data-browser-canvas
        />
        <input
          ref={inputRef}
          className={css.hiddenInput}
          tabIndex={-1}
          aria-hidden={!interactive}
          data-browser-input
          onCompositionStart={() => {
            composingRef.current = true
          }}
          onCompositionEnd={(event) => {
            composingRef.current = false
            const text = event.data || event.currentTarget.value
            event.currentTarget.value = ''
            if (interactive && text !== '') {
              void sendForSession({ type: 'browser_text', text }).catch(() => {})
            }
          }}
          onInput={onHiddenInput}
          onPaste={onPaste}
        />

        {showOverlay ? (
          <div className={css.overlay} data-browser-overlay={view.phase}>
            <p className={css.message}>
              {view.phase === 'off'
                ? t('browser.off')
                : view.phase === 'starting'
                  ? t('browser.starting')
                  : view.phase === 'unavailable'
                    ? t('browser.unavailableFallback', { reason: view.reason ?? '' })
                    : t('browser.noPage')}
            </p>
            {view.phase === 'unavailable' ? (
              <button
                type="button"
                className={css.button}
                disabled={switchingExternal}
                data-browser-fallback-btn
                onClick={() => void switchToExternalWindow()}
              >
                {t('browser.useExternalWindow')}
              </button>
            ) : null}
          </div>
        ) : null}

        {view.dialog !== null ? (
          <div className={css.dialogScrim} data-browser-dialog>
            <div className={css.dialogCard} role="dialog" aria-modal="true">
              <p className={css.message}>{view.dialog.message}</p>
              {view.dialog.kind === 'prompt' ? (
                <input
                  className={css.dialogInput}
                  value={promptText}
                  placeholder={t('browser.dialogPromptPlaceholder')}
                  onChange={(event) => setPromptText(event.target.value)}
                />
              ) : null}
              <div className={css.dialogActions}>
                {view.dialog.kind !== 'alert' ? (
                  <button
                    type="button"
                    className={css.button}
                    data-browser-dialog-cancel
                    onClick={() => answerDialog(false)}
                  >
                    {t('browser.dialogCancel')}
                  </button>
                ) : null}
                <button
                  type="button"
                  className={clsx(css.button, css.buttonPrimary)}
                  data-browser-dialog-ok
                  onClick={() => answerDialog(true)}
                >
                  {t('browser.dialogOk')}
                </button>
              </div>
            </div>
          </div>
        ) : null}
      </div>

      {view.takeover ? (
        <div className={css.banner} data-browser-takeover-banner>
          <span className={css.bannerText}>
            {view.waitingCalls > 0
              ? t('browser.takeoverBanner')
              : t('browser.takeoverBannerIdle')}
          </span>
          <div className={css.controls}>
            {view.waitingCalls > 0 || busy ? (
              <button
                type="button"
                className={clsx(css.button, css.buttonDanger)}
                data-browser-stop-btn
                onClick={() => void cancelRun()}
              >
                {t('browser.stopRun')}
              </button>
            ) : null}
            <button
              type="button"
              className={clsx(css.button, css.buttonPrimary)}
              data-browser-release-btn
              onClick={() => setTakeover(false)}
            >
              {t('browser.release')}
            </button>
          </div>
        </div>
      ) : null}
    </div>
  )
}
