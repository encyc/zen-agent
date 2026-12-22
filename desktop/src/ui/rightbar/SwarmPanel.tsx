/* eslint-disable jsx-a11y/no-noninteractive-tabindex */
/*
 * jsx-a11y/no-noninteractive-tabindex: the board scroll log is focusable on
 * purpose so keyboard users can scroll it.
 */
/** Coding Swarm RightPanel tab — Lumen "Dispatch Timeline" layout:
 * quiet header, compact horizontal crew pills (click to inspect live transcript),
 * filter + fold bar, vertical-rail collapsible event timeline where only
 * expanded cards elevate, dirty worktree confirmation, and @mention composer. */

import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type KeyboardEvent,
} from 'react'
import { useT } from '../../i18n/locale'
import type { SwarmBoardMessage, SwarmMemberRecord } from '../../rpc/types'
import { useAppStore } from '../../state/appStore'
import { useSessionStore } from '../../state/stores'
import { useSwarmStore } from '../../state/swarmStore'
import { markdownToHtmlWithRefs } from '../chat/markdown'
import {
  ChevronDownIcon,
  ChevronRightIcon,
  SendArrowUpIcon,
  StopIcon,
  XIcon,
} from '../icons'
import { StateDot } from '../primitives'
import { SwarmGraphView } from './SwarmGraphView'
import {
  activeMemberCounts,
  classifyBoardMessage,
  extractAtMentionQuery,
  filterBoardMessages,
  filterMentionCandidates,
  formatBoardTime,
  highlightMentionsInHtml,
  insertMention,
  memberDotState,
  memberTierBadge,
  memberTooltip,
  summarizeBoardMessage,
  type BoardFilter,
  type MentionTrigger,
} from './swarmViewHelpers'
import css from './SwarmPanel.module.css'

const STICK_PX = 80

export function SwarmPanel() {
  const t = useT()
  const sessionPath = useSessionStore((state) => state.currentPath)
  const snapshot = useSwarmStore((state) =>
    sessionPath !== null ? state.sessions[sessionPath] ?? null : null,
  )
  const dirtyConfirm = useSwarmStore((state) => state.dirtyConfirm)
  const busyAction = useSwarmStore((state) => state.busyAction)
  const error = useSwarmStore((state) => state.error)
  const loadSnapshot = useSwarmStore((state) => state.loadSnapshot)
  const postMessage = useSwarmStore((state) => state.postMessage)
  const stopAll = useSwarmStore((state) => state.stopAll)
  const killMember = useSwarmStore((state) => state.killMember)
  const closeSwarm = useSwarmStore((state) => state.closeSwarm)
  const confirmDirtyAction = useSwarmStore((state) => state.confirmDirtyAction)
  const dismissDirtyConfirm = useSwarmStore((state) => state.dismissDirtyConfirm)
  const openMemberTranscript = useSwarmStore((state) => state.openMemberTranscript)
  const clearError = useSwarmStore((state) => state.clearError)

  const [viewMode, setViewMode] = useState<'timeline' | 'graph'>('timeline')
  const [filter, setFilter] = useState<BoardFilter>('all')
  const [expandedSeqs, setExpandedSeqs] = useState<Set<number>>(() => new Set())
  const [draft, setDraft] = useState('')
  const [mentionTrigger, setMentionTrigger] = useState<MentionTrigger | null>(null)
  const [mentionIdx, setMentionIdx] = useState(0)

  const inputRef = useRef<HTMLTextAreaElement | null>(null)
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const stickRef = useRef(true)

  useEffect(() => {
    setExpandedSeqs(new Set())
    setFilter('all')
  }, [sessionPath])

  useEffect(() => {
    if (sessionPath === null || sessionPath === '' || snapshot !== null) return
    try {
      void loadSnapshot(useAppStore.getState().client(), sessionPath)
    } catch {
      // No RPC client yet.
    }
  }, [sessionPath, snapshot, loadSnapshot])

  const members = useMemo(() => snapshot?.members ?? [], [snapshot?.members])
  const messages = useMemo(() => snapshot?.messages ?? [], [snapshot?.messages])
  const isActive = snapshot?.status === 'active'
  const counts = useMemo(() => activeMemberCounts(members), [members])

  const toneCounts = useMemo(() => {
    let done = 0
    let err = 0
    for (const msg of messages) {
      const tone = classifyBoardMessage(msg)
      if (tone === 'done') done += 1
      else if (tone === 'error') err += 1
    }
    return { done, error: err }
  }, [messages])

  const visibleMessages = useMemo(
    () => filterBoardMessages(messages, filter),
    [messages, filter],
  )

  const expandableSeqs = useMemo(
    () =>
      visibleMessages
        .filter((m) => classifyBoardMessage(m) !== 'system')
        .map((m) => m.seq),
    [visibleMessages],
  )

  const allExpanded =
    expandableSeqs.length > 0 && expandableSeqs.every((seq) => expandedSeqs.has(seq))

  const mentionCandidates = useMemo(
    () => (mentionTrigger === null ? [] : filterMentionCandidates(members, mentionTrigger.query)),
    [members, mentionTrigger],
  )

  useLayoutEffect(() => {
    const el = scrollRef.current
    if (el === null || !stickRef.current) return
    el.scrollTop = el.scrollHeight
  }, [visibleMessages.length])

  if (snapshot === null || sessionPath === null) {
    return (
      <div className={css.root} data-testid="swarm-panel">
        <p className={css.empty}>{t('swarm.board.empty')}</p>
      </div>
    )
  }

  const client = () => useAppStore.getState().client()

  const onBoardScroll = () => {
    const el = scrollRef.current
    if (el === null) return
    stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < STICK_PX
  }

  const updateMentionState = (value: string, cursor: number) => {
    const trigger = extractAtMentionQuery(value, cursor)
    setMentionTrigger(trigger)
    setMentionIdx(0)
  }

  const onDraftChange = (event: ChangeEvent<HTMLTextAreaElement>) => {
    const value = event.target.value
    setDraft(value)
    updateMentionState(value, event.target.selectionStart ?? value.length)
  }

  const pickMention = (target: string) => {
    if (mentionTrigger === null) return
    const cursor = inputRef.current?.selectionStart ?? draft.length
    const next = insertMention(draft, cursor, mentionTrigger, target)
    setDraft(next.text)
    setMentionTrigger(null)
    setMentionIdx(0)
    requestAnimationFrame(() => {
      const el = inputRef.current
      if (el !== null) {
        el.focus()
        el.setSelectionRange(next.cursor, next.cursor)
      }
    })
  }

  const sendDraft = async () => {
    const text = draft.trim()
    if (text === '' || !isActive || busyAction !== null) return
    const ok = await postMessage(client(), text, sessionPath)
    if (ok) {
      setDraft('')
      setMentionTrigger(null)
      setMentionIdx(0)
    }
  }

  const onDraftKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (mentionTrigger !== null && mentionCandidates.length > 0) {
      if (event.key === 'ArrowDown') {
        event.preventDefault()
        setMentionIdx((idx) => (idx + 1) % mentionCandidates.length)
        return
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault()
        setMentionIdx((idx) => (idx - 1 + mentionCandidates.length) % mentionCandidates.length)
        return
      }
      if (event.key === 'Tab' || (event.key === 'Enter' && !event.shiftKey)) {
        event.preventDefault()
        const target = mentionCandidates[mentionIdx] ?? mentionCandidates[0]
        if (target !== undefined) pickMention(target)
        return
      }
      if (event.key === 'Escape') {
        event.preventDefault()
        setMentionTrigger(null)
        return
      }
    }
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      void sendDraft()
    }
  }

  return (
    <div className={css.root} data-testid="swarm-panel" data-status={snapshot.status}>
      <header className={css.header}>
        <div className={css.headerMain}>
          <span className={css.title} title={snapshot.title || t('swarm.defaultTitle')}>
            {snapshot.title || t('swarm.defaultTitle')}
          </span>
          <span className={css.liveMeta} data-active={isActive && counts.working > 0 || undefined}>
            {isActive
              ? t('swarm.summary', { total: counts.alive, working: counts.working })
              : t('swarm.status.closed')}
          </span>
        </div>
        {isActive && (
          <div className={css.headerActions}>
            <button
              type="button"
              className={css.ghostBtn}
              disabled={busyAction !== null}
              onClick={() => void stopAll(client(), sessionPath)}
            >
              <StopIcon size={11} />
              <span>{t('swarm.action.stopAll')}</span>
            </button>
            <button
              type="button"
              className={css.ghostDangerBtn}
              disabled={busyAction !== null}
              onClick={() => void closeSwarm(client(), sessionPath)}
            >
              <span>{t('swarm.action.close')}</span>
            </button>
          </div>
        )}
      </header>

      {error !== null && (
        <div className={css.errorBanner} role="alert">
          <span className={css.errorText}>{error}</span>
          <button
            type="button"
            className={css.iconBtn}
            aria-label={t('panel.close')}
            onClick={clearError}
          >
            <XIcon size={12} />
          </button>
        </div>
      )}

      {dirtyConfirm !== null && dirtyConfirm.sessionPath === sessionPath && (
        <div className={css.dirtyDialog} role="alertdialog" aria-label={t('swarm.dirty.title')}>
          <div className={css.dirtyTitle}>{t('swarm.dirty.title')}</div>
          <p className={css.dirtyDesc}>
            {dirtyConfirm.action === 'kill_member' && dirtyConfirm.memberName
              ? t('swarm.dirty.killDesc', { name: dirtyConfirm.memberName })
              : t('swarm.dirty.closeDesc')}
          </p>
          {dirtyConfirm.unmergedCommits > 0 && (
            <div className={css.dirtyMeta}>
              {t('swarm.dirty.unmerged', { count: dirtyConfirm.unmergedCommits })}
            </div>
          )}
          {dirtyConfirm.diffStat !== '' && (
            <pre className={css.dirtyStat}>{dirtyConfirm.diffStat}</pre>
          )}
          {dirtyConfirm.changedFiles.length > 0 && (
            <ul className={css.dirtyFiles}>
              {dirtyConfirm.changedFiles.map((file) => (
                <li key={file}>{file}</li>
              ))}
            </ul>
          )}
          {dirtyConfirm.unmergedCommits === 0 &&
            !dirtyConfirm.diffStat &&
            dirtyConfirm.changedFiles.length === 0 &&
            dirtyConfirm.message && (
              <p className={css.dirtyDesc}>{dirtyConfirm.message}</p>
            )}
          <div className={css.dirtyActions}>
            <button
              type="button"
              className={css.ghostBtn}
              disabled={busyAction !== null}
              onClick={dismissDirtyConfirm}
            >
              {t('swarm.dirty.cancel')}
            </button>
            <button
              type="button"
              className={css.ghostDangerBtn}
              disabled={busyAction !== null}
              onClick={() => void confirmDirtyAction(client())}
            >
              {dirtyConfirm.action === 'close'
                ? t('swarm.dirty.forceClose')
                : t('swarm.dirty.force')}
            </button>
          </div>
        </div>
      )}

      <section className={css.crewStrip} aria-label={t('swarm.roster.title', { count: members.length })}>
        {members.length === 0 ? (
          <p className={css.crewEmpty}>{t('swarm.roster.empty')}</p>
        ) : (
          <div className={css.crewPills}>
            {members.map((member) => (
              <CrewPill
                key={member.name}
                member={member}
                canKill={isActive && member.state !== 'killed'}
                busy={busyAction !== null}
                onOpen={() => openMemberTranscript(member.name, sessionPath)}
                onKill={() => void killMember(client(), member.name, sessionPath)}
              />
            ))}
          </div>
        )}
      </section>

      <div className={css.toolbar}>
        {viewMode === 'timeline' ? (
          <div className={css.filterGroup} role="tablist" aria-label={t('swarm.board.title', { count: messages.length })}>
            <button
              type="button"
              role="tab"
              aria-selected={filter === 'all'}
              className={css.filterTab}
              data-active={filter === 'all' || undefined}
              onClick={() => setFilter('all')}
            >
              <span>{t('swarm.filter.all')}</span>
              <span className={css.filterCount}>{messages.length}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={filter === 'done'}
              className={css.filterTab}
              data-active={filter === 'done' || undefined}
              onClick={() => setFilter('done')}
            >
              <span>{t('swarm.filter.done')}</span>
              {toneCounts.done > 0 && <span className={css.filterCount}>{toneCounts.done}</span>}
            </button>
            {toneCounts.error > 0 && (
              <button
                type="button"
                role="tab"
                aria-selected={filter === 'error'}
                className={css.filterTab}
                data-active={filter === 'error' || undefined}
                data-tone="error"
                onClick={() => setFilter('error')}
              >
                <span>{t('swarm.filter.error')}</span>
                <span className={css.filterCount}>{toneCounts.error}</span>
              </button>
            )}
          </div>
        ) : (
          <span className={css.toolbarSpacer} />
        )}
        <div className={css.toolbarRight}>
          {viewMode === 'timeline' && expandableSeqs.length > 0 && (
            <button
              type="button"
              className={css.foldAllBtn}
              onClick={() =>
                setExpandedSeqs(allExpanded ? new Set() : new Set(expandableSeqs))
              }
            >
              {allExpanded ? t('swarm.board.collapseAll') : t('swarm.board.expandAll')}
            </button>
          )}
          <div className={css.viewSwitch} role="tablist" aria-label="Swarm view">
            <button
              type="button"
              role="tab"
              aria-selected={viewMode === 'timeline'}
              className={css.viewSwitchBtn}
              data-active={viewMode === 'timeline' || undefined}
              onClick={() => setViewMode('timeline')}
            >
              {t('swarm.view.timeline')}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={viewMode === 'graph'}
              className={css.viewSwitchBtn}
              data-active={viewMode === 'graph' || undefined}
              onClick={() => setViewMode('graph')}
            >
              {t('swarm.view.graph')}
            </button>
          </div>
        </div>
      </div>

      {viewMode === 'graph' ? (
        <SwarmGraphView
          members={members}
          messages={messages}
          isActive={isActive}
          busy={busyAction !== null}
          onOpenMember={(name) => openMemberTranscript(name, sessionPath)}
          onMentionMember={(name) => {
            const prefix = `@${name} `
            setDraft((prev) => (prev.startsWith(prefix) ? prev : `${prefix}${prev}`))
            requestAnimationFrame(() => {
              const el = inputRef.current
              if (el !== null) {
                el.focus()
                el.setSelectionRange(el.value.length, el.value.length)
              }
            })
          }}
          onKillMember={(name) => void killMember(client(), name, sessionPath)}
        />
      ) : (
        <div
          ref={scrollRef}
          className={css.timeline}
          role="log"
          aria-live="polite"
          tabIndex={0}
          onScroll={onBoardScroll}
        >
          {visibleMessages.length === 0 ? (
            <p className={css.empty}>
              {messages.length === 0
                ? t('swarm.board.empty')
                : t('swarm.board.emptyFiltered')}
            </p>
          ) : (
            <div className={css.railList}>
              {visibleMessages.map((msg, idx) => (
                <TimelineItem
                  key={msg.seq}
                  message={msg}
                  isLast={idx === visibleMessages.length - 1}
                  expanded={expandedSeqs.has(msg.seq)}
                  onToggle={() =>
                    setExpandedSeqs((prev) => {
                      const next = new Set(prev)
                      if (next.has(msg.seq)) next.delete(msg.seq)
                      else next.add(msg.seq)
                      return next
                    })
                  }
                />
              ))}
            </div>
          )}
        </div>
      )}

      {isActive ? (
        <div className={css.composerWrap}>
          {mentionTrigger !== null && mentionCandidates.length > 0 && (
            <div
              className={css.mentionMenu}
              role="listbox"
              aria-label={t('swarm.composer.mentionMenu')}
            >
              {mentionCandidates.map((name, idx) => (
                <button
                  key={name}
                  type="button"
                  role="option"
                  aria-selected={idx === mentionIdx}
                  className={css.mentionOption}
                  data-active={idx === mentionIdx || undefined}
                  onMouseDown={(event) => {
                    event.preventDefault()
                    pickMention(name)
                  }}
                >
                  @{name}
                </button>
              ))}
            </div>
          )}
          <div className={css.composer}>
            <textarea
              ref={inputRef}
              className={css.input}
              rows={2}
              value={draft}
              placeholder={t('swarm.composer.placeholder')}
              onChange={onDraftChange}
              onKeyDown={onDraftKeyDown}
            />
            <button
              type="button"
              className={css.sendBtn}
              aria-label={t('swarm.composer.send')}
              title={t('swarm.composer.send')}
              disabled={draft.trim() === '' || busyAction !== null}
              onClick={() => void sendDraft()}
            >
              <SendArrowUpIcon size={14} />
            </button>
          </div>
        </div>
      ) : (
        <footer className={css.readonlyFooter}>{t('swarm.board.readonly')}</footer>
      )}
    </div>
  )
}

function CrewPill({
  member,
  canKill,
  busy,
  onOpen,
  onKill,
}: {
  member: SwarmMemberRecord
  canKill: boolean
  busy: boolean
  onOpen(): void
  onKill(): void
}) {
  const t = useT()
  const dot = memberDotState(member.state)
  const stateLabel = t(`swarm.state.${member.state}`)
  const workspaceLabel = t(`swarm.workspace.${member.workspace}`)
  const tierLabel = memberTierBadge(member)
  const tooltip = memberTooltip(member, stateLabel, workspaceLabel)

  return (
    <div className={css.crewPill} data-state={member.state}>
      <button
        type="button"
        className={css.crewPillMain}
        title={tooltip}
        onClick={onOpen}
      >
        <StateDot state={dot} size={6} />
        <span className={css.crewName}>{member.name}</span>
        {tierLabel !== '' && <span className={css.crewTier}>{tierLabel}</span>}
        {member.workspace !== 'inherit' && (
          <span className={css.crewWs}>{workspaceLabel}</span>
        )}
      </button>
      {canKill && (
        <button
          type="button"
          className={css.crewKillBtn}
          aria-label={t('swarm.action.killLabel', { name: member.name })}
          title={t('swarm.action.killLabel', { name: member.name })}
          disabled={busy}
          onClick={onKill}
        >
          <XIcon size={10} />
        </button>
      )}
    </div>
  )
}

function TimelineItem({
  message,
  isLast,
  expanded,
  onToggle,
}: {
  message: SwarmBoardMessage
  isLast: boolean
  expanded: boolean
  onToggle(): void
}) {
  const t = useT()
  const copy = t('chat.copy')
  const copied = t('chat.copied')
  const tone = classifyBoardMessage(message)
  const preview = useMemo(() => summarizeBoardMessage(message.text), [message.text])
  const timeLabel = useMemo(() => formatBoardTime(message.ts), [message.ts])
  const html = useMemo(() => {
    if (!expanded) return ''
    const rendered = markdownToHtmlWithRefs(message.text, { copy, copied })
    return highlightMentionsInHtml(rendered.html, message.mentions)
  }, [expanded, message.text, message.mentions, copy, copied])

  const authorKind =
    message.author === 'coordinator'
      ? 'coordinator'
      : message.author === 'user'
        ? 'user'
        : 'worker'

  const toneLabel =
    tone === 'brief'
      ? t('swarm.card.brief')
      : tone === 'done'
        ? t('swarm.card.done')
        : tone === 'error'
          ? t('swarm.card.error')
          : null

  const targets = message.mentions.slice(0, 3)
  const extraTargets = message.mentions.length - targets.length

  return (
    <article
      className={css.railItem}
      data-tone={tone}
      data-expanded={expanded || undefined}
      data-last={isLast || undefined}
    >
      <div className={css.railTrack} aria-hidden>
        <span className={css.railNode} data-tone={tone} />
        {!isLast && <span className={css.railLine} />}
      </div>

      {tone === 'system' ? (
        <div className={css.systemEntry}>
          <span className={css.seq}>#{message.seq}</span>
          <span className={css.systemText}>{preview || message.text}</span>
          {timeLabel !== '' && <span className={css.time}>{timeLabel}</span>}
        </div>
      ) : (
        <div className={css.cardShell} data-expanded={expanded || undefined} data-tone={tone}>
          <button
            type="button"
            className={css.cardHead}
            aria-expanded={expanded}
            aria-label={expanded ? t('swarm.card.collapse') : t('swarm.card.expand')}
            onClick={onToggle}
          >
            <div className={css.cardHeadTop}>
              <span className={css.seq}>#{message.seq}</span>
              <span className={css.author} data-author-kind={authorKind}>
                {message.author}
              </span>
              {targets.length > 0 && (
                <span className={css.route}>
                  <span className={css.routeArrow} aria-hidden>
                    →
                  </span>
                  {targets.map((target) => (
                    <span key={target} className={css.routeTarget}>
                      @{target}
                    </span>
                  ))}
                  {extraTargets > 0 && (
                    <span className={css.routeMore}>+{extraTargets}</span>
                  )}
                </span>
              )}
              <span className={css.headRight}>
                {toneLabel !== null && (
                  <span className={css.toneTag} data-tone={tone}>
                    {toneLabel}
                  </span>
                )}
                {timeLabel !== '' && <span className={css.time}>{timeLabel}</span>}
                <span className={css.chevron}>
                  {expanded ? <ChevronDownIcon size={11} /> : <ChevronRightIcon size={11} />}
                </span>
              </span>
            </div>
            {!expanded && preview !== '' && (
              <div className={css.cardPreview}>{preview}</div>
            )}
          </button>
          {expanded && (
            <div
              className={css.cardBody}
              dangerouslySetInnerHTML={{ __html: html }}
            />
          )}
        </div>
      )}
    </article>
  )
}
