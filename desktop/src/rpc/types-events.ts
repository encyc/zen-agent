/** Server → client event frames: the agent's live stream and its payloads.
 *
 * Split out of `types.ts` (which re-exports them) so that module stays inside
 * its line budget; the shapes still mirror `zenagent/cli/rpc/codec.py`. */

import type { AskQuestion, MessageView, ToolCallView } from './types.ts'

// ---- event frames -----------------------------------------------------------

/** assistant_event payloads inside message_update (provider deltas). */
export interface AssistantEvent {
  type:
    | 'start'
    | 'text_start'
    | 'text_delta'
    | 'text_end'
    | 'thinking_start'
    | 'thinking_delta'
    | 'thinking_end'
    | 'toolcall_start'
    | 'toolcall_delta'
    | 'toolcall_end'
    | 'done'
    | 'error'
  delta?: string
  error?: string
}

export interface MessageProjection {
  role: 'user' | 'assistant' | 'toolResult' | 'message'
  text: string
  stop_reason?: string | null
  tool_name?: string
  is_error?: boolean
  steering?: boolean
  /** True when the user turn starts a goal continuation. */
  goal?: boolean
  /** A finished background job's result was injected as this row. */
  background?: boolean
  background_job?: string
  background_status?: string
  background_meta?: string
  background_body?: string
  /** Set when the user turn is an injected `/skill:<name>` invocation. */
  skill?: boolean
  skill_args?: string
  skill_body?: string
}

export interface AgentEventFrame {
  type:
    | 'agent_start'
    | 'agent_end'
    | 'turn_start'
    | 'turn_end'
    | 'message_start'
    | 'message_update'
    | 'message_end'
    | 'tool_execution_start'
    | 'tool_execution_update'
    | 'tool_execution_end'
    | 'retry_attempt'
    | 'context_compacted'
    | 'approval_request'
    | 'ask_request'
    | 'ask_cancel'
    | 'terminal'
    | 'browser'
    | 'automation_changed'
    | 'ext_event'
    | 'swarm_state'
    | 'swarm_member_update'
    | 'swarm_board_message'
    | 'swarm_member_stream'
  message?: MessageProjection
  assistant_event?: AssistantEvent
  new_messages?: (MessageView | ToolCallView)[]
  tool_stats?: Record<string, { calls: number; errors: number; ms: number }>
  tool_call_id?: string
  tool_name?: string
  args?: string
  partial_result?: string
  result_text?: string
  result_images?: { mime_type: string; data_url: string }[]
  details?: string
  is_error?: boolean
  duration_ms?: number
  started_at?: number
  first_token_at?: number
  turns?: number
  // agent_end extras: why the run closed, and the reason behind it
  termination?: string
  detail?: string
  // compaction extras: mid-run automatic context summary
  compaction_reason?: string
  dropped_messages?: number
  before_messages?: number
  after_messages?: number
  // retry extras: the swallowed attempt, announced before its backoff
  attempt?: number
  max_retries?: number
  delay_ms?: number
  model?: string
  error?: string
  // approval_request / ask_request extras
  request_id?: string
  agentId?: string
  runId?: string
  workItemId?: string | null
  taskId?: string | null
  /** True when `args` was clipped server-side (audit P2): the approver is
   *  seeing a prefix; the broker still checks the full command. */
  argsTruncated?: boolean
  // terminal / browser / ext_event extras
  kind?: 'confirm' | 'output' | 'exit' | 'state' | 'frame'
  data?: string | Record<string, unknown>
  ns?: string
  event?: string | Record<string, unknown>
  code?: number | null
  session?: string
  session_path?: string
  member?: string
  // browser extras
  phase?: 'off' | 'starting' | 'live' | 'unavailable'
  url?: string
  title?: string
  takeover?: boolean
  waiting_calls?: number
  dialog?: { kind: string; message: string } | null
  viewport?: { width: number; height: number }
  temp_profile?: boolean
  seq?: number
  width?: number
  height?: number
  risk?: string | null
  target?: string | null
  reason?: string | null
  questions?: AskQuestion[]
  // automation_changed extras: current wire keys plus legacy prefixed aliases
  task_id?: string
  run_id?: string
  status?: string
  automation_reason?: 'run_started' | 'run_finished' | 'tasks_changed'
  automation_task_id?: string
  automation_run_id?: string
  automation_status?: string
}

/** The host's automations push (spec §7.7): every task/run change arrives as
 * one of these instead of the page polling. */
export interface AutomationChangedEvent {
  type: 'automation_changed'
  reason: 'run_started' | 'run_finished' | 'tasks_changed'
  task_id: string
  run_id: string
  status: string
}

export interface EventFrame {
  type: 'event'
  /** The slot that emitted the frame (host tag, absent on a v2 server). */
  project?: string
  /** The session that slot was on when the event happened. */
  session?: string
  event: AgentEventFrame
}
