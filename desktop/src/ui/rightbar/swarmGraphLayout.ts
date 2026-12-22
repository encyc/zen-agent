/** Pure layout & topology engine for SwarmPanel's interactive Live Dispatch Graph.
 * Computes compact layered node positions (Coordinator -> Workers -> Helpers),
 * rich per-node headlines (error > latest message > brief), spawn edges, and
 * clickable aggregated @mention handoff edges with message sequences. */

import type { SwarmBoardMessage, SwarmMemberRecord } from '../../rpc/types.ts'
import { classifyBoardMessage, summarizeBoardMessage } from './swarmViewHelpers.ts'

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
  briefSummary: string
  headline: string
  lastError: string
  relatedSeqs: number[]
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
  messageSeqs: number[]
  hasDone: boolean
  hasError: boolean
  active: boolean
}

export interface SwarmGraphModel {
  nodes: SwarmGraphNode[]
  edges: SwarmGraphEdge[]
  width: number
  height: number
}

const NODE_W = 180
const NODE_H = 74
const COL_GAP = 28
const ROW_GAP = 64
const SUBROW_GAP = 36
const PAD_X = 24
const PAD_Y = 24

/** Compute a clamped fit scale for a graph inside a viewport. */
export function computeFitScale(
  graphWidth: number,
  graphHeight: number,
  viewportWidth: number,
  viewportHeight: number,
): number {
  if (graphWidth <= 0 || graphHeight <= 0 || viewportWidth <= 0 || viewportHeight <= 0) {
    return 1
  }
  const scaleX = (viewportWidth - 20) / graphWidth
  const scaleY = (viewportHeight - 20) / graphHeight
  const raw = Math.min(scaleX, scaleY, 1)
  return Math.max(0.45, Math.min(1, Math.round(raw * 20) / 20))
}

/** Build a deterministic layered DAG + handoff graph from members & board messages. */
export function buildSwarmGraph(
  members: readonly SwarmMemberRecord[],
  messages: readonly SwarmBoardMessage[],
  isActive: boolean,
  maxColsPerRow = 2,
): SwarmGraphModel {
  const colsCap = Math.max(1, maxColsPerRow)
  const memberIds = new Set<string>(['coordinator'])
  const memberById = new Map<string, SwarmMemberRecord>()
  for (const m of members) {
    memberIds.add(m.name)
    memberById.set(m.name, m)
  }

  const stats = new Map<
    string,
    {
      postCount: number
      hasDone: boolean
      hasError: boolean
      briefSummary: string
      lastMessageSummary: string
      lastError: string
      relatedSeqs: number[]
    }
  >()
  const ensureStat = (id: string) => {
    let entry = stats.get(id)
    if (entry === undefined) {
      entry = {
        postCount: 0,
        hasDone: false,
        hasError: false,
        briefSummary: '',
        lastMessageSummary: '',
        lastError: '',
        relatedSeqs: [],
      }
      stats.set(id, entry)
    }
    return entry
  }

  const handoffMap = new Map<string, SwarmGraphEdge>()
  let latestObjective = ''

  for (const msg of messages) {
    const tone = classifyBoardMessage(msg)
    const summary = summarizeBoardMessage(msg.text, 96)

    if (msg.kind === 'objective' && summary !== '') {
      latestObjective = summary
    }

    if (msg.kind === 'brief' && msg.mentions.length > 0) {
      for (const target of msg.mentions) {
        if (memberIds.has(target)) {
          const ts = ensureStat(target)
          if (ts.briefSummary === '') ts.briefSummary = summary
          if (!ts.relatedSeqs.includes(msg.seq)) ts.relatedSeqs.push(msg.seq)
        }
      }
    }

    if (memberIds.has(msg.author)) {
      const s = ensureStat(msg.author)
      s.postCount += 1
      if (tone === 'done') s.hasDone = true
      if (tone === 'error') {
        s.hasError = true
        s.lastError = summary
      } else if (msg.kind !== 'system') {
        s.lastMessageSummary = summary
      }
      if (!s.relatedSeqs.includes(msg.seq)) s.relatedSeqs.push(msg.seq)
    }

    if (msg.kind === 'system') continue

    for (const target of msg.mentions) {
      if (target === 'all' || target === msg.author || !memberIds.has(target)) continue
      const ts = ensureStat(target)
      if (!ts.relatedSeqs.includes(msg.seq)) ts.relatedSeqs.push(msg.seq)

      if (!memberIds.has(msg.author)) continue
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
          messageSeqs: [msg.seq],
          hasDone: tone === 'done',
          hasError: tone === 'error',
          active: false,
        })
      } else {
        existing.count += 1
        existing.lastSeq = Math.max(existing.lastSeq, msg.seq)
        existing.messageSeqs.push(msg.seq)
        if (tone === 'done') existing.hasDone = true
        if (tone === 'error') existing.hasError = true
      }
    }
  }

  // Mark the most recent handoff targeting each currently working member as active.
  for (const edge of handoffMap.values()) {
    const targetMember = memberById.get(edge.to)
    if (targetMember !== undefined && targetMember.state === 'working' && !edge.hasError) {
      const latestToTarget = Math.max(
        ...[...handoffMap.values()].filter((e) => e.to === edge.to).map((e) => e.lastSeq),
      )
      if (edge.lastSeq === latestToTarget) {
        edge.active = true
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
  const coordHeadline =
    coordStat.lastError || coordStat.lastMessageSummary || latestObjective || ''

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
    briefSummary: latestObjective,
    headline: coordHeadline,
    lastError: coordStat.lastError,
    relatedSeqs: coordStat.relatedSeqs,
    x: 0,
    y: 0,
    width: NODE_W,
    height: NODE_H,
  })

  for (const m of members) {
    const s = ensureStat(m.name)
    const depth = Math.max(1, m.depth || (m.owner === 'coordinator' ? 1 : 2))
    const headline = s.lastError || s.lastMessageSummary || s.briefSummary || ''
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
      briefSummary: s.briefSummary,
      headline,
      lastError: s.lastError,
      relatedSeqs: s.relatedSeqs,
      x: 0,
      y: 0,
      width: NODE_W,
      height: NODE_H,
    })
  }

  // Wrap wide layers into compact sub-rows so narrow sidebars stay readable.
  const sortedDepths = [...layers.keys()].sort((a, b) => a - b)
  const chunkedRows: { depth: number; isFirstInDepth: boolean; items: SwarmGraphNode[] }[] = []
  let maxRowCols = 1
  for (const depth of sortedDepths) {
    const list = layers.get(depth) ?? []
    for (let i = 0; i < list.length; i += colsCap) {
      const slice = list.slice(i, i + colsCap)
      maxRowCols = Math.max(maxRowCols, slice.length)
      chunkedRows.push({ depth, isFirstInDepth: i === 0, items: slice })
    }
  }

  const width = Math.max(
    340,
    PAD_X * 2 + maxRowCols * NODE_W + Math.max(0, maxRowCols - 1) * COL_GAP,
  )

  const nodes: SwarmGraphNode[] = []
  let cursorY = PAD_Y
  chunkedRows.forEach((row, idx) => {
    if (idx > 0) {
      cursorY += NODE_H + (row.isFirstInDepth ? ROW_GAP : SUBROW_GAP)
    }
    const rowW = row.items.length * NODE_W + Math.max(0, row.items.length - 1) * COL_GAP
    const startX = Math.round((width - rowW) / 2)
    row.items.forEach((node, colIdx) => {
      node.x = startX + colIdx * (NODE_W + COL_GAP)
      node.y = cursorY
      nodes.push(node)
    })
  })
  const height = Math.max(200, cursorY + NODE_H + PAD_Y)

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
      messageSeqs: m.brief_seq > 0 ? [m.brief_seq] : [],
      hasDone: false,
      hasError: false,
      active: false,
    })
  }
  for (const edge of handoffMap.values()) {
    edges.push(edge)
  }

  return { nodes, edges, width, height }
}
