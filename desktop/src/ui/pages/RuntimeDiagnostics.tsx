/** Runtime diagnostics & history inspector inside Settings -> About.
 *
 * Mounts the host/session RPC ops (`runs`, `usage`, `tools`, `metrics`,
 * `rewind`, `restore`) in a compact, read-only-first card stack reusing
 * existing SettingsPage styles and Lumen tokens (no visual redesign). */

import { useCallback, useEffect, useState } from 'react'
import { useAppStore } from '../../state/appStore'
import {
  applyRestore,
  fetchMetrics,
  fetchRestoreList,
  fetchRewind,
  fetchRuns,
  fetchTools,
  fetchUsage,
  type MetricsResult,
  type RestoreResult,
  type RewindResult,
  type RunsResult,
  type UsageResult,
} from '../../state/historyOps'
import type { ToolsResult } from '../../rpc/types'
import css from './SettingsPage.module.css'

export function RuntimeDiagnostics() {
  const [usage, setUsage] = useState<UsageResult | null>(null)
  const [tools, setTools] = useState<ToolsResult | null>(null)
  const [runs, setRuns] = useState<RunsResult | null>(null)
  const [metrics, setMetrics] = useState<MetricsResult | null>(null)
  const [rewind, setRewind] = useState<RewindResult | null>(null)
  const [restore, setRestore] = useState<RestoreResult | null>(null)
  const [armedRestore, setArmedRestore] = useState<string | null>(null)
  const [statusNote, setStatusNote] = useState<string | null>(null)

  const refresh = useCallback(async () => {
    const client = useAppStore.getState().client()
    const [u, t, r, m, rw, rs] = await Promise.allSettled([
      fetchUsage(client),
      fetchTools(client),
      fetchRuns(client, { limit: 10 }),
      fetchMetrics(client, 'history', 5),
      fetchRewind(client, 'status'),
      fetchRestoreList(client),
    ])
    if (u.status === 'fulfilled' && u.value.ok) setUsage(u.value)
    if (t.status === 'fulfilled' && t.value.ok) setTools(t.value)
    if (r.status === 'fulfilled' && r.value.ok) setRuns(r.value)
    if (m.status === 'fulfilled' && m.value.ok) setMetrics(m.value)
    if (rw.status === 'fulfilled' && rw.value.ok) setRewind(rw.value)
    if (rs.status === 'fulfilled' && rs.value.ok) setRestore(rs.value)
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const handleRestore = async (runId: string) => {
    if (armedRestore !== runId) {
      setArmedRestore(runId)
      setStatusNote(`Click Restore again to revert workspace files for run ${runId}.`)
      return
    }
    setArmedRestore(null)
    const client = useAppStore.getState().client()
    const res = await applyRestore(client, runId)
    if (res.ok) {
      setStatusNote(`Restored ${(res.restored ?? []).length} file(s) from run ${runId}.`)
      void refresh()
    } else {
      setStatusNote(`Restore failed: ${res.message ?? 'unknown error'}`)
    }
  }

  return (
    <section className={css.section} data-runtime-diagnostics>
      <div className={css.row}>
        <div className={css.rowText}>
          <div className={css.rowLabel}>Runtime Usage & Tools</div>
          <div className={css.rowHint}>
            {usage?.usage
              ? `in ${usage.usage.input ?? 0} · out ${usage.usage.output ?? 0} · cost $${(usage.usage.cost ?? 0).toFixed(4)}`
              : 'Usage unavailable'}
            {' · '}
            {tools?.tools ? `${tools.tools.length} active tools` : 'Tools unavailable'}
          </div>
        </div>
        <button type="button" className={css.actionBtn} onClick={() => void refresh()}>
          Refresh
        </button>
      </div>

      <div className={css.row}>
        <div className={css.rowText}>
          <div className={css.rowLabel}>Recent Runs Ledger</div>
          <div className={css.rowHint}>
            {runs?.runs && runs.runs.length > 0
              ? runs.runs
                  .slice(0, 5)
                  .map((r) => `${r.source ?? 'chat'} · ${r.status ?? '-'} · ${r.run_id ?? ''}`)
                  .join(' | ')
              : 'No runs recorded yet'}
          </div>
        </div>
      </div>

      <div className={css.row}>
        <div className={css.rowText}>
          <div className={css.rowLabel}>Metrics & Context Checkpoints</div>
          <div className={css.rowHint}>
            {metrics?.runs ? `${metrics.runs.length} recent metric rows` : 'Metrics ready'}
            {' · '}
            {rewind?.state?.active
              ? `Checkpoint active (${rewind.state.goal ?? 'unnamed'})`
              : 'No active context checkpoint'}
          </div>
        </div>
      </div>

      {restore?.runs && restore.runs.length > 0 && (
        <div className={css.row}>
          <div className={css.rowText}>
            <div className={css.rowLabel}>Workspace File Snapshots</div>
            <div className={css.rowHint}>
              {restore.runs.slice(0, 3).map((entry) => {
                const runId = String(entry.run_id ?? '')
                return (
                  <span key={runId}>
                    {runId} ({(entry.files ?? []).length} files){' '}
                    <button
                      type="button"
                      className={css.actionBtn}
                      onClick={() => void handleRestore(runId)}
                    >
                      {armedRestore === runId ? 'Confirm Restore' : 'Restore'}
                    </button>{' '}
                  </span>
                )
              })}
            </div>
          </div>
        </div>
      )}

      {statusNote && <div className={css.rowHint}>{statusNote}</div>}
    </section>
  )
}
