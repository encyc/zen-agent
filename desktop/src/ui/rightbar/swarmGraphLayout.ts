/** Pure layout & topology engine for SwarmPanel's interactive Graph view.
 * Computes layered node positions (Coordinator -> Workers -> Helpers),
 * spawn edges, and aggregated @mention handoff edges from live board state. */

import type { SwarmBoardMessage, SwarmMemberRecord } from '../../rpc/types.ts'
import { classifyBoardMessage } from './swarmViewHelpers.ts'

export type GraphNodeRole = 'coordinator' | 'worker' | 'helper'

export interface SwarmGraphNode {
  id: string
  role: GraphNodeRole
  depth: number
  state: SwarmMemberRecord['state']
  workspace: SwarmMemberRecord['workspace']
  model: string
  postCount: number
  hasDone: boolean
  hasError: boolean
  lastPreview: string
  x: number
  y: number
  width: number
  height: number
}

export interface SwarmGraphEdge {
  id: string
  from: string
  to: string
  kind: 'spawn' | 'handoff'
  count: number
  lastSeq: number
  hasDone: boolean
  hasError: boolean
}

export interface SwarmGraphModel {
  nodes: SwarmGraphNode[]
  edges: SwarmGraphEdge[]
  width: number
  height: number
}

const NODE_W = 148
const NODE_H = 54
const COL_GAP = 28
const ROW_GAP = 54
const PAD_X = 24
const PAD_Y = 20

/** Build a deterministic layered DAG + handoff graph from members & board messages. */
export function buildSwarmGraph(
  members: readonly SwarmMemberRecord[],
  messages: readonly SwarmBoardMessage[],
  isActive: boolean,
): SwarmGraphModel {
  const memberIds = new Set<string>(['coordinator'])
  for (const m of members) memberIds.add(m.name)

  // Aggregate per-member post stats & handoff edges.
  const stats = new Map<
    string,
    { postCount: number; hasDone: boolean; hasError: boolean; lastPreview: string }
  >()
  const ensureStat = (id: string) => {
    let entry = stats.get(id)
    if (entry === undefined) {
      entry = { postCount: 0, hasDone: false, hasError: false, lastPreview: '' }
      stats.set(id, entry)
    }
    return entry
  }

  const handoffMap = new Map<string, SwarmGraphEdge>()
  for (const msg of messages) {
    const tone = classifyBoardMessage(msg)
    if (memberIds.has(msg.author)) {
      const s = ensureStat(msg.author)
      s.postCount += 1
      if (tone === 'done') s.hasDone = true
      if (tone === 'error') s.hasError = true
      if (msg.kind !== 'system') s.lastPreview = msg.text.slice(0, 120)
    }
    if (msg.kind === 'system' || !memberIds.has(msg.author)) continue
    for (const target of msg.mentions) {
      if (target === msg.author || target === 'all' || !memberIds.has(target)) continue
      const key = `${msg.author}->${target}`
      const existing = handoffMap.get(key)
      if (existing === undefined) {
        handoffMap.set(key, {
          id: `handoff:${key}`,
          from: msg.author,
          to: target,
          kind: 'handoff',
          count: 1,
          lastSeq: msg.seq,
          hasDone: tone === 'done',
          hasError: tone === 'error',
        })
      } else {
        existing.count += 1
        existing.lastSeq = Math.max(existing.lastSeq, msg.seq)
        if (tone === 'done') existing.hasDone = true
        if (tone === 'error') existing.hasError = true
      }
    }
  }

  // Group nodes by layer depth (0 = coordinator, 1 = workers, 2+ = helpers).
  const layers = new Map<number, SwarmGraphNode[]>()
  const addToLayer = (depth: number, node: SwarmGraphNode) => {
    const list = layers.get(depth)
    if (list === undefined) layers.set(depth, [node])
    else list.push(node)
  }

  const coordStat = ensureStat('coordinator')
  const anyWorking = members.some((m) => m.state === 'working')
  addToLayer(0, {
    id: 'coordinator',
    role: 'coordinator',
    depth: 0,
    state: !isActive ? 'stopped' : anyWorking ? 'working' : 'waiting',
    workspace: 'inherit',
    model: '',
    postCount: coordStat.postCount,
    hasDone: coordStat.hasDone,
    hasError: coordStat.hasError,
    lastPreview: coordStat.lastPreview,
    x: 0,
    y: 0,
    width: NODE_W,
    height: NODE_H,
  })

  for (const m of members) {
    const s = ensureStat(m.name)
    const depth = Math.max(1, m.depth || (m.owner === 'coordinator' ? 1 : 2))
    addToLayer(depth, {
      id: m.name,
      role: depth === 1 ? 'worker' : 'helper',
      depth,
      state: m.state,
      workspace: m.workspace,
      model: m.model,
      postCount: s.postCount,
      hasDone: s.hasDone,
      hasError: s.hasError,
      lastPreview: s.lastPreview,
      x: 0,
      y: 0,
      width: NODE_W,
      height: NODE_H,
    })
  }

  const sortedDepths = [...layers.keys()].sort((a, b) => a - b)
  const maxCols = Math.max(1, ...sortedDepths.map((d) => layers.get(d)?.length ?? 1))
  const width = Math.max(
    320,
    PAD_X * 2 + maxCols * NODE_W + Math.max(0, maxCols - 1) * COL_GAP,
  )
  const height = Math.max(
    180,
    PAD_Y * 2 + sortedDepths.length * NODE_H + Math.max(0, sortedDepths.length - 1) * ROW_GAP,
  )

  const nodes: SwarmGraphNode[] = []
  sortedDepths.forEach((depth, rowIdx) => {
    const row = layers.get(depth) ?? []
    const rowW = row.length * NODE_W + Math.max(0, row.length - 1) * COL_GAP
    const startX = Math.round((width - rowW) / 2)
    const y = PAD_Y + rowIdx * (NODE_H + ROW_GAP)
    row.forEach((node, colIdx) => {
      node.x = startX + colIdx * (NODE_W + COL_GAP)
      node.y = y
      nodes.push(node)
    })
  })

  // Spawn edges (owner -> member) + aggregated handoff edges.
  const edges: SwarmGraphEdge[] = []
  for (const m of members) {
    const from = memberIds.has(m.owner) ? m.owner : 'coordinator'
    edges.push({
      id: `spawn:${from}->${m.name}`,
      from,
      to: m.name,
      kind: 'spawn',
      count: 0,
      lastSeq: m.brief_seq,
      hasDone: false,
      hasError: false,
    })
  }
  for (const edge of handoffMap.values()) {
    edges.push(edge)
  }

  return { nodes, edges, width, height }
}
