/** The inline chart card under a `render_chart` tool row.
 *
 * Three failure layers, each local to this card: `parseChartArgs` returning
 * null (bad model args), the lazy canvas throwing at render time (the
 * ErrorBoundary), and plain loading (Suspense skeleton). Every layer degrades
 * to the same readable thing — the model's `summary` plus the raw JSON — so a
 * broken chart never takes the conversation view with it.
 */

import {
  Component,
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import {
  extractChartTable,
  parseChartArgs,
  type ChartThemeTokens,
} from './chartOption'
import { useSettingsStore } from '../../state/stores'
import { useT } from '../../i18n/locale'
import { ArrowDownIcon, ListIcon } from '../icons'
import { CopyAction } from './TurnActions'
import css from './ChartCard.module.css'

// The whole point of this file: ECharts only enters memory when a chart
// actually renders.
const ChartCanvas = lazy(() => import('./ChartCanvas'))

function readThemeTokens(): ChartThemeTokens {
  // tokens.css defines the chart palette on `body`, not on <html>, so the
  // tokens are read there (custom properties do not inherit upward).
  const style = getComputedStyle(document.body)
  const read = (name: string): string => style.getPropertyValue(name).trim()
  const palette = [1, 2, 3, 4, 5]
    .map((index) => read(`--chart-series-${index}`))
    .filter((color) => color !== '')
  return {
    text: read('--dsw-alias-label-primary'),
    textMuted: read('--dsw-alias-label-secondary'),
    border: read('--dsw-alias-border-l1'),
    surface: read('--dsw-alias-bg-layer-2'),
    palette,
  }
}

/** Theme tokens for the canvas, re-read whenever the app's palette moves.
 * The store selectors and the DOM attribute observer cover the two halves of
 * a palette flip (mode choice and its resolved `data-ds-*` attribute), so a
 * theme × mode change always lands as fresh tokens without remounting. */
function useChartTheme(): ChartThemeTokens {
  const theme = useSettingsStore((state) => state.theme)
  const themeId = useSettingsStore((state) => state.themeId)
  const [tokens, setTokens] = useState<ChartThemeTokens>(readThemeTokens)
  useEffect(() => {
    const update = (): void => setTokens(readThemeTokens())
    update()
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    media.addEventListener('change', update)
    const observer = new MutationObserver(update)
    observer.observe(document.body, {
      attributes: true,
      attributeFilter: ['data-ds-theme', 'data-ds-dark-theme'],
    })
    return () => {
      media.removeEventListener('change', update)
      observer.disconnect()
    }
  }, [theme, themeId])
  return tokens
}

/** Catches a crash inside the lazy canvas so only the card degrades. */
class ChartErrorBoundary extends Component<
  { children: ReactNode; fallback: ReactNode },
  { failed: boolean }
> {
  state = { failed: false }

  static getDerivedStateFromError(): { failed: boolean } {
    return { failed: true }
  }

  render(): ReactNode {
    return this.state.failed ? this.props.fallback : this.props.children
  }
}

export function ChartCard({ args }: { args: Record<string, unknown> }) {
  const t = useT()
  const theme = useChartTheme()
  const spec = useMemo(() => parseChartArgs(args), [args])
  const [showTable, setShowTable] = useState(false)
  const exportRef = useRef<(() => string | null) | null>(null)
  const handleReady = useCallback((exportPng: () => string | null) => {
    exportRef.current = exportPng
  }, [])
  const summary = typeof args.summary === 'string' ? args.summary : ''

  const exportPng = useCallback(() => {
    const url = exportRef.current?.()
    if (url === null || url === undefined) return
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `${spec?.title ?? 'chart'}.png`
    anchor.click()
  }, [spec])

  const degraded = (
    <div className={css.degraded} data-selectable>
      {summary !== '' && <p className={css.degradedSummary}>{summary}</p>}
      <p className={css.degradedNote}>{t('tool.chart.renderFailed')}</p>
      <details className={css.degradedJson}>
        <summary className={css.degradedJsonLabel}>{t('tool.input')}</summary>
        <pre>{JSON.stringify(args, null, 2)}</pre>
      </details>
    </div>
  )

  if (spec === null) {
    return <div className={css.card}>{degraded}</div>
  }

  const table = showTable ? extractChartTable(spec) : null

  return (
    <div className={css.card}>
      <div className={css.head}>
        <div className={css.headText}>
          <span className={css.title}>{spec.title}</span>
          {spec.subtitle !== '' && (
            <span className={css.subtitle}>{spec.subtitle}</span>
          )}
        </div>
        <div className={css.actions}>
          <button
            type="button"
            className={css.action}
            aria-label={showTable ? t('tool.chart.showChart') : t('tool.chart.showTable')}
            title={showTable ? t('tool.chart.showChart') : t('tool.chart.showTable')}
            aria-pressed={showTable}
            onClick={() => setShowTable((value) => !value)}
          >
            <ListIcon size={12} />
          </button>
          <button
            type="button"
            className={css.action}
            aria-label={t('tool.chart.exportPng')}
            title={t('tool.chart.exportPng')}
            onClick={exportPng}
          >
            <ArrowDownIcon size={12} />
          </button>
          <CopyAction text={JSON.stringify(args, null, 2)} />
        </div>
      </div>
      {table !== null ? (
        <div className={css.tableWrap} data-selectable>
          <table className={css.table}>
            <thead>
              <tr>
                {table.columns.map((column) => (
                  <th key={column} scope="col">
                    {column}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {table.rows.map((row, rowIndex) => (
                <tr key={rowIndex}>
                  {row.map((cell, cellIndex) => (
                    <td key={cellIndex}>{cell}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <ChartErrorBoundary fallback={degraded}>
          <Suspense fallback={<div className={css.skeleton} aria-hidden />}>
            <ChartCanvas spec={spec} theme={theme} onReady={handleReady} />
          </Suspense>
        </ChartErrorBoundary>
      )}
    </div>
  )
}
