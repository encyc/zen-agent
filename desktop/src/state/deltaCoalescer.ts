/** Per-frame coalescer for high-frequency streaming text/thinking deltas.
 *
 * Consecutive `text_delta` or `thinking_delta` events aimed at the same target
 * (primary transcript or an open split pane) merge into one buffered event and
 * flush once per animation frame. Any non-delta boundary — a kind switch, a
 * tool event, `message_end`, a reply frame, or session teardown — flushes the
 * target synchronously first so event order never changes.
 */

import type { AgentEventFrame } from '../rpc/types.ts'

export type DeltaScheduler = (callback: () => void) => void

export interface DeltaCoalescer {
  enqueue(target: string, event: AgentEventFrame): void
  flush(target?: string): void
  clear(target?: string): void
  hasPending(target?: string): boolean
}

type CoalesceableKind = 'text_delta' | 'thinking_delta'

function coalesceableKind(event: AgentEventFrame): CoalesceableKind | null {
  if (event.type !== 'message_update') return null
  const kind = event.assistant_event?.type
  return kind === 'text_delta' || kind === 'thinking_delta' ? kind : null
}

function defaultScheduler(): DeltaScheduler | null {
  if (typeof globalThis.requestAnimationFrame === 'function') {
    return (cb) => {
      globalThis.requestAnimationFrame(() => cb())
    }
  }
  return null
}

export function createDeltaCoalescer(
  deliver: (target: string, event: AgentEventFrame) => void,
  scheduler: DeltaScheduler | null | undefined = undefined,
): DeltaCoalescer {
  const schedule = scheduler === undefined ? defaultScheduler() : scheduler
  const pending = new Map<string, { kind: CoalesceableKind; event: AgentEventFrame }>()
  let scheduled = false

  const flushTarget = (target: string): void => {
    const entry = pending.get(target)
    if (entry === undefined) return
    pending.delete(target)
    deliver(target, entry.event)
  }

  const flushAll = (): void => {
    scheduled = false
    for (const target of [...pending.keys()]) {
      flushTarget(target)
    }
  }

  return {
    enqueue(target, event) {
      const kind = coalesceableKind(event)
      if (kind === null || schedule === null) {
        flushTarget(target)
        deliver(target, event)
        return
      }
      const existing = pending.get(target)
      if (existing !== undefined && existing.kind === kind) {
        const nextDelta = event.assistant_event?.delta ?? ''
        existing.event = {
          ...existing.event,
          assistant_event: {
            ...existing.event.assistant_event,
            type: kind,
            delta: (existing.event.assistant_event?.delta ?? '') + nextDelta,
          },
        }
      } else {
        if (existing !== undefined) flushTarget(target)
        pending.set(target, {
          kind,
          event: {
            ...event,
            assistant_event: {
              ...event.assistant_event,
              type: kind,
              delta: event.assistant_event?.delta ?? '',
            },
          },
        })
      }
      if (!scheduled) {
        scheduled = true
        schedule(flushAll)
      }
    },

    flush(target) {
      if (target === undefined) {
        flushAll()
      } else {
        flushTarget(target)
      }
    },

    clear(target) {
      if (target === undefined) {
        pending.clear()
        scheduled = false
      } else {
        pending.delete(target)
      }
    },

    hasPending(target) {
      return target === undefined ? pending.size > 0 : pending.has(target)
    },
  }
}
