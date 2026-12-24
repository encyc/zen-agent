/** One turn's tool steps folded behind a single process row. Expanded by
 * default so the work a turn did is visible; the reader can fold it away. */

import { useState } from 'react'
import type { ToolNode } from '../../state/chatStore'
import { useT } from '../../i18n/locale'
import { formatDuration } from '../format'
import { ChevronRightIcon } from '../icons'
import { StateDot } from '../primitives'
import { BackgroundRow } from './BackgroundRow'
import { isBackgroundCard } from '../../state/chatStore'
import { ToolRowView } from './ToolRowView'
import css from './TurnProcess.module.css'

export interface TurnProcessProps {
  tools: ToolNode[]
  durationMs: number | null
  running: boolean
}

export function TurnProcess({ tools, durationMs, running }: TurnProcessProps) {
  const t = useT()
  const [open, setOpen] = useState(true)

  // One step is not "1 steps": the noun is a second catalog entry, so the
  // count can pick it without the sentence knowing the language's plural rule.
  const count = tools.length
  const unit = count === 1 ? t('turn.stepOne') : t('turn.stepOther')
  const label = running
    ? t('turn.running', { steps: count, unit })
    : durationMs === null
      ? t('turn.processedShort', { steps: count, unit })
      : t('turn.processed', { duration: formatDuration(durationMs), steps: count, unit })

  return (
    <div className={css.root} data-turn-process data-running={running || undefined}>
      <button
        type="button"
        className={css.header}
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        {running && <StateDot state="running" size={7} />}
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
