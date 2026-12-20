/** Chart tokens read from the Lumen CSS variables, so ECharts canvases track
 * the active theme (zen/vscode/github/tokyonight/linear × light/dark) without
 * hard-coded colors. Resolved on every read: a theme switch is picked up on
 * the next repaint. */

export interface ChartThemeTokens {
  text: string
  textMuted: string
  gridLine: string
  surface: string
  border: string
  fontFamily: string
  palette: string[]
}

/** Distinguishable multi-series hues; slot 0 is replaced by the accent when
 * the stylesheet provides one. Canvas paint only — never used in CSS. */
const FALLBACK_PALETTE = [
  '#4c8bf5',
  '#e5484d',
  '#30a46c',
  '#f5a623',
  '#8e4ec6',
  '#12a594',
  '#e567af',
  '#8f7051',
]

const FALLBACKS: Omit<ChartThemeTokens, 'palette'> = {
  text: '#1c1c1c',
  textMuted: '#8a8a8a',
  gridLine: 'rgba(127,127,127,0.22)',
  surface: '#ffffff',
  border: 'rgba(127,127,127,0.28)',
  fontFamily: 'system-ui, -apple-system, sans-serif',
}

/** tokens.css variables that actually exist (the chart reads semantic
 * aliases, not raw palette stops). */
const VARS = {
  text: '--dsw-alias-label-primary',
  textMuted: '--dsw-alias-label-tertiary',
  gridLine: '--dsw-alias-border-l2',
  surface: '--ds-surface-canvas',
  border: '--dsw-alias-border-l3',
  fontFamily: '--ds-font-family-sans',
  accent: '--ds-accent',
} as const

export function resolveChartTheme(readVar: (name: string) => string): ChartThemeTokens {
  const pick = (value: string, fallback: string): string => {
    const trimmed = value.trim()
    return trimmed.length > 0 ? trimmed : fallback
  }
  const accent = readVar(VARS.accent).trim()
  return {
    text: pick(readVar(VARS.text), FALLBACKS.text),
    textMuted: pick(readVar(VARS.textMuted), FALLBACKS.textMuted),
    gridLine: pick(readVar(VARS.gridLine), FALLBACKS.gridLine),
    surface: pick(readVar(VARS.surface), FALLBACKS.surface),
    border: pick(readVar(VARS.border), FALLBACKS.border),
    fontFamily: pick(readVar(VARS.fontFamily), FALLBACKS.fontFamily),
    palette: [accent.length > 0 ? accent : FALLBACK_PALETTE[0], ...FALLBACK_PALETTE.slice(1)],
  }
}

export function readDocumentChartTheme(): ChartThemeTokens {
  const style = getComputedStyle(document.documentElement)
  return resolveChartTheme((name) => style.getPropertyValue(name))
}
