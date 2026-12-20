/** Shared formatting helpers for transcript rows and the session list. */

export function formatDuration(ms: number): string {
  if (ms < 1000) return `${ms}ms`
  if (ms < 60000) return `${(ms / 1000).toFixed(1)}s`
  const minutes = Math.floor(ms / 60000)
  return `${minutes}m${Math.round((ms % 60000) / 1000)}s`
}

/** Compact token count for dense UI (`999`, `1.2K`, `1.05M`). */
export function formatCompactTokens(tokens: number): string {
  if (tokens < 1_000) return String(tokens)
  const thousands = tokens / 1_000
  // Rounding can push a K mantissa to 1000 (999,999 -> 1000K), which reads as
  // a scale error. Promote those to the M scale instead.
  if (Number(thousands.toFixed(1)) < 1_000) {
    return `${trimFraction(thousands.toFixed(1))}K`
  }
  return `${trimFraction((tokens / 1_000_000).toFixed(2))}M`
}

function trimFraction(value: string): string {
  if (!value.includes('.')) return value
  return value.replace(/0+$/, '').replace(/\.$/, '')
}

/** The same age for a trailing slot on a one-line row: no "ago", no words
 * longer than the number beside them ("now", "5m", "Dec 3" / "刚刚", "5 分钟",
 * "12/3"). The full phrase stays available as the row's tooltip. */
export function formatAgeCompact(
  epochSeconds: number | undefined,
  locale: 'zh' | 'en',
  now = Date.now(),
): string {
  if (!epochSeconds) return ''
  const abs = Math.abs(epochSeconds * 1000 - now)
  const zh = locale === 'zh'
  if (abs < 60_000) return zh ? '刚刚' : 'now'
  if (abs < 3_600_000) return `${Math.max(1, Math.round(abs / 60_000))}${zh ? ' 分钟' : 'm'}`
  if (abs < 86_400_000) return `${Math.max(1, Math.round(abs / 3_600_000))}${zh ? ' 小时' : 'h'}`
  if (abs < 30 * 86_400_000) return `${Math.max(1, Math.round(abs / 86_400_000))}${zh ? ' 天' : 'd'}`
  const date = new Date(epochSeconds * 1000)
  // zh-CN's numeric date always carries the year ("2026/12/3"), which is one
  // number more than the slot has room for.
  if (zh) return `${date.getMonth() + 1}/${date.getDate()}`
  return date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
}

/** Epoch seconds → a relative label ("3m ago", "昨天"), empty when unknown. */
export function formatAge(epochSeconds: number | undefined, locale: 'zh' | 'en'): string {
  if (!epochSeconds) return ''
  const delta = epochSeconds * 1000 - Date.now()
  const abs = Math.abs(delta)
  const tag = locale === 'zh' ? 'zh-CN' : 'en'
  const relative = new Intl.RelativeTimeFormat(tag, { numeric: 'auto' })
  if (abs < 60_000) return relative.format(Math.round(delta / 1000), 'second')
  if (abs < 3_600_000) return relative.format(Math.round(delta / 60_000), 'minute')
  if (abs < 86_400_000) return relative.format(Math.round(delta / 3_600_000), 'hour')
  if (abs < 30 * 86_400_000) return relative.format(Math.round(delta / 86_400_000), 'day')
  return new Date(epochSeconds * 1000).toLocaleDateString(tag === 'en' ? 'en' : 'zh-CN')
}
