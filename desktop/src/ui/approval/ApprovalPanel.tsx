/** Approval panel — dsh ApprovalPanel: sits above the composer, which stays
 * mounted and usable. Buttons Allow once / Always / Reject; Enter allows, Esc
 * rejects; risky requests surface target + reason. */

import { useEffect, useMemo, useRef, useState } from 'react'
import { useAppStore } from '../../state/appStore'
import { useApprovalStore, useSessionStore } from '../../state/stores'
import { pendingForProject } from '../../state/pendingProject'
import { useT } from '../../i18n/locale'
import { StateDot } from '../primitives'
import { DiffBlock } from '../rightbar/DiffBlock'
import { inertProps, usePresence, PRESENCE_LEAVE_MS } from '../presence'
import { parseApprovalPreview, swarmApprovalMember } from './approvalPreview'
import css from './ApprovalPanel.module.css'

export function ApprovalPanel() {
  const queue = useApprovalStore((state) => state.queue)
  const project = useAppStore((state) => state.project)
  const session = useSessionStore((state) => state.currentPath)
  const approve = useAppStore((state) => state.approve)
  const t = useT()
  const approval = pendingForProject(queue, project, session)[0]
  const answered = useRef(false)
  const [busy, setBusy] = useState(false)
  const [showRaw, setShowRaw] = useState(false)
  const presence = usePresence(approval !== undefined, PRESENCE_LEAVE_MS)
  // The queue drops the request the moment it is answered; the exit frame is
  // painted from the last live one so the card does not blank out mid-fade.
  const lastApproval = useRef(approval)
  if (approval !== undefined) lastApproval.current = approval
  const shown = approval ?? lastApproval.current
  const preview = useMemo(
    () => (shown === undefined ? null : parseApprovalPreview(shown.toolName, shown.args)),
    [shown],
  )

  useEffect(() => {
    // Reset only when a NEW request arrives. The queue emptying means the
    // answer was consumed, and the exit frame has to keep `busy` so the buttons
    // stay disabled while the card fades out.
    if (approval === undefined) return
    answered.current = false
    setBusy(false)
    setShowRaw(false)
  // eslint-disable-next-line react-hooks/exhaustive-deps -- resets only when a NEW request id arrives, so the id is the key rather than the object
  }, [approval?.requestId])

  useEffect(() => {
    if (approval === undefined) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (answered.current) return
      const target = event.target as Element | null
      if (target !== null && target.closest('input, textarea, select, [contenteditable]') !== null) return
      if (event.key === 'Enter') {
        if (target !== null && target.closest('button, a, [role="button"]') !== null) return
        event.preventDefault()
        answer('allow')
      } else if (event.key === 'Escape') {
        event.preventDefault()
        answer('deny')
      }
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
    // eslint-disable-next-line react-hooks/exhaustive-deps -- answer is rebuilt every render so it can read the live busy/shown
  }, [approval])

  if (!presence.mounted || shown === undefined || preview === null) return null

  const answer = (decision: 'allow' | 'always' | 'deny') => {
    if (answered.current || busy) return
    answered.current = true
    setBusy(true)
    // Rejecting one request must not abort the run: the tool result comes
    // back as an error and the model reacts (same as the TUI's [n]).
    void approve(shown.requestId, decision)
  }

  const swarmMember = swarmApprovalMember(shown.agentId)

  return (
    <div
      className={css.root}
      data-approval
      data-state={presence.state}
      {...inertProps(presence.state === 'closed')}
    >
      <div className={css.card}>
        <div className={css.strip}>
          <StateDot state="warning" />
          <span>{t('approval.waiting')}</span>
          {swarmMember !== null && (
            <span className={css.agentBadge} data-swarm-member={swarmMember}>
              {t('swarm.approval.source', { name: swarmMember })}
            </span>
          )}
          <span className={css.hint}>{t('approval.hint')}</span>
        </div>
        <div className={css.body} data-selectable>
          <div className={css.headline}>
            {shown.reason ??
              t('approval.escalation', { toolName: shown.toolName })}
          </div>
          <div className={css.command}>
            <div className={css.commandHead}>
              <span className={css.toolName}>{shown.toolName}</span>
              {preview.rawPretty !== null && (
                <button
                  type="button"
                  className={css.rawToggle}
                  onClick={() => setShowRaw((value) => !value)}
                >
                  {showRaw ? t('approval.hideArgs') : t('approval.showArgs')}
                </button>
              )}
            </div>
            <span className={css.toolArgs}>{preview.summary}</span>
            {preview.diff !== null && (
              <div className={css.diffWrap} data-approval-diff>
                <DiffBlock diff={preview.diff} wrap />
              </div>
            )}
            {preview.diffTruncated && (
              <div className={css.diffNotice}>{t('approval.previewTruncated')}</div>
            )}
            {showRaw && preview.rawPretty !== null && (
              <pre className={css.rawArgs}>{preview.rawPretty}</pre>
            )}
          </div>
        </div>
        {(shown.argsTruncated || (shown.risk !== null && shown.risk !== '')) && (
          <div className={css.warnings}>
            {shown.argsTruncated && (
              <div className={css.risk}>{t('approval.truncated')}</div>
            )}
            {shown.risk !== null && shown.risk !== '' && (
              <div className={css.risk}>
                {shown.risk}
                {shown.target !== null ? ` · ${shown.target}` : ''}
              </div>
            )}
          </div>
        )}
        <div className={css.actionRow}>
          <button
            type="button"
            className={css.reject}
            disabled={busy}
            onClick={() => answer('deny')}
          >
            {t('approval.reject')}
          </button>
          {shown.target !== null && shown.target !== '' && (
            <button
              type="button"
              className={css.always}
              disabled={busy}
              onClick={() => answer('always')}
            >
              {t('approval.always')}
            </button>
          )}
          <button
            type="button"
            className={css.allow}
            disabled={busy}
            onClick={() => answer('allow')}
          >
            {t('approval.allowOnce')}
          </button>
        </div>
      </div>
    </div>
  )
}
