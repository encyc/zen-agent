/** The scripted bridge's chat domain: handshake, status poll, follow-ups,
 * transcripts, and the small command surface the composer drives. */

import { PROTOCOL_VERSION } from '../rpc/types.ts'
import { mockTranscript } from './transcriptMock.ts'
import type { BridgeHandler } from './bridgeTypes.ts'

const handleHello: BridgeHandler = (ctx, payload) => ({
  type: 'result',
  id: payload.id,
  ok: true,
  protocol_version: PROTOCOL_VERSION,
  active: ctx.state.activeRoot ?? '',
})

const handleStatus: BridgeHandler = (ctx, payload) => {
  const state = ctx.state
  return {
    type: 'result',
    id: payload.id,
    ok: true,
    running: state.running,
    messages: 2,
    model: 'deepseek-flash',
    usage: { input: 0, output: 0, cache_read: 0, cache_write: 0, cost: 0 },
    termination: null,
    last_error: state.lastError ?? '',
    mode: ctx.currentMode,
    session: state.statusSession,
    thinking: state.thinking ?? 'medium',
    pending: state.pending,
    continuing: state.continuing ?? 0,
    subagents: state.subagents ?? [],
    jobs: state.jobs ?? [],
    todos: state.todos ?? [],
    context_used: 32000,
    context_window: 128000,
    context: {
      slices: [
        { id: 'system', label: 'system prompt', chars: 12000, tokens: 3200, pct: 2.5 },
        { id: 'tools', label: 'tool schemas', chars: 0, tokens: 4800, pct: 3.8 },
        { id: 'session', label: 'session', chars: 0, tokens: 24000, pct: 18.8 },
      ],
      total_tokens: 32000,
      window: 128000,
      measured: true,
      prompt_tokens: 32000,
      free_tokens: 96000,
    },
  }
}

const handleFollowUp: BridgeHandler = (ctx, payload) => {
  // `rpc_send` already records the request; only track the count here.
  ctx.state.continuing = (ctx.state.continuing ?? 0) + 1
  return { type: 'result', id: payload.id, ok: true }
}

const handleJobOutput: BridgeHandler = (ctx, payload) => {
  const jobId = String(payload.job_id ?? '')
  const jobs = (ctx.state.jobs ?? []) as Record<string, unknown>[]
  const job = jobs.find((entry) => entry.id === jobId)
  if (job === undefined) {
    return { type: 'error', id: payload.id, message: `unknown job: ${jobId}` }
  }
  return {
    type: 'result',
    id: payload.id,
    ok: true,
    job_id: jobId,
    status: job.status,
    command: job.command,
    output: ctx.state.jobOutputs?.[jobId] ?? '',
    exit_code: job.exit_code ?? null,
    duration_ms: job.duration_ms ?? null,
  }
}

const handleTranscript: BridgeHandler = (ctx, payload) =>
  mockTranscript(
    ctx.state,
    payload,
    ctx.slotSessions.get(typeof payload.project === 'string' ? payload.project : ''),
  )

const handleSubagentTranscript: BridgeHandler = (ctx, payload) => {
  const transcript = ctx.state.subagentTranscripts?.[String(payload.call_id ?? '')]
  return {
    type: 'result',
    id: payload.id,
    ok: true,
    available: transcript !== undefined,
    transcript: transcript ?? [],
  }
}

const handleModels: BridgeHandler = (ctx, payload) => ({
  type: 'result',
  id: payload.id,
  ok: true,
  models: ctx.state.models ?? [],
})

const handleTerminal: BridgeHandler = (_ctx, payload) => {
  if (payload.op === 'start') {
    return {
      type: 'result',
      id: payload.id,
      ok: true,
      shell: '/bin/zsh',
      cwd: payload.cwd ?? '/work',
      cols: payload.cols ?? 80,
      rows: payload.rows ?? 24,
    }
  }
  return { type: 'result', id: payload.id, ok: true }
}

const handleAsk: BridgeHandler = (_ctx, payload) => ({ type: 'result', id: payload.id, ok: true })

const handleCommands: BridgeHandler = (_ctx, payload) => ({
  type: 'result',
  id: payload.id,
  ok: true,
  commands: [
    { name: 'compact', description: 'Compact context' },
    { name: 'rename', description: 'Rename session' },
    { name: 'quit', description: 'Quit' },
  ],
})

const handleCommand: BridgeHandler = (ctx, payload) => {
  if (payload.name === 'rename') ctx.state.title = String(payload.argument ?? '')
  if (payload.name === 'thinking') ctx.state.thinking = String(payload.argument ?? 'off')
  return {
    type: 'result',
    id: payload.id,
    ok: true,
    ...(payload.name === 'rename' ? { message: '已重命名' } : {}),
    ...(payload.name === 'memory' ? { screen: 'memory-manager' } : {}),
  }
}

export const chatHandlers: Record<string, BridgeHandler> = {
  hello: handleHello,
  status: handleStatus,
  follow_up: handleFollowUp,
  transcript: handleTranscript,
  subagent_transcript: handleSubagentTranscript,
  job_output: handleJobOutput,
  models: handleModels,
  terminal: handleTerminal,
  ask: handleAsk,
  commands: handleCommands,
  command: handleCommand,
}
