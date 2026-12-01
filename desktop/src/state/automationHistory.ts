/** The run history's pure rows: the live round pinned first, the finished
 * ones newest first, with locale-resolved words (node --test pins them). */

import type { AutomationRunView } from '../rpc/types.ts'
import type { MessageKey } from '../i18n/messages.ts'

export interface HistoryRow {
  runId: string
  runNumber: number
  session: string
  startedAt: number
  live: boolean
  trigger: string
  status: string
  /** The wire status, kept raw: the row's colour is a state, not a word. */
  rawStatus: string
  error: string | null
  cost: number
  durationMs: number | null
}

const TRIGGER_KEYS: Record<string, MessageKey> = {
  schedule: 'automations.trigger.schedule',
  catchup: 'automations.trigger.catchup',
  manual: 'automations.trigger.manual',
}

const STATUS_KEYS: Record<string, MessageKey> = {
  done: 'automations.status.done',
  failed: 'automations.failed',
  stopped: 'automations.status.stopped',
  timeout: 'automations.status.timeout',
  interrupted: 'automations.status.interrupted',
  running: 'automations.running',
}

/** The live round is always the first row; everything else sorts newest
 * first by startedAt. */
export function historyRows(
  runs: AutomationRunView[],
  live: AutomationRunView | null,
  locale: 'zh' | 'en',
  _now: number,
): HistoryRow[] {
  const word = (key: string) =>
    // The pure function must not need React; it resolves through the same
    // words the components use (node --test pins them).
    locale === 'zh' ? zhWords[key] ?? key : enWords[key] ?? key
  const rest = runs
    .filter((row) => live === null || row.runId !== live.runId)
    .sort((a, b) => b.startedAt - a.startedAt)
  const ordered = live !== null ? [live, ...rest] : rest
  return ordered.map((row) => ({
    runId: row.runId,
    runNumber: row.runNumber,
    session: row.session,
    startedAt: row.startedAt,
    live: live !== null && row.runId === live.runId,
    trigger: word(TRIGGER_KEYS[row.trigger] ?? ''),
    status: word(STATUS_KEYS[row.status] ?? ''),
    rawStatus: row.status,
    error: row.error,
    cost: row.cost,
    durationMs: row.durationMs,
  }))
}

/** The words the pure rows carry (locale-resolved at build of the rows). */
const zhWords: Record<string, string> = {
  'automations.trigger.schedule': '计划',
  'automations.trigger.catchup': '补跑',
  'automations.trigger.manual': '手动',
  'automations.status.done': '完成',
  'automations.status.stopped': '已停止',
  'automations.status.timeout': '超时',
  'automations.status.interrupted': '已中断',
  'automations.failed': '失败',
  'automations.running': '运行中',
}
const enWords: Record<string, string> = {
  'automations.trigger.schedule': 'schedule',
  'automations.trigger.catchup': 'catch-up',
  'automations.trigger.manual': 'manual',
  'automations.status.done': 'Done',
  'automations.status.stopped': 'Stopped',
  'automations.status.timeout': 'Timeout',
  'automations.status.interrupted': 'Interrupted',
  'automations.failed': 'Failed',
  'automations.running': 'Running',
}


/** The catalog key for a round's ending (the profile's last-result block and
 * its vitals use the same words as the history table). */
export function runStatusKey(status: string): MessageKey {
  return STATUS_KEYS[status] ?? 'automations.failed'
}

export { TRIGGER_KEYS, STATUS_KEYS }
