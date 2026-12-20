/* eslint-disable jsx-a11y/no-noninteractive-tabindex */
/*
 * The rules above fire on this component's ARIA widget pattern, not on a
 * missing role:
 *   - jsx-a11y/no-noninteractive-tabindex: a scroll region or split handle is focusable on purpose: tabIndex is how a keyboard user reaches it
 */
/** One task child's real conversation in the work panel: the same rows the
 * main transcript uses, painted from pushed patches while the child runs.
 *
 * The stream is the live path — the server sends one patch per visible change,
 * so the child's prose streams at token rate. A slow reconcile poll stays
 * behind it as a safety net (a stalled stream, an evicted watch), and the
 * settle triggers one authoritative snapshot.
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useAppStore } from '../../state/appStore'
import {
  TRANSCRIPT_WINDOW_MIN,
  growTranscriptWindow,
  reduceTranscriptWindow,
  tailWindow,
} from '../../state/transcriptWindow'
import { useStatusStore, type SubagentPanelTarget } from '../../state/stores'
import { nodesFromViews, type ChatNode } from '../../state/chatStore'
import { mergeSubagentPage, nextSubagentCursor } from '../../state/subagentPage'
import {
  abandonSubagentSnapshot,
  commitSubagentSnapshot,
  openSubagent,
  setSubagentRows,
  subagentRevision,
  useSubagentEnded,
  useSubagentRows,
} from '../../state/subagentLive'
import { parseSwarmMemberCallId, useSwarmStore } from '../../state/swarmStore'
import type {
  HostSwarmMemberTranscriptResult,
  MessageView,
  SubagentTranscriptResult,
  ToolCallView,
} from '../../rpc/types'
import { useT } from '../../i18n/locale'
import { formatDuration } from '../format'
import { BotIcon } from '../icons'
import { StateDot } from '../primitives'
import { AssistantNodeView } from '../chat/AssistantNodeView'
import { UserMessage, SkillMessage } from '../chat/MessageItem'
import { ToolRowView } from '../chat/ToolRowView'
import css from './SubagentTranscript.module.css'

/** Safety net only: the live rows arrive as pushes, not from this poll. */
const RECONCILE_MS = 5000
const REQUEST_TIMEOUT_MS = 8000
const STICK_PX = 80

type View = MessageView | ToolCallView

export function SubagentTranscript({ target }: { target: SubagentPanelTarget }) {
  const t = useT()
  const rows = useSubagentRows(target.callId)
  const ended = useSubagentEnded(target.callId)
  const [available, setAvailable] = useState(true)
  const hasViews = useRef(false)
  /** Set when a reconcile page could not describe the rows on screen: the
   * next one resends the whole transcript. */
  const resync = useRef(false)
  const settled = useRef(false)
  const stick = useRef(true)
  const scrollRef = useRef<HTMLDivElement | null>(null)
  // Mounted history is a trailing window (D261 parity with the main
  // transcript): a bounded first commit, then the steady-state budget, grown
  // upward when the reader reaches the top.
  const [windowSize, setWindowSize] = useState(TRANSCRIPT_WINDOW_MIN)
  const [initialCommit, setInitialCommit] = useState(true)
  const anchorRef = useRef<number | null>(null)
  const mountedRef = useRef(0)
  const rowsRef = useRef<View[] | null>(rows)
  rowsRef.current = rows

  const swarmTarget = useMemo(() => parseSwarmMemberCallId(target.callId), [target.callId])
  const swarmMemberState = useSwarmStore((state) => {
    if (swarmTarget === null) return undefined
    return state.sessions[swarmTarget.sessionPath]?.members.find(
      (entry) => entry.name === swarmTarget.name,
    )?.state
  })
  const view = useStatusStore((state) =>
    state.status?.subagents?.find((entry) => entry.call_id === target.callId),
  )
  const busy = useStatusStore((state) => state.status?.running === true)
  // The reconcile poll runs while either side is live; the pushes arrive on
  // their own, whether or not anything is still ticking.
  const active =
    swarmTarget !== null ? swarmMemberState === 'working' : busy || view?.status === 'running'

  /** The backfill: one full snapshot, which also subscribes this call id. */
  const snapshot = useCallback(async () => {
    const callId = target.callId
    // Buffer pushes from here on: they are newer than anything the snapshot
    // can carry, and the ones it does carry are dropped by `patch_seq`.
    openSubagent(callId)
    try {
      if (swarmTarget !== null) {
        const result = await useAppStore
          .getState()
          .client()
          .send<HostSwarmMemberTranscriptResult>(
            {
              type: 'swarm_member_transcript',
              name: swarmTarget.name,
              session_path: swarmTarget.sessionPath,
            },
            REQUEST_TIMEOUT_MS,
          )
        if (result.ok !== true) {
          abandonSubagentSnapshot(callId)
          if (!hasViews.current) setAvailable(false)
          return
        }
        hasViews.current = true
        setAvailable(result.available !== false)
        commitSubagentSnapshot(
          callId,
          {
            transcript: (result.transcript ?? []) as unknown as View[],
          },
          0,
        )
        return
      }
      const result = await useAppStore
        .getState()
        .client()
        .send<SubagentTranscriptResult>(
          { type: 'subagent_transcript', call_id: callId },
          REQUEST_TIMEOUT_MS,
        )
      if (result.ok !== true) {
        abandonSubagentSnapshot(callId)
        if (!hasViews.current) setAvailable(false)
        return
      }
      hasViews.current = true
      setAvailable(result.available !== false)
      commitSubagentSnapshot(callId, result, result.patch_seq ?? 0)
    } catch {
      // A failed snapshot must not wipe rows the stream already painted.
      abandonSubagentSnapshot(callId)
      if (!hasViews.current) setAvailable(false)
    }
  }, [target.callId, swarmTarget])

  /** The safety net: ask only for what the rows do not hold, and let the
   * stream win whenever it moved while this request was in flight. */
  const reconcile = useCallback(async () => {
    const callId = target.callId
    const revision = subagentRevision(callId)
    if (swarmTarget !== null) {
      try {
        const result = await useAppStore
          .getState()
          .client()
          .send<HostSwarmMemberTranscriptResult>(
            {
              type: 'swarm_member_transcript',
              name: swarmTarget.name,
              session_path: swarmTarget.sessionPath,
            },
            REQUEST_TIMEOUT_MS,
          )
        if (result.ok !== true || subagentRevision(callId) !== revision) return
        setSubagentRows(callId, (result.transcript ?? []) as unknown as View[])
      } catch {
        // Leave pushed rows intact.
      }
      return
    }
    const after = nextSubagentCursor(rowsRef.current, resync.current)
    const payload: Record<string, unknown> = {
      type: 'subagent_transcript',
      call_id: callId,
    }
    if (after !== undefined) payload.after = after
    try {
      const result = await useAppStore
        .getState()
        .client()
        .send<SubagentTranscriptResult>(payload, REQUEST_TIMEOUT_MS)
      if (result.ok !== true) return
      // A patch landed while this page was in flight: its rows are newer than
      // the page, so merging would roll the live text back.
      if (subagentRevision(callId) !== revision) return
      const merged = mergeSubagentPage(rowsRef.current, result, {
        fullSnapshot: after === undefined,
      })
      resync.current = merged.resync
      setSubagentRows(callId, merged.views)
    } catch {
      // A failed reconcile leaves the pushed rows alone.
    }
  }, [target.callId, swarmTarget])

  useEffect(() => {
    hasViews.current = false
    resync.current = false
    settled.current = false
    stick.current = true
    setAvailable(true)
    setWindowSize(TRANSCRIPT_WINDOW_MIN)
    setInitialCommit(true)
    anchorRef.current = null
    mountedRef.current = 0
    void snapshot()
  }, [snapshot])

  // Closing the panel releases the watch: an unwatched child costs the client
  // nothing, and the next open re-seeds from a snapshot.
  useEffect(() => {
    if (swarmTarget !== null) return
    const callId = target.callId
    return () => {
      try {
        void useAppStore
          .getState()
          .client()
          .send(
            { type: 'subagent_transcript', call_id: callId, watch: false },
            REQUEST_TIMEOUT_MS,
          )
          .catch(() => {
            // The slot may already be gone; nothing to release.
          })
      } catch {
        // No client (an exit mid-unmount): there is nothing to release.
      }
    }
  }, [target.callId, swarmTarget])

  useEffect(() => {
    if (!active) return
    const timer = window.setInterval(() => void reconcile(), RECONCILE_MS)
    return () => window.clearInterval(timer)
  }, [active, reconcile])

  useEffect(() => {
    if (!ended || settled.current) return
    settled.current = true
    // Settled: one authoritative snapshot closes the run.
    void snapshot()
  }, [ended, snapshot])

  const nodes = useMemo(() => nodesFromViews(rows ?? []), [rows])

  useEffect(() => {
    if (!initialCommit || nodes.length === 0) return
    const frame = requestAnimationFrame(() => setInitialCommit(false))
    return () => cancelAnimationFrame(frame)
  }, [initialCommit, nodes.length])

  const transcriptWindow = reduceTranscriptWindow({
    historyLength: nodes.length,
    windowSize,
    initialCommit,
  })
  // Only the trailing slice mounts; older loaded rows stay in the snapshot.
  const visible = useMemo(
    () => tailWindow(nodes, transcriptWindow.mounted),
    [nodes, transcriptWindow.mounted],
  )

  const growWindow = useCallback(() => {
    const element = scrollRef.current
    if (element === null) return
    const grown = growTranscriptWindow(windowSize, nodes.length)
    if (grown === windowSize) return
    // Mounting rows above the viewport moves everything in view: hold the
    // distance from the bottom so the reader stays where they were.
    anchorRef.current = element.scrollHeight - element.scrollTop
    setWindowSize(grown)
  }, [windowSize, nodes.length])

  // The anchor branch runs first so a window growth restores the pre-growth
  // offset; otherwise a sticking reader follows the tail. `visible` is in the
  // dependencies because `mounted` only tracks the row count: the live row
  // growing its text (and a full window shifting its tail) leaves `mounted`
  // unchanged, and depending on it alone would strand the newest lines below
  // the fold.
  useLayoutEffect(() => {
    const element = scrollRef.current
    if (element === null) return
    const mounted = transcriptWindow.mounted
    const previous = mountedRef.current
    mountedRef.current = mounted
    if (anchorRef.current !== null && mounted > previous) {
      element.scrollTop = element.scrollHeight - anchorRef.current
      anchorRef.current = null
      return
    }
    anchorRef.current = null
    if (!stick.current) return
    element.scrollTop = element.scrollHeight
  }, [transcriptWindow.mounted, visible])

  const onScroll = () => {
    const element = scrollRef.current
    if (element === null) return
    stick.current =
      element.scrollHeight - element.scrollTop - element.clientHeight < STICK_PX
    // Reaching the top mounts the next slice of loaded history.
    if (transcriptWindow.bounded && element.scrollTop <= 8) growWindow()
  }

  const name = view?.name || target.name
  const status = view?.status
  const meta = [
    view !== undefined && view.duration_ms > 0 ? formatDuration(view.duration_ms) : '',
    view !== undefined && view.tokens > 0 ? `${formatCount(view.tokens)} tok` : '',
    view !== undefined && view.cost > 0 ? `$${view.cost.toFixed(4)}` : '',
  ].filter((part) => part !== '')

  return (
    <div className={css.root} data-testid="subagent-transcript" data-call-id={target.callId}>
      <div className={css.status}>
        <div className={css.headline}>
          <span className={css.agentIcon} aria-hidden>
            <BotIcon size={13} />
          </span>
          <span className={css.name} title={name}>
            {name}
          </span>
          {status !== undefined && (
            <span className={css.state} data-state={status}>
              {status === 'running' && <StateDot state="running" size={6} />}
              {t(`panel.subagentStatus.${status}`)}
            </span>
          )}
        </div>
        {(meta.length > 0 || view?.transcript_truncated === true) && (
          <div className={css.meta}>
            {meta.map((item, index) => (
              <span key={index}>{item}</span>
            ))}
            {view?.transcript_truncated === true && (
              <span>{t('panel.subagentTruncated')}</span>
            )}
          </div>
        )}
      </div>
      <div
        ref={scrollRef}
        className={css.scroll}
        role="log"
        aria-live="polite"
        aria-label={`${t('panel.subagent')}: ${name}`}
        tabIndex={0}
        onScroll={onScroll}
      >
        <div className={css.rows}>
          {rows !== null ? (
            nodes.length === 0 ? (
              <p className={css.empty}>{t('panel.subagentEmpty')}</p>
            ) : (
              visible.map((node) => <TranscriptRow key={node.id} node={node} />)
            )
          ) : available === false ? (
            // No rows yet and nothing stored: an old session whose sidecar is
            // gone. A live child self-heals — its first patch makes rows.
            <p className={css.empty}>{t('panel.subagentUnavailable')}</p>
          ) : (
            <p className={css.empty}>{t('panel.subagentLoading')}</p>
          )}
        </div>
      </div>
      <footer className={css.footer}>{t('panel.subagentReadonly')}</footer>
    </div>
  )
}

function TranscriptRow({ node }: { node: ChatNode }) {
  switch (node.kind) {
    case 'user':
      return <UserMessage text={node.text} steering={node.steering} />
    case 'assistant':
      return <AssistantNodeView node={node} />
    case 'tool':
      return <ToolRowView node={node} />
    case 'skill':
      return <SkillMessage name={node.name} args={node.args} body={node.body} />
    default:
      return null
  }
}

function formatCount(value: number): string {
  if (value >= 1000) return `${(value / 1000).toFixed(1)}k`
  return String(value)
}
