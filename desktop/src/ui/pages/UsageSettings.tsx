/** 使用统计 / Usage: the local ledger's token history, in four blocks —
 * overview counters, the 53-week activity heatmap, the per-day trend chart
 * and the per-model breakdown. Reads once per mount through the host-level
 * `usage_stats` op (no resident session needed); the range and mode switches
 * re-render from the same snapshot, so switching is instant. */

import { useCallback, useEffect, useMemo, useState } from 'react'
import type { EChartsCoreOption } from 'echarts/core'
import { useAppStore } from '../../state/appStore'
import { translate, useLocale, useT } from '../../i18n/locale'
import type { ErrorFrame } from '../../rpc/types'
import type { MessageKey } from '../../i18n/messages'
import type { HostUsageStatsResult } from '../../rpc/wire.gen'
import { readDocumentChartTheme } from '../charts/chartTheme'
import { EChart } from '../charts/EChart'
import { RefreshIcon } from '../icons'
import { useSettingsStore } from '../../state/stores'
import {
  aggregateModelBreakdown,
  buildHeatmapGrid,
  buildTrendSeries,
  formatCompactTokens,
  localTodayIso,
  weekdayOf,
} from './usageModel'
import type { HeatmapMode } from './usageModel'
import css from './UsageSettings.module.css'

type RangeDays = 7 | 30

const HEATMAP_MODES: { value: HeatmapMode; labelKey: 'settings.usageModeDaily' | 'settings.usageModeWeekly' | 'settings.usageModeCumulative' }[] = [
  { value: 'daily', labelKey: 'settings.usageModeDaily' },
  { value: 'weekly', labelKey: 'settings.usageModeWeekly' },
  { value: 'cumulative', labelKey: 'settings.usageModeCumulative' },
]

/** Heatmap row labels, Sunday-first; rows follow the ledger window's start.
 * Only Sun/Mon/Wed/Fri get a label — all seven crowd the rail. */
const WEEKDAY_KEYS: MessageKey[] = [
  'settings.usageWdSun',
  'settings.usageWdMon',
  'settings.usageWdTue',
  'settings.usageWdWed',
  'settings.usageWdThu',
  'settings.usageWdFri',
  'settings.usageWdSat',
]

const LABELED_WEEKDAYS = new Set([0, 1, 3, 5])

function isUsageStats(frame: HostUsageStatsResult | ErrorFrame): frame is HostUsageStatsResult {
  return frame.type === 'result' && frame.ok === true
}

export function UsageSettings() {
  const t = useT()
  const locale = useLocale()
  const theme = useSettingsStore((s) => s.theme)
  const themeId = useSettingsStore((s) => s.themeId)
  const [stats, setStats] = useState<HostUsageStatsResult | null>(null)
  const [loading, setLoading] = useState(true)
  const [errorKey, setErrorKey] = useState<MessageKey | ''>('')
  const [refreshing, setRefreshing] = useState(false)
  const [mode, setMode] = useState<HeatmapMode>('daily')
  const [range, setRange] = useState<RangeDays>(30)
  const [tip, setTip] = useState<{ x: number; y: number; date: string; tokens: number; calls: number } | null>(null)

  // `load` must stay independent of render-scope values: `useT` hands out a
  // fresh function per render (see locale.ts), so depending on `t` would
  // re-run this fetch on every commit — a fetch loop whose notMerge
  // setOption also tears the trend tooltip down. The failure copy is stored
  // as a key and translated at render.
  const load = useCallback(async () => {
    setErrorKey('')
    setRefreshing(true)
    try {
      const frame = await useAppStore
        .getState()
        .client()
        .send<HostUsageStatsResult | ErrorFrame>({ type: 'usage_stats', days: 30 })
      if (isUsageStats(frame)) {
        setStats(frame)
      } else {
        setErrorKey('settings.usageLoadFailed')
      }
    } catch {
      setErrorKey('settings.usageLoadFailed')
    } finally {
      setLoading(false)
      setRefreshing(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const today = localTodayIso()
  const grid = useMemo(() => buildHeatmapGrid(stats?.daily_activity ?? [], mode), [stats, mode])
  const trend = useMemo(
    () => buildTrendSeries(stats?.daily_by_model ?? [], range, today),
    [stats, range, today],
  )
  const breakdown = useMemo(
    () => aggregateModelBreakdown(stats?.daily_by_model ?? [], range, today),
    [stats, range, today],
  )
  // The tokens live in CSS variables, not in React state: theme/themeId are
  // re-read keys, so a palette switch re-resolves them on the next render.
  // eslint-disable-next-line react-hooks/exhaustive-deps -- theme/themeId are invalidation keys for the CSS variable read
  const chartTokens = useMemo(() => readDocumentChartTheme(), [theme, themeId])

  const trendOption = useMemo<EChartsCoreOption>(() => {
    return {
      tooltip: { trigger: 'axis' },
      legend: { top: 0, icon: 'circle' },
      grid: { left: 48, right: 16, top: 32, bottom: 28 },
      xAxis: {
        type: 'category',
        data: trend.dates,
        boundaryGap: false,
        axisLabel: { formatter: (value: string) => value.slice(5) },
      },
      yAxis: {
        type: 'value',
        axisLabel: { formatter: (value: number) => formatCompactTokens(value, locale) },
        splitLine: { lineStyle: { color: chartTokens.gridLine } },
      },
      series: trend.series.map((s) => ({
        name: s.model,
        type: 'line',
        smooth: true,
        showSymbol: false,
        data: s.values,
        emphasis: { focus: 'series' },
      })),
    }
  }, [trend, locale, chartTokens])

  // Stacked per-model bars: Input / Cache / Output segments sum to the
  // model's total; calls and share ride in the tooltip. Series names go
  // through translate(locale, ...) — same reason as above, no `t` in deps.
  const breakdownOption = useMemo<EChartsCoreOption>(() => {
    const nameInput = translate(locale, 'settings.usageInput')
    const nameCache = translate(locale, 'settings.usageCache')
    const nameOutput = translate(locale, 'settings.usageOutput')
    return {
      tooltip: {
        trigger: 'axis',
        formatter: (params: unknown) => {
          const cells = params as { dataIndex: number; seriesName: string; value: number; marker: string }[]
          const row = breakdown[cells[0]?.dataIndex ?? 0]
          if (row === undefined) return ''
          const lines = [`<b>${row.model}</b>`, `${translate(locale, 'settings.usageCalls')}: ${row.calls}`]
          for (const cell of cells) {
            lines.push(`${cell.marker}${cell.seriesName}: ${formatCompactTokens(cell.value, locale)}`)
          }
          lines.push(
            `${translate(locale, 'settings.usageTotal')}: ${formatCompactTokens(row.total, locale)} · ${Math.round(row.share * 100)}%`,
          )
          return lines.join('<br/>')
        },
      },
      legend: { top: 0, icon: 'circle' },
      grid: { left: 56, right: 16, top: 32, bottom: 28 },
      xAxis: {
        type: 'category',
        data: breakdown.map((row) => row.model),
        axisLabel: { interval: 0, width: 88, overflow: 'truncate' },
      },
      yAxis: {
        type: 'value',
        axisLabel: { formatter: (value: number) => formatCompactTokens(value, locale) },
        splitLine: { lineStyle: { color: chartTokens.gridLine } },
      },
      series: [
        {
          name: nameInput,
          type: 'bar',
          stack: 'tokens',
          barMaxWidth: 36,
          data: breakdown.map((row) => row.input),
        },
        {
          name: nameCache,
          type: 'bar',
          stack: 'tokens',
          data: breakdown.map((row) => row.cache_read + row.cache_write),
        },
        {
          name: nameOutput,
          type: 'bar',
          stack: 'tokens',
          data: breakdown.map((row) => row.output),
        },
      ],
    }
  }, [breakdown, locale, chartTokens])

  if (loading && stats === null) {
    return <div className={css.state}>{t('settings.usageLoading')}</div>
  }
  if (errorKey !== '' && stats === null) {
    return (
      <div className={css.state}>
        <p className={css.stateText}>{t(errorKey)}</p>
        <button type="button" className={css.action} onClick={() => void load()}>
          {t('settings.usageRetry')}
        </button>
      </div>
    )
  }
  if (stats === null) return null

  const overview = stats.overview
  const empty = overview.total_tokens === 0 && stats.daily_activity.every((day) => day.tokens === 0)
  // The ledger window starts on a Sunday; label the 7 rows from there.
  const startWeekday = stats.daily_activity.length > 0 ? weekdayOf(stats.daily_activity[0].date) : 0

  return (
    <div className={css.stack}>
      <div className={css.toolbar}>
        <button
          type="button"
          className={css.action}
          onClick={() => void load()}
          disabled={refreshing}
          aria-label={t('settings.usageRefresh')}
        >
          <RefreshIcon size={13} />
          {t('settings.usageRefresh')}
        </button>
      </div>

      {empty ? (
        <div className={css.state}>
          <p className={css.stateText}>{t('settings.usageEmpty')}</p>
        </div>
      ) : (
        <>
          <div className={css.overviewGrid}>
            <div className={css.statCard}>
              <span className={css.statLabel}>{t('settings.usageTokens')}</span>
              <span className={css.statValue} title={String(overview.total_tokens)}>
                {formatCompactTokens(overview.total_tokens, locale)}
              </span>
            </div>
            <div className={css.statCard}>
              <span className={css.statLabel}>{t('settings.usagePeak')}</span>
              <span
                className={css.statValue}
                title={overview.peak_day_date === null ? '' : overview.peak_day_date}
              >
                {formatCompactTokens(overview.peak_day_tokens, locale)}
              </span>
              {overview.peak_day_date !== null && (
                <span className={css.statHint}>{overview.peak_day_date}</span>
              )}
            </div>
            <div className={css.statCard}>
              <span className={css.statLabel}>{t('settings.usageCurrentStreak')}</span>
              <span className={css.statValue}>
                {overview.current_streak_days}
                <span className={css.statUnit}> {t('settings.usageDays')}</span>
              </span>
            </div>
            <div className={css.statCard}>
              <span className={css.statLabel}>{t('settings.usageLongestStreak')}</span>
              <span className={css.statValue}>
                {overview.longest_streak_days}
                <span className={css.statUnit}> {t('settings.usageDays')}</span>
              </span>
            </div>
          </div>

          <section className={css.card}>
            <header className={css.cardHead}>
              <h3 className={css.cardTitle}>{t('settings.usageHeatmap')}</h3>
              <div className={css.segmented} role="tablist">
                {HEATMAP_MODES.map((entry) => (
                  <button
                    key={entry.value}
                    type="button"
                    role="tab"
                    aria-selected={mode === entry.value}
                    className={mode === entry.value ? css.segActive : css.seg}
                    onClick={() => setMode(entry.value)}
                  >
                    {t(entry.labelKey)}
                  </button>
                ))}
              </div>
            </header>
            <div className={css.heatmapWrap}>
              <div className={css.weekRows} data-role="heatmap-rows" aria-hidden="true">
                {WEEKDAY_KEYS.map((_, row) => {
                  const weekday = (startWeekday + row) % 7
                  if (!LABELED_WEEKDAYS.has(weekday)) return null
                  return (
                    <span key={row} style={{ gridRow: row + 1 }}>
                      {t(WEEKDAY_KEYS[weekday])}
                    </span>
                  )
                })}
              </div>
              <div className={css.heatmap} role="img" aria-label={t('settings.usageHeatmap')}>
                {grid.weeks.map((week, col) => (
                  <div key={col} className={css.heatmapCol}>
                    {week.map((cell, row) =>
                      cell.date === '' ? (
                        <span key={row} className={`${css.cell} ${css.cellPad}`} />
                      ) : (
                        <span
                          key={row}
                          className={`${css.cell} ${css[`level${cell.level}`]}`}
                          data-date={cell.date}
                          onMouseEnter={(event) => {
                            const el = event.currentTarget
                            setTip({
                              x: el.offsetLeft + el.offsetWidth / 2,
                              y: el.offsetTop,
                              date: cell.date,
                              tokens: cell.tokens,
                              calls: cell.calls,
                            })
                          }}
                          onMouseLeave={() => setTip(null)}
                        />
                      ),
                    )}
                  </div>
                ))}
              </div>
              {tip !== null && (
                <div className={css.tip} data-role="heatmap-tip" style={{ left: tip.x, top: tip.y }}>
                  <div className={css.tipTitle}>{tip.date}</div>
                  <div className={css.tipRow}>
                    <span className={css.tipLabel}>Token</span>
                    <span className={css.tipValue}>
                      {tip.tokens.toLocaleString(locale === 'zh' ? 'zh-CN' : 'en-US')}
                    </span>
                  </div>
                  <div className={css.tipRow}>
                    <span className={css.tipLabel}>{t('settings.usageCalls')}</span>
                    <span className={css.tipValue}>{tip.calls}</span>
                  </div>
                </div>
              )}
            </div>
            <div className={css.monthRow}>
              {grid.monthLabels.map((label) => (
                <span
                  key={`${label.col}-${label.month}`}
                  className={css.monthLabel}
                  style={{ left: `${(label.col / Math.max(grid.weeks.length, 1)) * 100}%` }}
                >
                  {label.month}
                  {locale === 'zh' ? '月' : ''}
                </span>
              ))}
            </div>
          </section>

          <section className={css.card}>
            <header className={css.cardHead}>
              <h3 className={css.cardTitle}>{t('settings.usageTrend')}</h3>
              <div className={css.rangeRow}>
                <span className={css.rangeLabel}>{t('settings.usageRange')}</span>
                <div className={css.segmented} role="tablist">
                  {([7, 30] as RangeDays[]).map((value) => (
                    <button
                      key={value}
                      type="button"
                      role="tab"
                      aria-selected={range === value}
                      className={range === value ? css.segActive : css.seg}
                      onClick={() => setRange(value)}
                    >
                      {t(value === 7 ? 'settings.usageRange7' : 'settings.usageRange30')}
                    </button>
                  ))}
                </div>
              </div>
            </header>
            <EChart
              option={trendOption}
              height={260}
              ariaLabel={t('settings.usageTrend')}
            />
          </section>

          {breakdown.length > 0 && (
            <section className={css.card}>
              <header className={css.cardHead}>
                <h3 className={css.cardTitle}>{t('settings.usageModels')}</h3>
              </header>
              <EChart
                option={breakdownOption}
                height={240}
                ariaLabel={t('settings.usageModels')}
              />
            </section>
          )}
        </>
      )}
    </div>
  )
}
