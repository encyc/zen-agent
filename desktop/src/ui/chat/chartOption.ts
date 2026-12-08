/** The `render_chart` arg → ECharts option mapping, as pure functions.
 *
 * The model hands the tool a flat, semantic spec (the Python side validated
 * and rejected the broken ones); this module is the frontend's second line of
 * defense: it re-parses defensively (`parseChartArgs` returns `null` for
 * anything unusable instead of throwing) and *filters* non-finite numbers
 * rather than rejecting the chart — one NaN must not take the whole card
 * down. No DOM, no React: everything here runs under `node --test`.
 */

export type ChartType = 'bar' | 'line' | 'area' | 'pie' | 'scatter'

/** Colors and surfaces read from the live CSS tokens; see ChartCard. */
export interface ChartThemeTokens {
  text: string
  textMuted: string
  border: string
  surface: string
  palette: readonly string[]
}

export interface PiePoint {
  name: string
  value: number
}

export type ScatterPoint = [number, number]

export type SeriesData = Array<number | PiePoint | ScatterPoint>

export interface NormalizedChartSeries {
  name: string
  data: SeriesData
}

export interface NormalizedChartSpec {
  type: ChartType
  title: string
  subtitle: string
  summary: string
  labels: string[]
  series: NormalizedChartSeries[]
  xLabel: string
  yLabel: string
  stacked: boolean
  horizontal: boolean
  donut: boolean
}

const CHART_TYPES: readonly ChartType[] = ['bar', 'line', 'area', 'pie', 'scatter']

function isFiniteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value)
}

function asString(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function asNonEmptyString(value: unknown): string | null {
  return typeof value === 'string' && value.trim() !== '' ? value : null
}

function asBool(value: unknown): boolean {
  return value === true
}

/** Numbers, `[{name, value}]` objects or `[x, y]` pairs by chart type. */
function normalizeSeries(raw: unknown, type: ChartType, labels: string[]): NormalizedChartSeries[] | null {
  if (!Array.isArray(raw)) return null
  const series: NormalizedChartSeries[] = []
  for (const entry of raw) {
    if (typeof entry !== 'object' || entry === null) continue
    const record = entry as Record<string, unknown>
    const name = asNonEmptyString(record.name)
    if (name === null || !Array.isArray(record.data)) continue
    const data = normalizeData(record.data, type, labels)
    if (data.length === 0) continue
    series.push({ name, data })
  }
  return series.length > 0 ? series : null
}

function normalizeData(data: unknown[], type: ChartType, labels: string[]): SeriesData {
  if (type === 'pie') return normalizePieData(data, labels)
  if (type === 'scatter') return normalizeScatterData(data)
  return data.filter(isFiniteNumber)
}

/** Both pie forms — `labels + numbers` and `[{name, value}]` — land here. */
function normalizePieData(data: unknown[], labels: string[]): PiePoint[] {
  const points: PiePoint[] = []
  for (const [index, item] of data.entries()) {
    if (typeof item === 'object' && item !== null) {
      const record = item as Record<string, unknown>
      const name = asNonEmptyString(record.name)
      if (name !== null && isFiniteNumber(record.value)) {
        points.push({ name, value: record.value })
      }
    } else if (isFiniteNumber(item)) {
      points.push({ name: labels[index] ?? String(index + 1), value: item })
    }
  }
  return points
}

function normalizeScatterData(data: unknown[]): ScatterPoint[] {
  const points: ScatterPoint[] = []
  for (const item of data) {
    if (
      Array.isArray(item) &&
      item.length === 2 &&
      isFiniteNumber(item[0]) &&
      isFiniteNumber(item[1])
    ) {
      points.push([item[0], item[1]])
    }
  }
  return points
}

/** Defensive parse: `null` means "render the degradation card", never throw. */
export function parseChartArgs(raw: Record<string, unknown> | null | undefined): NormalizedChartSpec | null {
  if (typeof raw !== 'object' || raw === null) return null
  const type = raw.type
  if (typeof type !== 'string' || !CHART_TYPES.includes(type as ChartType)) return null
  const title = asNonEmptyString(raw.title)
  if (title === null) return null
  const summary = asNonEmptyString(raw.summary)
  if (summary === null) return null
  const labels = Array.isArray(raw.labels)
    ? raw.labels.filter((label): label is string => typeof label === 'string')
    : []
  const series = normalizeSeries(raw.series, type as ChartType, labels)
  if (series === null) return null
  return {
    type: type as ChartType,
    title,
    subtitle: asString(raw.subtitle),
    summary,
    labels,
    series,
    xLabel: asString(raw.x_label),
    yLabel: asString(raw.y_label),
    stacked: asBool(raw.stacked),
    horizontal: asBool(raw.horizontal),
    donut: asBool(raw.donut),
  }
}

function categoryAxis(spec: NormalizedChartSpec, theme: ChartThemeTokens): Record<string, unknown> {
  return {
    type: 'category',
    data: spec.labels,
    name: spec.xLabel || undefined,
    nameTextStyle: { color: theme.textMuted },
    axisLabel: { color: theme.textMuted, hideOverlap: true },
    axisLine: { lineStyle: { color: theme.border } },
    axisTick: { lineStyle: { color: theme.border } },
  }
}

function valueAxis(theme: ChartThemeTokens, axisLabel: string): Record<string, unknown> {
  return {
    type: 'value',
    name: axisLabel || undefined,
    nameTextStyle: { color: theme.textMuted },
    axisLabel: { color: theme.textMuted },
    splitLine: { lineStyle: { color: theme.border } },
  }
}

function cartesianSeries(spec: NormalizedChartSpec): Array<Record<string, unknown>> {
  const echartsType = spec.type === 'bar' ? 'bar' : 'line'
  return spec.series.map((entry) => ({
    name: entry.name,
    type: echartsType,
    data: entry.data,
    stack: spec.stacked ? 'total' : undefined,
    areaStyle: spec.type === 'area' ? {} : undefined,
    smooth: echartsType === 'line' ? true : undefined,
  }))
}

function pieSeries(spec: NormalizedChartSpec, theme: ChartThemeTokens): Array<Record<string, unknown>> {
  const first = spec.series[0]
  return [
    {
      name: first.name,
      type: 'pie',
      radius: spec.donut ? ['42%', '70%'] : '62%',
      center: ['50%', '54%'],
      data: first.data,
      itemStyle: { borderColor: theme.surface, borderWidth: 1 },
    },
  ]
}

function scatterSeries(spec: NormalizedChartSpec): Array<Record<string, unknown>> {
  return spec.series.map((entry) => ({
    name: entry.name,
    type: 'scatter',
    data: entry.data,
  }))
}

/** The full option the lazy `ChartCanvas` feeds to `echarts/core`. */
export function buildEChartsOption(
  spec: NormalizedChartSpec,
  theme: ChartThemeTokens,
): Record<string, unknown> {
  let series: Array<Record<string, unknown>>
  let xAxis: Record<string, unknown> | undefined
  let yAxis: Record<string, unknown> | undefined
  if (spec.type === 'pie') {
    series = pieSeries(spec, theme)
  } else if (spec.type === 'scatter') {
    series = scatterSeries(spec)
    xAxis = valueAxis(theme, spec.xLabel)
    yAxis = valueAxis(theme, spec.yLabel)
  } else {
    series = cartesianSeries(spec)
    const category = categoryAxis(spec, theme)
    const value = valueAxis(theme, spec.yLabel)
    xAxis = spec.horizontal ? value : category
    yAxis = spec.horizontal ? category : value
  }
  return {
    color: [...theme.palette],
    textStyle: { color: theme.text },
    legend:
      spec.type === 'pie' || spec.series.length > 1
        ? {
            textStyle: { color: theme.textMuted },
            itemStyle: { borderColor: theme.surface },
          }
        : undefined,
    tooltip: {
      trigger: spec.type === 'pie' ? 'item' : 'axis',
      backgroundColor: theme.surface,
      borderColor: theme.border,
      textStyle: { color: theme.text },
    },
    grid: { left: 12, right: 16, top: 32, bottom: 8, containLabel: true },
    xAxis,
    yAxis,
    series,
  }
}

export interface ChartTable {
  columns: string[]
  rows: Array<Array<string | number>>
}

/** The "view data" table — the same numbers the chart shows, as text. */
export function extractChartTable(spec: NormalizedChartSpec): ChartTable {
  if (spec.type === 'pie') {
    const points = spec.series[0].data.filter(
      (point): point is PiePoint => typeof point === 'object' && point !== null,
    )
    return {
      columns: ['Name', 'Value'],
      rows: points.map((point) => [point.name, point.value]),
    }
  }
  if (spec.type === 'scatter') {
    const columns = [spec.xLabel || 'X', spec.yLabel || 'Y', 'Series']
    const rows: Array<Array<string | number>> = []
    for (const entry of spec.series) {
      for (const point of entry.data) {
        if (Array.isArray(point)) rows.push([point[0], point[1], entry.name])
      }
    }
    return { columns, rows }
  }
  const columns = [spec.xLabel || 'Category', ...spec.series.map((entry) => entry.name)]
  // A chart the backend accepted always has labels matching its data; a
  // label-less one still gets a full table, indexed by category position.
  const rowLabels =
    spec.labels.length > 0
      ? spec.labels
      : spec.series[0].data.map((_, index) => String(index + 1))
  const rows = rowLabels.map((label, index) => [
    label,
    ...spec.series.map((entry) => {
      const value = entry.data[index]
      return isFiniteNumber(value) ? value : ''
    }),
  ])
  return { columns, rows }
}
