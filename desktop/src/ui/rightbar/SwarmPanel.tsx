/* eslint-disable jsx-a11y/no-noninteractive-tabindex */
/*
 * jsx-a11y/no-noninteractive-tabindex: the board scroll log is focusable on
 * purpose so keyboard users can scroll it.
 */
/** Coding Swarm first-class RightPanel tab: top bar with active counts and
 * lifecycle controls, collapsible roster with live status dots & transcript
 * drill-down, ordered Markdown board with @mention highlights, dirty worktree
 * confirmation banner, and @mention-autocompleting composer. */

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
import {
  activeMemberCounts,
  classifyBoardMessage,
  extractAtMentionQuery,
  filterMentionCandidates,
  formatBoardTime,
  highlightMentionsInHtml,
  insertMention,
  memberDotState,
  shortModelName,
  summarizeBoardMessage,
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

  const [rosterOpen, setRosterOpen] = useState(true)
  const [expandedSeqs, setExpandedSeqs] = useState<Set<number>>(() => new Set())
  const [draft, setDraft] = useState('')
  const [mentionTrigger, setMentionTrigger] = useState<MentionTrigger | null>(null)
  const [mentionIdx, setMentionIdx] = useState(0)

  useEffect(() => {
    setExpandedSeqs(new Set())
  }, [sessionPath])

  const inputRef = useRef<HTMLTextAreaElement | null>(null)
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const stickRef = useRef(true)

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

  const mentionCandidates = useMemo(
    () => (mentionTrigger === null ? [] : filterMentionCandidates(members, mentionTrigger.query)),
    [members, mentionTrigger],
  )

  useLayoutEffect(() => {
    const el = scrollRef.current
    if (el === null || !stickRef.current) return
    el.scrollTop = el.scrollHeight
  }, [messages.length])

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
      <div className={css.topBar}>
        <div className={css.titleBlock}>
          <span className={css.title} title={snapshot.title || t('swarm.defaultTitle')}>
            {snapshot.title || t('swarm.defaultTitle')}
          </span>
          <span className={css.summaryBadge} data-status={snapshot.status}>
            {isActive
              ? t('swarm.summary', { total: counts.alive, working: counts.working })
              : t('swarm.status.closed')}
          </span>
        </div>
        {isActive && (
          <div className={css.topActions}>
            <button
              type="button"
              className={css.actionBtn}
              disabled={busyAction !== null}
              onClick={() => void stopAll(client(), sessionPath)}
            >
              <StopIcon size={12} />
              <span>{t('swarm.action.stopAll')}</span>
            </button>
            <button
              type="button"
              className={css.dangerBtn}
              disabled={busyAction !== null}
              onClick={() => void closeSwarm(client(), sessionPath)}
            >
              <span>{t('swarm.action.close')}</span>
            </button>
          </div>
        )}
      </div>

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
              className={css.actionBtn}
              disabled={busyAction !== null}
              onClick={dismissDirtyConfirm}
            >
              {t('swarm.dirty.cancel')}
            </button>
            <button
              type="button"
              className={css.dangerBtn}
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

      <section className={css.rosterSection}>
        <button
          type="button"
          className={css.rosterToggle}
          aria-expanded={rosterOpen}
          onClick={() => setRosterOpen((open) => !open)}
        >
          {rosterOpen ? <ChevronDownIcon size={12} /> : <ChevronRightIcon size={12} />}
          <span>{t('swarm.roster.title', { count: members.length })}</span>
        </button>
        {rosterOpen && (
          <div className={css.rosterList}>
            {members.length === 0 ? (
              <p className={css.rosterEmpty}>{t('swarm.roster.empty')}</p>
            ) : (
              members.map((member) => (
                <RosterRow
                  key={member.name}
                  member={member}
                  canKill={isActive && member.state !== 'killed'}
                  busy={busyAction !== null}
                  onOpen={() => openMemberTranscript(member.name, sessionPath)}
                  onKill={() => void killMember(client(), member.name, sessionPath)}
                />
              ))
            )}
          </div>
        )}
      </section>

      <div className={css.boardBar}>
        <span className={css.boardTitle}>
          {t('swarm.board.title', { count: messages.length })}
        </span>
        {messages.some((m) => classifyBoardMessage(m) !== 'system') && (
          <button
            type="button"
            className={css.boardToggleBtn}
            onClick={() => {
              const expandable = messages
                .filter((m) => classifyBoardMessage(m) !== 'system')
                .map((m) => m.seq)
              const allExpanded =
                expandable.length > 0 && expandable.every((seq) => expandedSeqs.has(seq))
              setExpandedSeqs(allExpanded ? new Set() : new Set(expandable))
            }}
          >
            {messages
              .filter((m) => classifyBoardMessage(m) !== 'system')
              .every((m) => expandedSeqs.has(m.seq))
              ? t('swarm.board.collapseAll')
              : t('swarm.board.expandAll')}
          </button>
        )}
      </div>

      <div
        ref={scrollRef}
        className={css.board}
        role="log"
        aria-live="polite"
        tabIndex={0}
        onScroll={onBoardScroll}
      >
        {messages.length === 0 ? (
          <p className={css.empty}>{t('swarm.board.empty')}</p>
        ) : (
          messages.map((msg) => (
            <BoardRow
              key={msg.seq}
              message={msg}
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
          ))
        )}
      </div>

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

function RosterRow({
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
  return (
    <div className={css.memberRow} data-state={member.state}>
      <button
        type="button"
        className={css.memberMain}
        title={t('swarm.roster.openTranscript', { name: member.name })}
        onClick={onOpen}
      >
        <StateDot state={dot} size={7} />
        <span className={css.memberName}>{member.name}</span>
        <span className={css.memberState}>{stateLabel}</span>
        <span className={css.badge} title={member.model}>
          {shortModelName(member.model)}
        </span>
        <span className={css.badge}>{workspaceLabel}</span>
      </button>
      {canKill && (
        <button
          type="button"
          className={css.killBtn}
          aria-label={t('swarm.action.killLabel', { name: member.name })}
          title={t('swarm.action.killLabel', { name: member.name })}
          disabled={busy}
          onClick={onKill}
        >
          <XIcon size={11} />
        </button>
      )}
    </div>
  )
}

function BoardRow({
  message,
  expanded,
  onToggle,
}: {
  message: SwarmBoardMessage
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

  if (tone === 'system') {
    return (
      <div className={css.systemRow} data-kind="system">
        <span className={css.seq}>#{message.seq}</span>
        <span className={css.systemText}>{preview || message.text}</span>
        {timeLabel !== '' && <span className={css.time}>{timeLabel}</span>}
      </div>
    )
  }

  const authorKind =
    message.author === 'coordinator'
      ? 'coordinator'
      : message.author === 'user'
        ? 'user'
        : 'worker'

  const toneBadge =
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
      className={css.messageCard}
      data-tone={tone}
      data-expanded={expanded || undefined}
    >
      <button
        type="button"
        className={css.messageHeadBtn}
        aria-expanded={expanded}
        aria-label={expanded ? t('swarm.card.collapse') : t('swarm.card.expand')}
        onClick={onToggle}
      >
        <div className={css.messageHeadRow}>
          <span className={css.chevron}>
            {expanded ? <ChevronDownIcon size={11} /> : <ChevronRightIcon size={11} />}
          </span>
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
          <span className={css.headMeta}>
            {toneBadge !== null && (
              <span className={css.toneBadge} data-tone={tone}>
                {toneBadge}
              </span>
            )}
            {timeLabel !== '' && <span className={css.time}>{timeLabel}</span>}
          </span>
        </div>
        {!expanded && preview !== '' && (
          <div className={css.messagePreview}>{preview}</div>
        )}
      </button>
      {expanded && (
        <div
          className={css.messageBody}
          dangerouslySetInnerHTML={{ __html: html }}
        />
      )}
    </article>
  )
}
