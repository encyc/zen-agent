/** The one ECharts entry point: on-demand core modules, Lumen theme tokens,
 * container-driven resize. Register more chart types here when a future
 * agent chart tool needs them — never import the full `echarts` bundle. */

import { useEffect, useRef } from 'react'
import { BarChart, LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import * as echarts from 'echarts/core'
import type { EChartsCoreOption } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { useSettingsStore } from '../../state/stores.ts'
import { readDocumentChartTheme } from './chartTheme.ts'

echarts.use([BarChart, LineChart, GridComponent, TooltipComponent, LegendComponent, CanvasRenderer])

interface EChartProps {
  option: EChartsCoreOption
  className?: string
  height?: number
  ariaLabel?: string
}

/** Repaint with fresh Lumen tokens; `notMerge` drops stale series styling. */
function themedOption(option: EChartsCoreOption): EChartsCoreOption {
  const tokens = readDocumentChartTheme()
  return {
    ...option,
    color: tokens.palette,
    textStyle: {
      ...(typeof option.textStyle === 'object' && option.textStyle !== null ? option.textStyle : {}),
      fontFamily: tokens.fontFamily,
      color: tokens.text,
    },
  }
}

export function EChart({ option, className, height, ariaLabel }: EChartProps) {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const chartRef = useRef<echarts.ECharts | null>(null)
  const optionRef = useRef<EChartsCoreOption>(option)

  const theme = useSettingsStore((s) => s.theme)
  const themeId = useSettingsStore((s) => s.themeId)
  const fontScale = useSettingsStore((s) => s.fontScale)

  useEffect(() => {
    const el = containerRef.current
    if (el === null) return undefined
    const chart = echarts.init(el)
    chartRef.current = chart
    const observer = new ResizeObserver(() => chart.resize())
    observer.observe(el)
    return () => {
      observer.disconnect()
      chart.dispose()
      chartRef.current = null
    }
  }, [])

  useEffect(() => {
    optionRef.current = option
    chartRef.current?.setOption(themedOption(option), true)
  }, [option])

  useEffect(() => {
    chartRef.current?.setOption(themedOption(optionRef.current), true)
  }, [theme, themeId, fontScale])

  return (
    <div
      ref={containerRef}
      className={className}
      style={height === undefined ? undefined : { height: `${height}px` }}
      role="img"
      aria-label={ariaLabel}
    />
  )
}
