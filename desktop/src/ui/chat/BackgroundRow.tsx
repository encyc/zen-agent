/** One finished background job's result, drawn as a work step.
 *
 * A job that finishes after the turn ended is injected into the transcript,
 * not spoken by anyone: it arrives as a user row but must never read like one.
 * It is a step the turn did not wait for, so it sits in the process group with
 * the other steps and folds away with them — a log tail, not a message. */

import { useState } from 'react'
import { isBackgroundRunning } from '../../state/chatStore'
import type { ToolNode } from '../../state/chatStore'
import { useT } from '../../i18n/locale'
import { clipTail, textLength } from '../../shared/text.ts'
import { StateDot } from '../primitives'
import { CheckIcon, ChevronRightIcon, TerminalIcon, WarningIcon } from '../icons'
import css from './BackgroundRow.module.css'

const OUTPUT_MAX_CHARS = 8000

export const BackgroundRow = ({ node }: { node: ToolNode }) => {
  const t = useT()
  const [open, setOpen] = useState(false)
  const details = node.details ?? {}
  // A merged card keeps the dispatch tool's args, so the job identity may live
  // in either place: `details` once the result folded in, `args` for an orphan.
  const job =
    (typeof details.background_job === 'string' && details.background_job) ||
    (typeof node.args.job === 'string' && node.args.job) ||
    (typeof details.job_id === 'string' && details.job_id) ||
    (typeof details.subagent_id === 'string' && details.subagent_id) ||
    ''
  const meta =
    (typeof details.background_meta === 'string' && details.background_meta) ||
    (typeof node.args.meta === 'string' && node.args.meta) ||
    ''
  // Still running: the dispatch card, before any result folded into it.
  const running = isBackgroundRunning(node)
  const failed = node.state === 'error' || node.state === 'interrupted'
  const body = node.resultText
    ? `${textLength(node.resultText) > OUTPUT_MAX_CHARS ? '…\n' : ''}${clipTail(
        node.resultText,
        OUTPUT_MAX_CHARS,
      )}`
    : ''

  return (
    <div className={css.root} data-state={node.state} data-background-result>
      <button
        type="button"
        className={css.header}
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        <TerminalIcon size={13} className={css.icon} />
        <span className={css.label}>{t('panel.overview.jobs')}</span>
        <span className={css.job}>{job}</span>
        {running ? (
          <span className={css.state}>
            <StateDot state="running" size={7} />
            {t('tool.running')}
          </span>
        ) : (
          <span className={css.state} data-failed={failed || undefined}>
            {failed ? <WarningIcon size={11} /> : <CheckIcon size={11} />}
            {failed ? t('panel.subagentStatus.error') : t('panel.subagentStatus.ok')}
          </span>
        )}
        {meta !== '' && <span className={css.meta}>{meta}</span>}
        <span className={css.chevron} data-open={open || undefined} aria-hidden>
          <ChevronRightIcon size={11} />
        </span>
      </button>
      {open && (
        <pre className={css.output} data-empty={!body}>
          {body === '' ? t('goal.panel.none') : body}
        </pre>
      )}
    </div>
  )
}
