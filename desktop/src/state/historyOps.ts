/** Typed RPC helpers for host/session diagnostics and history ops:
 * `runs`, `usage`, `tools`, `metrics`, `rewind`, and `restore`. */

import type { RpcClient } from '../rpc/client.ts'
import type { ToolsResult } from '../rpc/types.ts'

export interface RunSummary {
  run_id?: string
  source?: string
  status?: string
  model?: string
}

export interface RunsResult {
  ok?: boolean
  runs?: RunSummary[]
  run?: RunSummary
  message?: string
}

export interface UsageResult {
  ok?: boolean
  usage?: {
    input?: number
    output?: number
    cost?: number
  }
  message?: string
}

export interface MetricsResult {
  ok?: boolean
  current?: Record<string, unknown> | null
  runs?: Array<Record<string, unknown>>
  path?: string
  message?: string
}

export interface RewindResult {
  ok?: boolean
  state?: {
    active?: boolean
    goal?: string | null
    anchor?: number | null
  }
  branches?: Array<Record<string, unknown>>
  cleared?: boolean
  message?: string
}

export interface RestoreRunEntry {
  run_id?: string
  files?: string[]
}

export interface RestoreResult {
  ok?: boolean
  runs?: RestoreRunEntry[]
  restored?: string[]
  message?: string
}

export async function fetchRuns(
  client: RpcClient,
  opts: { limit?: number; source?: string } = {},
): Promise<RunsResult> {
  return client.send<RunsResult>({
    type: 'runs',
    op: 'list',
    ...(opts.limit !== undefined ? { limit: opts.limit } : {}),
    ...(opts.source !== undefined ? { source: opts.source } : {}),
  })
}

export async function fetchRunDetail(
  client: RpcClient,
  runId: string,
): Promise<RunsResult> {
  return client.send<RunsResult>({ type: 'runs', op: 'get', run_id: runId })
}

export async function fetchUsage(client: RpcClient): Promise<UsageResult> {
  return client.send<UsageResult>({ type: 'usage' })
}

export async function fetchTools(client: RpcClient): Promise<ToolsResult> {
  return client.send<ToolsResult>({ type: 'tools' })
}

export async function fetchMetrics(
  client: RpcClient,
  op: 'current' | 'history' = 'current',
  limit?: number,
): Promise<MetricsResult> {
  return client.send<MetricsResult>({
    type: 'metrics',
    op,
    ...(limit !== undefined ? { limit } : {}),
  })
}

export async function fetchRewind(
  client: RpcClient,
  op: 'status' | 'branches' | 'clear' = 'status',
): Promise<RewindResult> {
  return client.send<RewindResult>({ type: 'rewind', op })
}

export async function fetchRestoreList(client: RpcClient): Promise<RestoreResult> {
  return client.send<RestoreResult>({ type: 'restore', op: 'list' })
}

export async function applyRestore(
  client: RpcClient,
  runId: string,
): Promise<RestoreResult> {
  return client.send<RestoreResult>({ type: 'restore', op: 'apply', run_id: runId })
}
