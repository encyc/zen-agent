/** The ECharts canvas, in its own chunk.
 *
 * This module is the only place `echarts` is imported, and it is reached only
 * through `React.lazy(() => import('./ChartCanvas'))` — a conversation with
 * no charts never downloads ECharts. Only the four chart types the tool
 * speaks are registered with `echarts/core`, keeping the chunk near the
 * floor of what the framework ships.
 */

import { useEffect, useRef } from 'react'
import * as echarts from 'echarts/core'
import { BarChart, LineChart, PieChart, ScatterChart } from 'echarts/charts'
import {
  GridComponent,
  LegendComponent,
  TitleComponent,
  TooltipComponent,
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import {
  buildEChartsOption,
  type ChartThemeTokens,
  type NormalizedChartSpec,
} from './chartOption'
import css from './ChartCard.module.css'

echarts.use([
  BarChart,
  LineChart,
  PieChart,
  ScatterChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  TitleComponent,
  CanvasRenderer,
])

/** Hands the parent a PNG exporter bound to this chart (theme-backed so the
 * download never lands on a transparent checkerboard). */
export type ChartExportHandle = () => string | null

interface ChartCanvasProps {
  spec: NormalizedChartSpec
  theme: ChartThemeTokens
  onReady?: (exportPng: ChartExportHandle) => void
}

export default function ChartCanvas({ spec, theme, onReady }: ChartCanvasProps) {
  const hostRef = useRef<HTMLDivElement | null>(null)
  const chartRef = useRef<echarts.EChartsType | null>(null)
  // The mount effect runs once; the parent's callbacks and props ride refs so
  // an unstable `onReady` identity never re-initializes the chart.
  const specRef = useRef(spec)
  specRef.current = spec
  const themeRef = useRef(theme)
  themeRef.current = theme
  const readyRef = useRef(onReady)
  readyRef.current = onReady

  useEffect(() => {
    const host = hostRef.current
    if (host === null) return
    const chart = echarts.init(host)
    chartRef.current = chart
    readyRef.current?.(() => {
      const current = chartRef.current
      if (current === null || current.isDisposed()) return null
      return current.getDataURL({
        type: 'png',
        pixelRatio: 2,
        backgroundColor: themeRef.current.surface,
      })
    })
    // Chat width handles and split view resize the pane continuously; ECharts
    // does not watch the host itself.
    const observer = new ResizeObserver(() => {
      if (!chart.isDisposed()) chart.resize()
    })
    observer.observe(host)
    return () => {
      observer.disconnect()
      chart.dispose()
      chartRef.current = null
    }
  }, [])

  // Theme and data changes update the live instance (setOption with
  // notMerge=true) instead of tearing it down — a palette flip must not
  // flash the skeleton back in.
  useEffect(() => {
    chartRef.current?.setOption(buildEChartsOption(spec, theme), true)
  }, [spec, theme])

  return (
    <div
      ref={hostRef}
      className={css.canvas}
      role="img"
      aria-label={`${spec.title}. ${spec.summary}`}
    />
  )
}
