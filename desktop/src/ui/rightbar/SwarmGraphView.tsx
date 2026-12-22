/** Interactive Lumen topology graph for SwarmPanel:
 * renders Coordinator -> Workers -> Helpers with spawn links and live @mention
 * handoff arcs. Clicking any worker opens its live transcript. */

import { useMemo, useState } from 'react'
import { useT } from '../../i18n/locale'
import type { SwarmBoardMessage, SwarmMemberRecord } from '../../rpc/types'
import { StateDot } from '../primitives'
import { buildSwarmGraph, type SwarmGraphEdge, type SwarmGraphNode } from './swarmGraphLayout'
import { memberDotState, shortModelName } from './swarmViewHelpers'
import css from './SwarmGraphView.module.css'

export interface SwarmGraphViewProps {
  members: readonly SwarmMemberRecord[]
  messages: readonly SwarmBoardMessage[]
  isActive: boolean
  onOpenMember(name: string): void
}

function edgePath(
  from: SwarmGraphNode,
  to: SwarmGraphNode,
  edge: SwarmGraphEdge,
): { d: string; labelX: number; labelY: number } {
  const fx = from.x + from.width / 2
  const fy = from.y + from.height / 2
  const tx = to.x + to.width / 2

  if (from.depth === to.depth) {
    // Peer-to-peer handoff on the same layer: gentle arc above/below.
    const dir = fx < tx ? -1 : 1
    const midX = (fx + tx) / 2
    const arcY = fy + dir * 34
    const startY = dir < 0 ? from.y : from.y + from.height
    const endY = dir < 0 ? to.y : to.y + to.height
    return {
      d: `M ${fx} ${startY} Q ${midX} ${arcY} ${tx} ${endY}`,
      labelX: midX,
      labelY: (startY + 2 * arcY + endY) / 4,
    }
  }

  const goingDown = from.y < to.y
  const startX = fx + (edge.kind === 'handoff' ? (goingDown ? -10 : 10) : 0)
  const startY = goingDown ? from.y + from.height : from.y
  const endX = tx + (edge.kind === 'handoff' ? (goingDown ? -10 : 10) : 0)
  const endY = goingDown ? to.y : to.y + to.height
  const midY = (startY + endY) / 2
  return {
    d: `M ${startX} ${startY} C ${startX} ${midY}, ${endX} ${midY}, ${endX} ${endY}`,
    labelX: (startX + endX) / 2,
    labelY: midY,
  }
}

export function SwarmGraphView({
  members,
  messages,
  isActive,
  onOpenMember,
}: SwarmGraphViewProps) {
  const t = useT()
  const [hoveredId, setHoveredId] = useState<string | null>(null)

  const graph = useMemo(
    () => buildSwarmGraph(members, messages, isActive),
    [members, messages, isActive],
  )

  const nodeMap = useMemo(() => {
    const map = new Map<string, SwarmGraphNode>()
    for (const n of graph.nodes) map.set(n.id, n)
    return map
  }, [graph.nodes])

  const connectedIds = useMemo(() => {
    if (hoveredId === null) return null
    const set = new Set<string>([hoveredId])
    for (const edge of graph.edges) {
      if (edge.from === hoveredId) set.add(edge.to)
      if (edge.to === hoveredId) set.add(edge.from)
    }
    return set
  }, [hoveredId, graph.edges])

  if (members.length === 0) {
    return (
      <div className={css.emptyWrap}>
        <p className={css.empty}>{t('swarm.graph.empty')}</p>
      </div>
    )
  }

  const spawnEdges = graph.edges.filter((e) => e.kind === 'spawn')
  const handoffEdges = graph.edges.filter((e) => e.kind === 'handoff')

  return (
    <div className={css.root} data-testid="swarm-graph-view">
      <div className={css.legend}>
        <span className={css.legendItem}>
          <span className={css.legendDash} />
          {t('swarm.graph.legendSpawn')}
        </span>
        <span className={css.legendItem}>
          <span className={css.legendSolid} />
          {t('swarm.graph.legendHandoff')}
        </span>
        <span className={css.legendHint}>{t('swarm.graph.clickHint')}</span>
      </div>

      <div className={css.canvasScroll}>
        <div
          className={css.stage}
          style={{ width: `${graph.width}px`, height: `${graph.height}px` }}
        >
          <svg
            className={css.svgLayer}
            width={graph.width}
            height={graph.height}
            viewBox={`0 0 ${graph.width} ${graph.height}`}
            aria-hidden
          >
            <defs>
              <marker
                id="swarm-arrow-default"
                viewBox="0 0 8 8"
                refX="7"
                refY="4"
                markerWidth="5"
                markerHeight="5"
                orient="auto-start-reverse"
              >
                <path d="M 0 1 L 7 4 L 0 7 z" className={css.arrowDefault} />
              </marker>
              <marker
                id="swarm-arrow-done"
                viewBox="0 0 8 8"
                refX="7"
                refY="4"
                markerWidth="5"
                markerHeight="5"
                orient="auto-start-reverse"
              >
                <path d="M 0 1 L 7 4 L 0 7 z" className={css.arrowDone} />
              </marker>
              <marker
                id="swarm-arrow-error"
                viewBox="0 0 8 8"
                refX="7"
                refY="4"
                markerWidth="5"
                markerHeight="5"
                orient="auto-start-reverse"
              >
                <path d="M 0 1 L 7 4 L 0 7 z" className={css.arrowError} />
              </marker>
            </defs>

            {spawnEdges.map((edge) => {
              const from = nodeMap.get(edge.from)
              const to = nodeMap.get(edge.to)
              if (!from || !to) return null
              const { d } = edgePath(from, to, edge)
              const dimmed =
                hoveredId !== null && edge.from !== hoveredId && edge.to !== hoveredId
              return (
                <path
                  key={edge.id}
                  d={d}
                  className={css.spawnPath}
                  data-dimmed={dimmed || undefined}
                />
              )
            })}

            {handoffEdges.map((edge) => {
              const from = nodeMap.get(edge.from)
              const to = nodeMap.get(edge.to)
              if (!from || !to) return null
              const { d, labelX, labelY } = edgePath(from, to, edge)
              const tone = edge.hasError ? 'error' : edge.hasDone ? 'done' : 'default'
              const dimmed =
                hoveredId !== null && edge.from !== hoveredId && edge.to !== hoveredId
              const marker =
                tone === 'error'
                  ? 'url(#swarm-arrow-error)'
                  : tone === 'done'
                    ? 'url(#swarm-arrow-done)'
                    : 'url(#swarm-arrow-default)'
              return (
                <g key={edge.id} data-dimmed={dimmed || undefined}>
                  <path
                    d={d}
                    className={css.handoffPath}
                    data-tone={tone}
                    markerEnd={marker}
                  />
                  {edge.count > 0 && (
                    <g transform={`translate(${labelX}, ${labelY})`}>
                      <rect x="-12" y="-8" width="24" height="16" rx="6" className={css.edgePillBg} />
                      <text textAnchor="middle" dominantBaseline="central" className={css.edgePillText}>
                        ×{edge.count}
                      </text>
                    </g>
                  )}
                </g>
              )
            })}
          </svg>

          {graph.nodes.map((node) => {
            const dot = memberDotState(node.state)
            const dimmed = connectedIds !== null && !connectedIds.has(node.id)
            const isCoordinator = node.role === 'coordinator'
            const wsLabel =
              node.workspace !== 'inherit' ? t(`swarm.workspace.${node.workspace}`) : ''
            const subLabel = isCoordinator
              ? t('swarm.graph.coordinatorRole')
              : wsLabel !== ''
                ? `${shortModelName(node.model)} · ${wsLabel}`
                : shortModelName(node.model)
            return (
              <button
                key={node.id}
                type="button"
                className={css.node}
                data-role={node.role}
                data-state={node.state}
                data-done={node.hasDone || undefined}
                data-error={node.hasError || undefined}
                data-dimmed={dimmed || undefined}
                style={{
                  left: `${node.x}px`,
                  top: `${node.y}px`,
                  width: `${node.width}px`,
                  height: `${node.height}px`,
                }}
                disabled={isCoordinator}
                title={
                  isCoordinator
                    ? node.id
                    : t('swarm.roster.openTranscript', { name: node.id })
                }
                onMouseEnter={() => setHoveredId(node.id)}
                onMouseLeave={() => setHoveredId(null)}
                onFocus={() => setHoveredId(node.id)}
                onBlur={() => setHoveredId(null)}
                onClick={() => {
                  if (!isCoordinator) onOpenMember(node.id)
                }}
              >
                <div className={css.nodeTop}>
                  <StateDot state={dot} size={6} />
                  <span className={css.nodeName}>{node.id}</span>
                  {node.postCount > 0 && (
                    <span className={css.nodePosts}>{node.postCount}</span>
                  )}
                </div>
                <div className={css.nodeSub}>{subLabel}</div>
              </button>
            )
          })}
        </div>
      </div>
    </div>
  )
}
