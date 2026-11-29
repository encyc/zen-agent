/** Millisecond epoch, mirroring `zenagent/clock.py`.
 *
 * Session files written before the millisecond change carry whole seconds.
 * One magnitude test keeps every consumer honest without a version flag. */

/** Above this a value is milliseconds; at or below it, seconds. Seconds do
 * not reach it until the year 5138, milliseconds passed it in 1973. */
export const MILLISECOND_THRESHOLD = 1e11

export function normalizeMs(value: number | null | undefined): number | null {
  if (value === null || value === undefined) return null
  if (!Number.isFinite(value)) return null
  if (value <= 0) return value === 0 ? 0 : null
  return value > MILLISECOND_THRESHOLD ? Math.trunc(value) : Math.trunc(value * 1000)
}
