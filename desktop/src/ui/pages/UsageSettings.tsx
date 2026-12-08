/** 使用统计 / Usage: the local ledger's token history, in four blocks —
 * overview counters, the 53-week activity heatmap, the per-day trend chart
 * and the per-model breakdown. Reads once per mount through the host-level
 * `usage_stats` op (no resident session needed); the range and mode switches
 * re-render from the same snapshot, so switching is instant. */

import { useCallback, useEffect, useMemo, useState } from 'react'
import type { EChartsCoreOption } from 'echarts/core'
import { useAppStore } from '../../state/appStore'
import { useLocale, useT } from '../../i18n/locale'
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
} from './usageModel'
import type { HeatmapMode } from './usageModel'
import css from './UsageSettings.module.css'

type RangeDays = 7 | 30

const HEATMAP_MODES: { value: HeatmapMode; labelKey: 'settings.usageModeDaily' | 'settings.usageModeWeekly' | 'settings.usageModeCumulative' }[] = [
  { value: 'daily', labelKey: 'settings.usageModeDaily' },
  { value: 'weekly', labelKey: 'settings.usageModeWeekly' },
  { value: 'cumulative', labelKey: 'settings.usageModeCumulative' },
]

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
  const palette = useMemo(() => readDocumentChartTheme().palette, [theme, themeId])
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
  const colorOf = (model: string, index: number): string => {
    const at = trend.series.findIndex((s) => s.model === model)
    return palette[(at >= 0 ? at : index) % palette.length]
  }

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
                        title={`${cell.date} · ${formatCompactTokens(cell.displayValue, locale)} · ${cell.calls} ${t('settings.usageCalls')}`}
                      />
                    ),
                  )}
                </div>
              ))}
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
              <div className={css.breakdown}>
                <div className={`${css.breakdownRow} ${css.breakdownHead}`}>
                  <span />
                  <span>{t('settings.usageCalls')}</span>
                  <span>{t('settings.usageInput')}</span>
                  <span>{t('settings.usageCache')}</span>
                  <span>{t('settings.usageOutput')}</span>
                  <span>{t('settings.usageTotal')}</span>
                </div>
                {breakdown.map((row, index) => (
                  <div key={row.model} className={css.breakdownRow}>
                    <span className={css.modelCell}>
                      <span
                        className={css.dot}
                        style={{ background: colorOf(row.model, index) }}
                      />
                      <span className={css.modelName}>{row.model}</span>
                      <span className={css.shareBarTrack}>
                        <span
                          className={css.shareBar}
                          style={{ width: `${Math.round(row.share * 100)}%` }}
                        />
                      </span>
                    </span>
                    <span>{row.calls}</span>
                    <span>{formatCompactTokens(row.input, locale)}</span>
                    <span>
                      {formatCompactTokens(row.cache_read + row.cache_write, locale)}
                    </span>
                    <span>{formatCompactTokens(row.output, locale)}</span>
                    <span className={css.totalCell}>
                      {formatCompactTokens(row.total, locale)}
                    </span>
                  </div>
                ))}
              </div>
            </section>
          )}
        </>
      )}
    </div>
  )
}
