import type { PendingMessage } from '../rpc/types'

/** Steering is text-only and needs a live step boundary to inject at. */
export function canPromotePending(item: PendingMessage, running: boolean): boolean {
  return canPromoteTo(item, 'steer', running)
}

/** A queued row can be re-timed into either injected lane, as long as the
 * channel can carry it (both are text-only) and a run is there to receive it. */
export function canPromoteTo(
  item: PendingMessage,
  to: 'steer' | 'continue',
  running: boolean,
): boolean {
  // Both injected lanes are text-only, so the destination does not narrow the
  // rule; it is a parameter because the call sites name their intent.
  void to
  return running && item.lane === 'queue' && item.images === 0
}

/** The catalog key naming when a row will be delivered. The lane carries the
 * delivery moment, so one row component renders all three. */
export function laneLabelKey(
  lane: PendingMessage['lane'],
): 'composer.queue' | 'composer.steering' | 'composer.continuing' {
  if (lane === 'continue') return 'composer.continuing'
  if (lane === 'steer') return 'composer.steering'
  return 'composer.queue'
}

/** Dequeue pops the newest queued entry, so the dock must headline that same
 * entry; otherwise 取回 takes back text the user cannot see. */
export function queuedNewestFirst(items: PendingMessage[]): PendingMessage[] {
  return items.filter((item) => item.lane === 'queue').reverse()
}

/** Dequeue pops the newest queued entry; image-bearing entries would come
 * back invisibly because the GUI cannot render controller-side attachments. */
export function canDequeuePending(items: PendingMessage[]): boolean {
  const latest = queuedNewestFirst(items)[0]
  return latest !== undefined && latest.images === 0
}

export function nextDraft(previous: string, taken: string): string {
  return previous.trim() === '' ? taken : `${previous}\n${taken}`
}
