/** Code-point-safe clipping for one-line previews.
 *
 * `String.prototype.slice` counts UTF-16 code units, so a budget that lands
 * between the two halves of a surrogate pair (emoji, CJK extension B, …) keeps
 * a lone half and every renderer draws it as a replacement character — the
 * `◆` a truncated `Write-Output "=== 默认网关 ==="` command preview shows.
 *
 * Budgets here are counted in code points, which is what a reader counts:
 * `clip('👍👍👍', 2)` is `👍…`, never `👍` plus a dangling `\uD83D`.
 */

const ELLIPSIS = '…'

/** Keep the first `limit` code points; the ellipsis is charged against the
 * same budget, so the result never exceeds `limit` code points. */
export function clip(text: string, limit: number, ellipsis: string = ELLIPSIS): string {
  const points = Array.from(text)
  if (points.length <= limit) return text
  const keep = Math.max(0, limit - Array.from(ellipsis).length)
  return points.slice(0, keep).join('') + ellipsis
}

/** Keep the last `limit` code points — output tails, where the newest lines
 * matter and the oldest are what get dropped. */
export function clipTail(text: string, limit: number): string {
  const points = Array.from(text)
  if (points.length <= limit) return text
  return points.slice(points.length - Math.max(0, limit)).join('')
}

/** Code-point length, for the `if (too long)` side of the same decision. */
export function textLength(text: string): number {
  return Array.from(text).length
}
