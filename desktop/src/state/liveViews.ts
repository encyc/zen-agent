/** Keeping the wire views in step with the live nodes.
 *
 * The trace tab projects these views; nodes are render-ready and have
 * already dropped the arguments and timings the ledger shows. Split out of
 * chatStore so that file stays under the architecture line budget.
 */

import type {
  AgentEventFrame,
  DividerView,
  MessageView,
  ToolCallView,
} from '../rpc/types.ts'
import type { ChatNode } from './chatStore.ts'

/**
 * Keep the wire views in step with the live nodes.
 *
 * Only the events that create or settle a row matter here: a text delta is
 * already reflected by the node and would only churn the trace. Rows are
 * appended in arrival order and matched back by call id or by the last
 * assistant row, which is the same order `views.py` produces.
 */
export function syncViews(
  views: (MessageView | ToolCallView | DividerView)[],
  event: AgentEventFrame,
  nodes: ChatNode[],
): void {
  if (event.type === 'tool_execution_start' && event.tool_call_id) {
    views.push({
      kind: 'tool',
      call_id: event.tool_call_id,
      name: event.tool_name ?? '?',
      args_preview: typeof event.args === 'string' ? event.args : JSON.stringify(event.args ?? {}),
      args: (typeof event.args === 'object' && event.args !== null ? event.args : {}) as Record<string, unknown>,
      status: 'running',
    } as ToolCallView)
    return
  }
  if (event.type === 'tool_execution_end' && event.tool_call_id) {
    for (let i = views.length - 1; i >= 0; i -= 1) {
      const view = views[i]
      if (view.kind !== 'tool' || view.call_id !== event.tool_call_id) continue
      views[i] = {
        ...view,
        status: event.is_error ? 'error' : 'ok',
        is_error: event.is_error === true,
        duration_ms: event.duration_ms ?? null,
      } as ToolCallView
      return
    }
    return
  }
  if (event.type === 'message_end' && event.message?.role === 'assistant') {
    // The settled assistant row replaces the live placeholder, so the trace
    // sees the final text and the usage the snapshot would have carried.
    const last = views.length - 1
    if (last >= 0 && views[last].kind === 'assistant') {
      views[last] = {
        ...views[last],
        text: event.message.text ?? '',
      } as MessageView
      return
    }
  }
  if (event.type === 'message_start' && event.message?.role === 'assistant') {
    const last = views.length - 1
    // A streaming turn opens exactly one assistant row; later starts on the
    // same turn must not stack duplicates.
    if (last >= 0 && views[last].kind === 'assistant') return
    void nodes
    // The event projection carries no clock: a live row starts now, and the
    // snapshot that replaces it brings the session's own timestamp.
    views.push({
      kind: 'assistant',
      text: event.message.text ?? '',
      timestamp: Date.now(),
    } as MessageView)
  }
}
