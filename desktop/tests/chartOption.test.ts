import test from 'node:test'
import assert from 'node:assert/strict'
import {
  buildEChartsOption,
  extractChartTable,
  parseChartArgs,
  type ChartThemeTokens,
  type NormalizedChartSpec,
} from '../src/ui/chat/chartOption.ts'

const THEME: ChartThemeTokens = {
  text: '#111111',
  textMuted: '#666666',
  border: '#dddddd',
  surface: '#ffffff',
  palette: ['#4a90d9', '#7fb069', '#e07a5f'],
}

const BAR_ARGS = {
  type: 'bar',
  title: 'Q1-Q4 Revenue',
  subtitle: 'USD millions',
  summary: 'Revenue grew steadily.',
  labels: ['Q1', 'Q2', 'Q3', 'Q4'],
  series: [{ name: 'Revenue', data: [100, 120, 140, 160] }],
}

test('parseChartArgs reads a cartesian chart with axis labels', () => {
  const spec = parseChartArgs({
    ...BAR_ARGS,
    x_label: 'Quarter',
    y_label: 'USD',
    stacked: true,
  })
  assert.ok(spec)
  assert.equal(spec.type, 'bar')
  assert.equal(spec.title, 'Q1-Q4 Revenue')
  assert.equal(spec.subtitle, 'USD millions')
  assert.deepEqual(spec.labels, ['Q1', 'Q2', 'Q3', 'Q4'])
  assert.deepEqual(spec.series[0].data, [100, 120, 140, 160])
  assert.equal(spec.xLabel, 'Quarter')
  assert.equal(spec.yLabel, 'USD')
  assert.equal(spec.stacked, true)
  assert.equal(spec.horizontal, false)
  assert.equal(spec.donut, false)
})

test('parseChartArgs normalizes both pie forms to {name, value}', () => {
  const fromLabels = parseChartArgs({
    type: 'pie',
    title: 'Share',
    summary: 'A leads',
    labels: ['A', 'B'],
    series: [{ name: 'Share', data: [60, 40] }],
  })
  const fromObjects = parseChartArgs({
    type: 'pie',
    title: 'Share',
    summary: 'A leads',
    series: [
      { name: 'Share', data: [{ name: 'A', value: 60 }, { name: 'B', value: 40 }] },
    ],
  })
  assert.ok(fromLabels)
  assert.ok(fromObjects)
  assert.deepEqual(fromLabels.series[0].data, fromObjects.series[0].data)
  assert.deepEqual(fromLabels.series[0].data, [
    { name: 'A', value: 60 },
    { name: 'B', value: 40 },
  ])
})

test('parseChartArgs keeps scatter [x, y] pairs', () => {
  const spec = parseChartArgs({
    type: 'scatter',
    title: 'Latency vs Load',
    summary: 'Linear trend',
    series: [{ name: 'p95', data: [[10, 1.2], [20, 2.5]] }],
  })
  assert.ok(spec)
  assert.deepEqual(spec.series[0].data, [[10, 1.2], [20, 2.5]])
})

test('parseChartArgs rejects missing title, unknown type, empty series', () => {
  assert.equal(
    parseChartArgs({ type: 'bar', summary: 'S', series: [{ name: 's', data: [1] }] }),
    null,
  )
  assert.equal(
    parseChartArgs({ type: 'treemap', title: 'T', summary: 'S', series: [{ name: 's', data: [1] }] }),
    null,
  )
  assert.equal(
    parseChartArgs({ type: 'bar', title: 'T', summary: 'S', series: [] }),
    null,
  )
})

test('parseChartArgs filters non-finite values and drops emptied series', () => {
  const spec = parseChartArgs({
    type: 'line',
    title: 'T',
    summary: 'S',
    labels: ['a', 'b', 'c', 'd'],
    series: [
      { name: 'good', data: [1, Number.NaN, Number.POSITIVE_INFINITY, 3] },
      { name: 'dead', data: [Number.NaN, Number.NaN] },
    ],
  })
  assert.ok(spec)
  assert.deepEqual(spec.series, [{ name: 'good', data: [1, 3] }])
  assert.equal(
    parseChartArgs({
      type: 'line',
      title: 'T',
      summary: 'S',
      series: [{ name: 'dead', data: [Number.NaN] }],
    }),
    null,
  )
})

function barSpec(overrides: Partial<NormalizedChartSpec> = {}): NormalizedChartSpec {
  const base = parseChartArgs(BAR_ARGS)
  assert.ok(base)
  return { ...base, ...overrides }
}

function pieSpec(overrides: Partial<NormalizedChartSpec> = {}): NormalizedChartSpec {
  const base = parseChartArgs({
    type: 'pie',
    title: 'Share',
    summary: 'A leads',
    labels: ['A', 'B'],
    series: [{ name: 'Share', data: [60, 40] }],
  })
  assert.ok(base)
  return { ...base, ...overrides }
}

test('buildEChartsOption stacks bars and swaps axes when horizontal', () => {
  const stacked = buildEChartsOption(barSpec({ stacked: true }), THEME)
  assert.equal((stacked.series as Array<Record<string, unknown>>)[0].stack, 'total')

  const horizontal = buildEChartsOption(barSpec({ horizontal: true }), THEME)
  assert.equal((horizontal.xAxis as Record<string, unknown>).type, 'value')
  assert.equal((horizontal.yAxis as Record<string, unknown>).type, 'category')

  const plain = buildEChartsOption(barSpec(), THEME)
  assert.equal((plain.xAxis as Record<string, unknown>).type, 'category')
  assert.equal((plain.yAxis as Record<string, unknown>).type, 'value')
})

test('buildEChartsOption gives area series an areaStyle', () => {
  const spec = barSpec({ type: 'area' })
  const option = buildEChartsOption(spec, THEME)
  const first = (option.series as Array<Record<string, unknown>>)[0]
  assert.ok(first.areaStyle)
})

test('buildEChartsOption sizes pie vs donut radius', () => {
  const pie = buildEChartsOption(pieSpec(), THEME)
  const donut = buildEChartsOption(pieSpec({ donut: true }), THEME)
  const pieSeries = (pie.series as Array<Record<string, unknown>>)[0]
  const donutSeries = (donut.series as Array<Record<string, unknown>>)[0]
  assert.equal(pieSeries.type, 'pie')
  assert.ok(typeof pieSeries.radius === 'string' || typeof pieSeries.radius === 'number')
  assert.ok(Array.isArray(donutSeries.radius))
  assert.deepEqual(donutSeries.data, [
    { name: 'A', value: 60 },
    { name: 'B', value: 40 },
  ])
})

test('buildEChartsOption gives scatter two value axes', () => {
  const spec = barSpec({ type: 'scatter', series: [{ name: 'p95', data: [[10, 1.2]] }] })
  const option = buildEChartsOption(spec, THEME)
  assert.equal((option.xAxis as Record<string, unknown>).type, 'value')
  assert.equal((option.yAxis as Record<string, unknown>).type, 'value')
})

test('buildEChartsOption injects theme colors', () => {
  const option = buildEChartsOption(barSpec(), THEME)
  assert.deepEqual(option.color, THEME.palette)
  const textStyle = option.textStyle as Record<string, unknown>
  assert.equal(textStyle.color, THEME.text)
  const xAxis = option.xAxis as Record<string, unknown>
  const yAxis = option.yAxis as Record<string, unknown>
  assert.equal((xAxis.axisLabel as Record<string, unknown>).color, THEME.textMuted)
  const splitLine = (yAxis.splitLine as Record<string, unknown>).lineStyle as Record<string, unknown>
  assert.equal(splitLine.color, THEME.border)
})

test('extractChartTable builds the data table for cartesian charts', () => {
  const table = extractChartTable(barSpec({ yLabel: 'USD' }))
  assert.deepEqual(table.columns, ['Category', 'Revenue'])
  assert.deepEqual(table.rows, [
    ['Q1', 100],
    ['Q2', 120],
    ['Q3', 140],
    ['Q4', 160],
  ])
})

test('extractChartTable builds the data table for pie charts', () => {
  const spec = parseChartArgs({
    type: 'pie',
    title: 'Share',
    summary: 'A leads',
    labels: ['A', 'B'],
    series: [{ name: 'Share', data: [60, 40] }],
  })
  assert.ok(spec)
  const table = extractChartTable(spec)
  assert.deepEqual(table.columns, ['Name', 'Value'])
  assert.deepEqual(table.rows, [
    ['A', 60],
    ['B', 40],
  ])
})

test('extractChartTable builds the data table for scatter charts', () => {
  const spec = parseChartArgs({
    type: 'scatter',
    title: 'Latency vs Load',
    summary: 'Linear trend',
    series: [{ name: 'p95', data: [[10, 1.2], [20, 2.5]] }],
  })
  assert.ok(spec)
  const table = extractChartTable(spec)
  assert.deepEqual(table.columns, ['X', 'Y', 'Series'])
  assert.deepEqual(table.rows, [
    [10, 1.2, 'p95'],
    [20, 2.5, 'p95'],
  ])
})

test('extractChartTable synthesizes index rows when a cartesian chart has no labels', () => {
  const spec = parseChartArgs({
    type: 'bar',
    title: 'T',
    summary: 'S',
    series: [{ name: 'Revenue', data: [100, 120] }],
  })
  assert.ok(spec)
  const table = extractChartTable(spec)
  assert.deepEqual(table.rows, [
    ['1', 100],
    ['2', 120],
  ])
})
