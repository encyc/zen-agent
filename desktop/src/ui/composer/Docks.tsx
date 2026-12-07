/* eslint-disable jsx-a11y/no-noninteractive-tabindex, jsx-a11y/no-static-element-interactions */
/*
 * The rules above fire on this component's ARIA widget pattern, not on a
 * missing role:
 *   - jsx-a11y/no-noninteractive-tabindex: a scroll region or split handle is focusable on purpose: tabIndex is how a keyboard user reaches it
 *   - jsx-a11y/no-static-element-interactions: the event is delegated here; the interactive targets inside own their roles
 */
/** Composer docks: todo panel, pending lanes (queue/steer), context meter —
 * the dsh composer.dock entries, driven by the status snapshot. */

import { Fragment, useEffect, useId, useMemo, useRef, useState } from 'react'
import clsx from 'clsx'
import { useAppStore } from '../../state/appStore'
import { useGitStore } from '../../state/gitStore'
import { canPromotePending, queuedNewestFirst } from '../../state/pending'
import { useSessionStore, useSettingsStore, useStatusStore, useWorkPanelStore } from '../../state/stores'
import type { PendingMessage } from '../../rpc/types'
import { useT } from '../../i18n/locale'
import { dataLabel } from '../../i18n/messages'
import { formatCompactTokens } from '../format'
import { usePresence, PRESENCE_LEAVE_MS } from '../presence'
import { BranchIcon, CheckIcon, ChevronDownIcon, ChevronRightIcon, XIcon } from '../icons'
import { summarizeGitChanges } from '../rightbar/gitChanges'
import { contextMeterView } from './contextUsage'
import { flattenTodos, todoProgress, type TodoStatus, type TodoTask } from './todos'
import css from './Docks.module.css'

// Selectors must return a stable reference: a fresh `[]` fallback makes
// useSyncExternalStore see a new snapshot on every read (render loop).
const NO_TODOS: never[] = []
const NO_PENDING: never[] = []

export function ChangedFilesDock() {
  const t = useT()
  const busy = useAppStore((state) => state.busy)
  const sessionPath = useSessionStore((state) => state.currentPath)
  const changes = useGitStore((state) => state.changes)
  const [visible, setVisible] = useState(false)
  const prevBusy = useRef(busy)
  const prevSession = useRef(sessionPath)

  // Stay hidden by default; surface once when a run finishes in the current
  // session (refreshing git stats so the diff reflects the completed task).
  useEffect(() => {
    if (prevSession.current !== sessionPath) {
      prevSession.current = sessionPath
      prevBusy.current = busy
      setVisible(false)
      return
    }
    if (prevBusy.current && !busy) {
      setVisible(true)
      void useGitStore.getState().loadChanges()
    } else if (busy) {
      setVisible(false)
    }
    prevBusy.current = busy
  }, [busy, sessionPath])

  const diff = useMemo(() => summarizeGitChanges(changes), [changes])
  if (!visible || diff.files === 0) return null
  const openReview = () => useWorkPanelStore.getState().showTab('git')
  return (
    <div className={css.changedFilesDock} data-changed-files-dock>
      <button type="button" className={css.changedFilesSummary} onClick={openReview}>
        <span>{t('composer.filesChanged', { count: diff.files })}</span>
        <span className={css.changedFilesPlus}>+{diff.plus}</span>
        <span className={css.changedFilesMinus}>-{diff.minus}</span>
        <ChevronRightIcon size={12} className={css.changedFilesChevron} />
      </button>
      <div className={css.changedFilesControls}>
        <button type="button" className={css.changedFilesAction} onClick={openReview}>
          <BranchIcon size={12} />
          <span>{t('composer.review')}</span>
        </button>
        <button
          type="button"
          className={css.changedFilesClose}
          aria-label={t('notice.dismiss')}
          title={t('notice.dismiss')}
          onClick={() => setVisible(false)}
        >
          <XIcon size={12} />
        </button>
      </div>
    </div>
  )
}

export function TodoDock() {
  const t = useT()
  const phases = useStatusStore((state) => state.status?.todos ?? NO_TODOS)
  const clearTodos = useAppStore((state) => state.clearTodos)
  const [expanded, setExpanded] = useState(false)
  const contentId = useId()
  const tasks = useMemo(() => flattenTodos(phases), [phases])
  const groups = useMemo(() => {
    const built: { name: string; tasks: TodoTask[] }[] = []
    for (const task of tasks) {
      const tail = built[built.length - 1]
      if (tail !== undefined && tail.name === task.phase) tail.tasks.push(task)
      else built.push({ name: task.phase, tasks: [task] })
    }
    return built
  }, [tasks])
  if (tasks.length === 0) return null
  const progress = todoProgress(tasks, t)
  const currentShimmers = !expanded && progress.current !== undefined
  const showPhase = groups.length > 1
  return (
    <div className={clsx(css.todoDock, expanded && css.todoExpanded)} data-todo-dock>
      <div className={css.todoHead}>
        <span className={css.todoSymbol} aria-hidden>
          {progress.symbol}
        </span>
        <div className={css.todoCopy}>
          <span className={css.todoLabel}>{progress.label}</span>
          {progress.current !== undefined && (
            <span
              className={clsx(css.todoCurrent, currentShimmers && css.todoShimmer)}
              title={progress.current.content}
            >
              {progress.current.content}
            </span>
          )}
        </div>
        <button
          type="button"
          className={css.todoClear}
          aria-label={t('chat.todo.clear')}
          title={t('chat.todo.clear')}
          onClick={() => void clearTodos()}
        >
          <XIcon size={14} />
        </button>
        <button
          type="button"
          className={css.todoToggle}
          aria-label={expanded ? t('chat.todo.collapse') : t('chat.todo.expand')}
          title={expanded ? t('chat.todo.collapse') : t('chat.todo.expand')}
          aria-controls={contentId}
          aria-expanded={expanded}
          onClick={() => setExpanded((value) => !value)}
        >
          <ChevronDownIcon size={16} />
        </button>
      </div>
      <div id={contentId} className={css.todoContent} aria-hidden={!expanded}>
        <div className={css.todoClip}>
          <div className={css.todoList} role="list" tabIndex={expanded ? 0 : -1}>
            {groups.map((group, groupIndex) => (
              <Fragment key={`${groupIndex}:${group.name}`}>
                {showPhase && (
                  <div className={css.todoPhase} role="presentation">
                    {group.name}
                  </div>
                )}
                {group.tasks.map((task, index) => (
                  <TodoRow
                    key={`${groupIndex}:${index}:${task.content}`}
                    task={task}
                    shimmer={expanded}
                  />
                ))}
              </Fragment>
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}

function statusSymbol(status: TodoStatus): string {
  switch (status) {
    case 'in_progress':
      return '\u2022'
    case 'abandoned':
      return '\u2212'
    case 'blocked':
      return '!'
    default:
      return ''
  }
}

/* The header already names the running step while collapsed, and the list
 * stays mounted behind the disclosure, so the row shimmer is gated on the
 * list being open or the same text would sweep twice. */
function TodoRow({ task, shimmer }: { task: TodoTask; shimmer: boolean }) {
  const t = useT()
  const label = t(`chat.todo.status.${task.status}`)
  const working = shimmer && task.status === 'in_progress'
  return (
    <div className={css.todoRow} data-status={task.status} role="listitem">
      <span className={css.todoRowSymbol} role="img" aria-label={label} title={label}>
        {task.status === 'completed' ? <CheckIcon size={13} /> : statusSymbol(task.status)}
      </span>
      <span className={clsx(css.todoRowText, working && css.todoShimmer)} title={task.content}>
        {task.content}
      </span>
      {task.blocker !== '' && <span className={css.todoBlocker}>{task.blocker}</span>}
    </div>
  )
}

export function PendingDock() {
  const t = useT()
  const pending = useStatusStore((state) => state.status?.pending ?? NO_PENDING)
  const running = useStatusStore((state) => state.status?.running ?? false)
  const promotePending = useAppStore((state) => state.promotePending)
  const dequeuePending = useAppStore((state) => state.dequeuePending)
  const interruptPending = useAppStore((state) => state.interruptPending)
  const clearPending = useAppStore((state) => state.clearPending)
  if (pending.length === 0) return null
  const queued = queuedNewestFirst(pending)
  const steering = pending.filter((item) => item.lane === 'steer')
  return (
    <div className={css.pendingDock}>
      {steering.length > 0 && (
        <PendingGroup
          lane="steer"
          label={t('composer.steering')}
          items={steering}
          onClear={() => void clearPending()}
          rowActions={(item) => [
            {
              label: t('queue.interrupt'),
              onPress: () => void interruptPending(item.id),
            },
            { label: t('queue.dequeue'), onPress: () => void dequeuePending(item.id) },
          ]}
        />
      )}
      {queued.length > 0 && (
        <PendingGroup
          lane="queue"
          label={t('composer.queue')}
          items={queued}
          onClear={() => void clearPending()}
          rowActions={(item) => [
            ...(canPromotePending(item, running)
              ? [
                  {
                    label: t('queue.promote'),
                    onPress: () => void promotePending(item.id),
                  },
                ]
              : []),
            {
              label: t('queue.interrupt'),
              onPress: () => void interruptPending(item.id),
            },
            ...(item.images === 0
              ? [
                  {
                    label: t('queue.dequeue'),
                    onPress: () => void dequeuePending(item.id),
                  },
                ]
              : []),
          ]}
        />
      )}
    </div>
  )
}

interface PendingRowAction {
  label: string
  onPress(): void
}

/** One lane rendered row by row: every message keeps its own actions, so a
 * specific entry can be sent now or taken back without touching its siblings. */
function PendingGroup({
  lane,
  label,
  items,
  onClear,
  rowActions,
}: {
  lane: string
  label: string
  items: PendingMessage[]
  onClear: () => void
  rowActions(item: PendingMessage): PendingRowAction[]
}) {
  const t = useT()
  return (
    <div className={css.pendingGroup} data-lane={lane}>
      <div className={css.pendingHead}>
        <span className={css.pendingLabel}>
          {label} · {items.length}
        </span>
        <button type="button" className={css.pendingAction} onClick={onClear}>
          {t('queue.clear')}
        </button>
      </div>
      <ul className={css.pendingList}>
        {items.map((item, index) => (
          <li key={item.id} className={css.pendingRow}>
            <span className={css.pendingIndex}>{index + 1}.</span>
            <span className={css.pendingText} title={item.text}>
              {item.text}
            </span>
            <span className={css.pendingRowActions}>
              {rowActions(item).map((action) => (
                <button
                  key={action.label}
                  type="button"
                  className={css.pendingAction}
                  onClick={action.onPress}
                >
                  {action.label}
                </button>
              ))}
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}

/** Kernel follow-ups: the running turn answers them when it would stop.
 * They are not pending rows — the agent drains them mid-run and the message
 * lands in the transcript when delivered — so the dock only reports the count. */
export function ContinuingDock() {
  const t = useT()
  const continuing = useStatusStore((state) => state.status?.continuing ?? 0)
  const clearContinuations = useAppStore((state) => state.clearContinuations)
  if (continuing <= 0) return null
  return (
    <div className={css.pendingDock} data-continuing-dock>
      <div className={css.pendingGroup} data-lane="continue">
        <span className={css.pendingLabel}>
          {t('composer.continuing')} · {continuing}
        </span>
        <span className={css.pendingText}>{t('composer.continuingHint')}</span>
        <button
          type="button"
          className={css.pendingAction}
          onClick={() => void clearContinuations()}
        >
          {t('queue.clear')}
        </button>
      </div>
    </div>
  )
}

const CONTEXT_RING_RADIUS = 9
const CONTEXT_RING_CIRCUMFERENCE = 2 * Math.PI * CONTEXT_RING_RADIUS
// The card sits above the trigger with a small gap, so crossing it fires a
// leave/enter pair. A short grace keeps the card open while the pointer
// travels between the two.
const CONTEXT_CLOSE_DELAY_MS = 120

export function ContextMeter() {
  const t = useT()
  const status = useStatusStore((state) => state.status)
  const usageDisplay = useSettingsStore((state) => state.contextUsageDisplay)
  const [open, setOpen] = useState(false)
  const closeTimer = useRef<number | null>(null)
  const card = usePresence(open, PRESENCE_LEAVE_MS)
  const cardId = useId()
  const used = status?.context_used ?? null
  const window_ = status?.context_window ?? null
  const report = status?.context ?? null

  useEffect(
    () => () => {
      if (closeTimer.current !== null) window.clearTimeout(closeTimer.current)
    },
    [],
  )

  if (used === null || window_ === null || window_ <= 0 || used <= 0) return null
  const usedRatio = Math.min(1, used / window_)
  // pi colors capacity by what is left, so the warning keeps one meaning even
  // though the trigger's leading figure is configurable.
  const level = usedRatio >= 0.9 ? 'critical' : usedRatio >= 0.75 ? 'warning' : 'normal'
  const percent = Math.round(usedRatio * 100)
  const display = contextMeterView(usedRatio, usageDisplay)
  const openCard = () => {
    if (closeTimer.current !== null) window.clearTimeout(closeTimer.current)
    closeTimer.current = null
    setOpen(true)
  }
  const scheduleClose = () => {
    if (closeTimer.current !== null) window.clearTimeout(closeTimer.current)
    closeTimer.current = window.setTimeout(() => {
      closeTimer.current = null
      setOpen(false)
    }, CONTEXT_CLOSE_DELAY_MS)
  }
  const freePct = report !== null && report.window > 0 ? (report.free_tokens / report.window) * 100 : 0
  const totalLabel = `${report !== null && !report.measured ? '≈' : ''}${formatCompactTokens(
    report?.total_tokens ?? used,
  )}`
  return (
    <span
      className={css.contextMeterWrap}
      onPointerEnter={openCard}
      onPointerLeave={scheduleClose}
      onFocus={openCard}
      onBlur={scheduleClose}
      onKeyDown={(event) => {
        if (event.key === 'Escape') setOpen(false)
      }}
    >
      <span
        className={css.contextMeter}
        data-level={level}
        data-display={usageDisplay}
        data-testid="context-meter"
        tabIndex={0}
        aria-describedby={open && report !== null ? cardId : undefined}
        title={report === null ? `${t('usage.context')} ${used} / ${window_}` : undefined}
      >
        <svg className={css.contextRing} viewBox="0 0 24 24" aria-hidden>
          <circle className={css.contextRingTrack} cx="12" cy="12" r={CONTEXT_RING_RADIUS} />
          <circle
            className={css.contextRingProgress}
            cx="12"
            cy="12"
            r={CONTEXT_RING_RADIUS}
            strokeDasharray={CONTEXT_RING_CIRCUMFERENCE}
            strokeDashoffset={CONTEXT_RING_CIRCUMFERENCE * (1 - display.ratio)}
          />
        </svg>
        <span className={css.contextValue}>{display.percent}%</span>
      </span>
      {card.mounted && report !== null && (
        <div
          className={css.contextCard}
          id={cardId}
          role="tooltip"
          data-testid="context-card"
          data-state={card.state}
        >
          <div className={css.contextCardHead}>
            <strong className={css.contextCardHeadValue}>
              {t('context.spent', { tokens: totalLabel })}
            </strong>
            <strong className={css.contextCardHeadPercent}>{percent}%</strong>
          </div>
          <div className={css.contextCardWindow}>
            <span>{t('context.window')}</span>
            <strong>
              {formatCompactTokens(used)} / {formatCompactTokens(window_)}
            </strong>
          </div>
          <div className={css.contextCardRows}>
            {report.slices.map((slice) => (
              <div className={css.contextCardRow} key={slice.id} data-slice={slice.id}>
                <span className={css.contextCardLabel}>{dataLabel(t, `context.slice.${slice.id}`, slice.id)}</span>
                <span className={css.contextCardValue}>
                  ≈{formatCompactTokens(slice.tokens)} · {slice.pct.toFixed(1)}%
                </span>
              </div>
            ))}
            <div className={clsx(css.contextCardRow, css.contextCardFree)} data-slice="free">
              <span className={css.contextCardLabel}>{t('context.free')}</span>
              <span className={css.contextCardValue}>
                ≈{formatCompactTokens(report.free_tokens)} · {freePct.toFixed(1)}%
              </span>
            </div>
          </div>
          <div className={css.contextCardNote}>
            {t(report.measured ? 'context.noteMeasured' : 'context.noteEstimated')}
          </div>
        </div>
      )}
    </span>
  )
}
