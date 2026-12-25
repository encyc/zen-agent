/** One turn's tool steps folded behind a single process row. Expanded by
 * default so the work a turn did is visible; the reader can fold it away. */

import { useState } from 'react'
import type { ToolNode } from '../../state/chatStore'
import { useT, type MessageKey } from '../../i18n/locale'
import { formatDuration } from '../format'
import { ChevronRightIcon } from '../icons'
import { activeTool, agentPhase, type AgentPhase } from '../agentPhase'
import { VitalsMark } from '../VitalsMark'
import { BackgroundRow } from './BackgroundRow'
import { isBackgroundCard } from '../../state/chatStore'
import { ToolRowView } from './ToolRowView'
import css from './TurnProcess.module.css'

export interface TurnProcessProps {
  tools: ToolNode[]
  durationMs: number | null
  running: boolean
}

const PHASE_LABEL = {
  // The thinking phase speaks the shell's existing word for it.
  thinking: 'status.thinking',
  gathering: 'turn.phase.gathering',
  editing: 'turn.phase.editing',
  executing: 'turn.phase.executing',
} satisfies Record<AgentPhase, MessageKey>

export function TurnProcess({ tools, durationMs, running }: TurnProcessProps) {
  const t = useT()
  const [open, setOpen] = useState(true)

  // One step is not "1 steps": the noun is a second catalog entry, so the
  // count can pick it without the sentence knowing the language's plural rule.
  const count = tools.length
  const unit = count === 1 ? t('turn.stepOne') : t('turn.stepOther')
  // While the turn runs, the row says what kind of thing is happening, read
  // from the tool that is active now — "Reading", "Editing", "Running" —
  // rather than the one word "Working" that was true of all of them.
  const phase = running ? agentPhase(activeTool(tools)) : null
  const label =
    phase !== null
      ? t('turn.running', { phase: t(PHASE_LABEL[phase]), steps: count, unit })
      : durationMs === null
        ? t('turn.processedShort', { steps: count, unit })
        : t('turn.processed', { duration: formatDuration(durationMs), steps: count, unit })

  return (
    <div
      className={css.root}
      data-turn-process
      data-running={running || undefined}
      data-phase={phase ?? undefined}
    >
      <button
        type="button"
        className={css.header}
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        {phase !== null && <VitalsMark size={14} phase={phase} />}
        <span className={css.label}>{label}</span>
        <span className={css.chevron} data-open={open || undefined} aria-hidden>
          <ChevronRightIcon size={11} />
        </span>
      </button>
      {open && (
        <div className={css.body}>
          {tools.map((tool) =>
            isBackgroundCard(tool) ? (
              <BackgroundRow key={tool.id} node={tool} />
            ) : (
              <ToolRowView key={tool.id} node={tool} />
            ),
          )}
        </div>
      )}
    </div>
  )
}
