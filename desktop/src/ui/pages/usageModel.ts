/** Pure transforms for the Usage page: token formatting, heatmap grid and
 * color levels, trend series and model breakdown. No React, no RPC — the
 * node test suite runs these directly. */

import type { UsageDailyActivity, UsageDailyModelRow } from '../../rpc/wire.gen.ts'

export type HeatmapMode = 'daily' | 'weekly' | 'cumulative'

export interface HeatmapCell {
  date: string
  tokens: number
  calls: number
  displayValue: number
  level: 0 | 1 | 2 | 3 | 4
}

export interface HeatmapGrid {
  weeks: HeatmapCell[][]
  monthLabels: { col: number; month: number }[]
}

export interface ModelBreakdownRow {
  model: string
  calls: number
  input: number
  output: number
  cache_read: number
  cache_write: number
  total: number
  share: number
}

/** Compact token count: zh 万/亿, en K/M/B, plain below the first scale. */
export function formatCompactTokens(value: number, locale: 'zh' | 'en'): string {
  const round1 = (n: number): string => String(Math.round(n * 10) / 10)
  if (locale === 'zh') {
    if (value >= 1e8) return `${round1(value / 1e8)} 亿`
    if (value >= 1e4) return `${round1(value / 1e4)} 万`
    return String(value)
  }
  if (value >= 1e9) return `${round1(value / 1e9)}B`
  if (value >= 1e6) return `${round1(value / 1e6)}M`
  if (value >= 1e3) return `${round1(value / 1e3)}K`
  return String(value)
}

function parseIso(iso: string): Date {
  const [y, m, d] = iso.split('-').map(Number)
  return new Date(y, (m ?? 1) - 1, d ?? 1)
}

function toIso(date: Date): string {
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${date.getFullYear()}-${month}-${day}`
}

/** The `days` local calendar days ending at `todayIso`, oldest first. */
export function windowDates(todayIso: string, days: number): string[] {
  const end = parseIso(todayIso)
  const out: string[] = []
  for (let i = days - 1; i >= 0; i--) {
    const d = new Date(end)
    d.setDate(d.getDate() - i)
    out.push(toIso(d))
  }
  return out
}

/** Today in the local timezone as `YYYY-MM-DD` (the ledger's day boundary). */
export function localTodayIso(): string {
  return toIso(new Date())
}

/** Day of week for an ISO date: 0=Sunday..6=Saturday (the heatmap row order). */
export function weekdayOf(iso: string): number {
  return parseIso(iso).getDay()
}

/** Quantize positive values to 1..4 by their own quartiles; 0 stays 0. */
function levelFn(values: number[]): (v: number) => 0 | 1 | 2 | 3 | 4 {
  const nonzero = values.filter((v) => v > 0).sort((a, b) => a - b)
  if (nonzero.length === 0) return () => 0
  const quantile = (p: number): number => nonzero[Math.min(nonzero.length - 1, Math.floor(p * nonzero.length))]
  const [q1, q2, q3] = [quantile(0.25), quantile(0.5), quantile(0.75)]
  return (v) => (v <= 0 ? 0 : v <= q1 ? 1 : v <= q2 ? 2 : v <= q3 ? 3 : 4)
}

const padCell: HeatmapCell = { date: '', tokens: 0, calls: 0, displayValue: 0, level: 0 }

export function buildHeatmapGrid(activity: UsageDailyActivity[], mode: HeatmapMode): HeatmapGrid {
  if (activity.length === 0) return { weeks: [], monthLabels: [] }

  let running = 0
  const cells = activity.map((a) => {
    running += a.tokens
    return {
      date: a.date,
      tokens: a.tokens,
      calls: a.calls,
      // Daily keeps the day value; cumulative takes the running sum; weekly
      // starts from the day value so the aggregation below yields the total.
      displayValue: mode === 'cumulative' ? running : a.tokens,
    }
  })
  if (mode === 'weekly') {
    for (let start = 0; start < cells.length; start += 7) {
      const weekTotal = cells
        .slice(start, start + 7)
        .reduce((sum, c) => sum + c.displayValue, 0)
      for (const c of cells.slice(start, start + 7)) c.displayValue = weekTotal
    }
  }
  const level = levelFn(cells.map((c) => c.displayValue))

  const weeks: HeatmapCell[][] = []
  const monthLabels: { col: number; month: number }[] = []
  let previousMonth: number | null = null
  for (let start = 0; start < cells.length; start += 7) {
    const column = cells.slice(start, start + 7).map((c) => ({ ...c, level: level(c.displayValue) }))
    while (column.length < 7) column.push({ ...padCell })
    for (const c of column) {
      if (c.date === '') continue
      const month = Number(c.date.slice(5, 7))
      if (month !== previousMonth) {
        monthLabels.push({ col: weeks.length, month })
        previousMonth = month
      }
    }
    weeks.push(column)
  }
  return { weeks, monthLabels }
}

export function buildTrendSeries(
  rows: UsageDailyModelRow[],
  days: 7 | 30,
  todayIso: string,
  maxModels = 6,
): { dates: string[]; series: { model: string; values: number[] }[] } {
  const dates = windowDates(todayIso, days)
  const window = new Set(dates)
  const totals = new Map<string, number>()
  const byDateModel = new Map<string, number>()
  for (const row of rows) {
    if (!window.has(row.date)) continue
    totals.set(row.model, (totals.get(row.model) ?? 0) + row.total)
    const key = `${row.date}|${row.model}`
    byDateModel.set(key, (byDateModel.get(key) ?? 0) + row.total)
  }
  const ranked = [...totals.entries()].sort((a, b) => b[1] - a[1]).map(([model]) => model)
  const kept = ranked.slice(0, maxModels)
  const series = kept.map((model) => ({
    model,
    values: dates.map((d) => byDateModel.get(`${d}|${model}`) ?? 0),
  }))
  const overflow = ranked.slice(kept.length)
  if (overflow.length > 0) {
    const overflowSet = new Set(overflow)
    series.push({
      model: 'Other',
      values: dates.map((d) =>
        rows
          .filter((row) => row.date === d && overflowSet.has(row.model))
          .reduce((sum, row) => sum + row.total, 0),
      ),
    })
  }
  return { dates, series }
}

export function aggregateModelBreakdown(
  rows: UsageDailyModelRow[],
  days: 7 | 30,
  todayIso: string,
): ModelBreakdownRow[] {
  const window = new Set(windowDates(todayIso, days))
  const acc = new Map<string, ModelBreakdownRow>()
  for (const row of rows) {
    if (!window.has(row.date)) continue
    const cur = acc.get(row.model) ?? {
      model: row.model,
      calls: 0,
      input: 0,
      output: 0,
      cache_read: 0,
      cache_write: 0,
      total: 0,
      share: 0,
    }
    cur.calls += row.calls
    cur.input += row.input
    cur.output += row.output
    cur.cache_read += row.cache_read
    cur.cache_write += row.cache_write
    cur.total += row.total
    acc.set(row.model, cur)
  }
  const list = [...acc.values()].sort((a, b) => b.total - a.total)
  const grand = list.reduce((sum, r) => sum + r.total, 0)
  for (const r of list) r.share = grand > 0 ? r.total / grand : 0
  return list
}
