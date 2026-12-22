/** Interactive pan/zoom topology canvas for SwarmPanel.
 * Renders rich layered agent cards and clickable @handoff edges. Selection is
 * controlled by SwarmPanel so clicking a node or edge directly filters the
 * adjacent full Dispatch Timeline. */

import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
  type WheelEvent as ReactWheelEvent,
} from 'react'
import { useT } from '../../i18n/locale'
import type { SwarmBoardMessage, SwarmMemberRecord } from '../../rpc/types'
import { StateDot } from '../primitives'
import {
  buildSwarmGraph,
  computeFitScale,
  type SwarmGraphEdge,
  type SwarmGraphModel,
  type SwarmGraphNode,
} from './swarmGraphLayout'
import { memberDotState, shortModelName } from './swarmViewHelpers'
import css from './SwarmGraphView.module.css'

export type GraphSelection =
  | { kind: 'node'; id: string }
  | { kind: 'edge'; id: string }
  | null

export interface SwarmGraphViewProps {
  members: readonly SwarmMemberRecord[]
  messages: readonly SwarmBoardMessage[]
  isActive: boolean
  availWidth: number
  availHeight: number
  selection: GraphSelection
  onSelect(next: GraphSelection): void
  onOpenMember(name: string): void
}

function edgeGeometry(
  from: SwarmGraphNode,
  to: SwarmGraphNode,
  edge: SwarmGraphEdge,
): { d: string; labelX: number; labelY: number } {
  const fx = from.x + from.width / 2
  const tx = to.x + to.width / 2

  if (Math.abs(from.y - to.y) < 4) {
    const dir = fx < tx ? -1 : 1
    const span = Math.abs(tx - fx)
    const arch = span > from.width + 40 ? 64 : 40
    const midX = (fx + tx) / 2
    const startY = dir < 0 ? from.y : from.y + from.height
    const endY = dir < 0 ? to.y : to.y + to.height
    const arcY = startY + dir * arch
    return {
      d: `M ${fx} ${startY} Q ${midX} ${arcY} ${tx} ${endY}`,
      labelX: midX,
      labelY: (startY + 2 * arcY + endY) / 4,
    }
  }

  const goingDown = from.y < to.y
  const offset = edge.kind === 'handoff' ? (goingDown ? -14 : 14) : 0
  const startX = fx + offset
  const startY = goingDown ? from.y + from.height : from.y
  const endX = tx + offset
  const endY = goingDown ? to.y : to.y + to.height
  const midY = (startY + endY) / 2
  const labelT = 0.35
  return {
    d: `M ${startX} ${startY} C ${startX} ${midY}, ${endX} ${midY}, ${endX} ${endY}`,
    labelX: startX + (endX - startX) * labelT,
    labelY: startY + (endY - startY) * labelT,
  }
}

export function useSwarmGraphModel(
  members: readonly SwarmMemberRecord[],
  messages: readonly SwarmBoardMessage[],
  isActive: boolean,
  availWidth: number,
): SwarmGraphModel {
  const maxCols = availWidth >= 620 ? 3 : 2
  return useMemo(
    () => buildSwarmGraph(members, messages, isActive, maxCols),
    [members, messages, isActive, maxCols],
  )
}

export function SwarmGraphView({
  members,
  messages,
  isActive,
  availWidth,
  availHeight,
  selection,
  onSelect,
  onOpenMember,
}: SwarmGraphViewProps) {
  const t = useT()
  const dragRef = useRef<{ x: number; y: number; panX: number; panY: number } | null>(null)
  const [scale, setScale] = useState(1)
  const [pan, setPan] = useState<{ x: number; y: number }>({ x: 0, y: 0 })
  const [userZoomed, setUserZoomed] = useState(false)

  const graph = useSwarmGraphModel(members, messages, isActive, availWidth)

  useEffect(() => {
    if (userZoomed) return
    setScale(computeFitScale(graph.width, graph.height, availWidth, availHeight))
    setPan({ x: 0, y: 0 })
  }, [graph.width, graph.height, availWidth, availHeight, userZoomed])

  const nodeMap = useMemo(() => {
    const map = new Map<string, SwarmGraphNode>()
    for (const n of graph.nodes) map.set(n.id, n)
    return map
  }, [graph.nodes])

  const edgeMap = useMemo(() => {
    const map = new Map<string, SwarmGraphEdge>()
    for (const e of graph.edges) map.set(e.id, e)
    return map
  }, [graph.edges])

  const highlightedNodes = useMemo(() => {
    if (selection === null) return null
    const set = new Set<string>()
    if (selection.kind === 'node') {
      set.add(selection.id)
      for (const edge of graph.edges) {
        if (edge.from === selection.id) set.add(edge.to)
        if (edge.to === selection.id) set.add(edge.from)
      }
    } else {
      const edge = edgeMap.get(selection.id)
      if (edge !== undefined) {
        set.add(edge.from)
        set.add(edge.to)
      }
    }
    return set
  }, [selection, graph.edges, edgeMap])

  const fitView = () => {
    setUserZoomed(false)
    setScale(computeFitScale(graph.width, graph.height, availWidth, availHeight))
    setPan({ x: 0, y: 0 })
  }

  const nudgeZoom = (delta: number) => {
    setUserZoomed(true)
    setScale((prev) => Math.max(0.45, Math.min(1.4, Math.round((prev + delta) * 20) / 20)))
  }

  const onCanvasWheel = (event: ReactWheelEvent<HTMLDivElement>) => {
    if (!event.ctrlKey && !event.metaKey) return
    event.preventDefault()
    nudgeZoom(event.deltaY < 0 ? 0.1 : -0.1)
  }

  const onPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if ((event.target as HTMLElement).closest('button') !== null) return
    dragRef.current = { x: event.clientX, y: event.clientY, panX: pan.x, panY: pan.y }
    event.currentTarget.setPointerCapture(event.pointerId)
  }

  const onPointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (dragRef.current === null) return
    setPan({
      x: dragRef.current.panX + (event.clientX - dragRef.current.x),
      y: dragRef.current.panY + (event.clientY - dragRef.current.y),
    })
  }

  const onPointerUp = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (dragRef.current === null) return
    const moved =
      Math.abs(event.clientX - dragRef.current.x) +
      Math.abs(event.clientY - dragRef.current.y)
    dragRef.current = null
    if (moved < 4 && (event.target as HTMLElement).closest('button') === null) {
      onSelect(null)
    }
  }

  const spawnEdges = graph.edges.filter((e) => e.kind === 'spawn')
  const handoffEdges = graph.edges.filter((e) => e.kind === 'handoff')

  return (
    <div className={css.root} data-testid="swarm-graph-view">
      <div className={css.controls}>
        <div className={css.zoomGroup}>
          <button type="button" className={css.ctrlBtn} onClick={fitView}>
            {t('swarm.graph.fit')}
          </button>
          <button
            type="button"
            className={css.ctrlBtn}
            aria-label={t('swarm.graph.zoomOut')}
            onClick={() => nudgeZoom(-0.1)}
          >
            −
          </button>
          <span className={css.zoomLabel}>{Math.round(scale * 100)}%</span>
          <button
            type="button"
            className={css.ctrlBtn}
            aria-label={t('swarm.graph.zoomIn')}
            onClick={() => nudgeZoom(0.1)}
          >
            +
          </button>
        </div>
        <div className={css.legend}>
          <span className={css.legendItem}>
            <span className={css.legendDash} />
            {t('swarm.graph.legendSpawn')}
          </span>
          <span className={css.legendItem}>
            <span className={css.legendSolid} />
            {t('swarm.graph.legendHandoff')}
          </span>
          <span className={css.legendItem}>
            <span className={css.legendDone} />
            {t('swarm.graph.legendDone')}
          </span>
        </div>
      </div>

      <div
        className={css.canvas}
        onWheel={onCanvasWheel}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
      >
        <div
          className={css.stage}
          style={{
            width: `${graph.width}px`,
            height: `${graph.height}px`,
            transform: `translate(${pan.x}px, ${pan.y}px) scale(${scale})`,
          }}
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
                id="swarm-arr-default"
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
                id="swarm-arr-done"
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
                id="swarm-arr-error"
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
              const { d } = edgeGeometry(from, to, edge)
              const dimmed =
                highlightedNodes !== null &&
                (!highlightedNodes.has(edge.from) || !highlightedNodes.has(edge.to))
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
              const { d } = edgeGeometry(from, to, edge)
              const tone = edge.hasError ? 'error' : edge.hasDone ? 'done' : 'default'
              const isSelected = selection?.kind === 'edge' && selection.id === edge.id
              const dimmed =
                selection !== null &&
                !isSelected &&
                (selection.kind === 'edge' ||
                  (edge.from !== selection.id && edge.to !== selection.id))
              const marker =
                tone === 'error'
                  ? 'url(#swarm-arr-error)'
                  : tone === 'done'
                    ? 'url(#swarm-arr-done)'
                    : 'url(#swarm-arr-default)'
              return (
                <path
                  key={edge.id}
                  d={d}
                  className={css.handoffPath}
                  data-tone={tone}
                  data-active={edge.active || undefined}
                  data-selected={isSelected || undefined}
                  data-dimmed={dimmed || undefined}
                  markerEnd={marker}
                />
              )
            })}
          </svg>

          {graph.nodes.map((node) => {
            const dot = memberDotState(node.state)
            const isSelected = selection?.kind === 'node' && selection.id === node.id
            const dimmed = highlightedNodes !== null && !highlightedNodes.has(node.id)
            const isCoordinator = node.role === 'coordinator'
            const statusText = node.hasError
              ? t('swarm.card.error')
              : node.hasDone && node.state !== 'working'
                ? t('swarm.card.done')
                : t(`swarm.state.${node.state}`)
            const wsLabel =
              node.workspace !== 'inherit' ? t(`swarm.workspace.${node.workspace}`) : ''
            const metaText = isCoordinator
              ? t('swarm.graph.coordinatorRole')
              : [shortModelName(node.model), wsLabel].filter(Boolean).join(' · ')

            return (
              <button
                key={node.id}
                type="button"
                className={css.node}
                data-role={node.role}
                data-state={node.state}
                data-done={node.hasDone || undefined}
                data-error={node.hasError || undefined}
                data-selected={isSelected || undefined}
                data-dimmed={dimmed || undefined}
                style={{
                  left: `${node.x}px`,
                  top: `${node.y}px`,
                  width: `${node.width}px`,
                  height: `${node.height}px`,
                }}
                onClick={() =>
                  onSelect(isSelected ? null : { kind: 'node', id: node.id })
                }
                onDoubleClick={() => {
                  if (!isCoordinator) onOpenMember(node.id)
                }}
              >
                <div className={css.nodeTop}>
                  <StateDot state={dot} size={6} />
                  <span className={css.nodeName}>{node.id}</span>
                  <span
                    className={css.nodeStatus}
                    data-tone={
                      node.hasError
                        ? 'error'
                        : node.hasDone && node.state !== 'working'
                          ? 'done'
                          : node.state === 'working'
                            ? 'working'
                            : 'idle'
                    }
                  >
                    {statusText}
                  </span>
                </div>
                <div
                  className={css.nodeHeadline}
                  data-error={node.hasError || undefined}
                >
                  {node.headline || metaText}
                </div>
                <div className={css.nodeMeta}>
                  <span className={css.nodeMetaText}>{metaText}</span>
                  {node.postCount > 0 && (
                    <span className={css.nodeCount}>#{node.postCount}</span>
                  )}
                </div>
              </button>
            )
          })}

          {handoffEdges.map((edge) => {
            const from = nodeMap.get(edge.from)
            const to = nodeMap.get(edge.to)
            if (!from || !to) return null
            const { labelX, labelY } = edgeGeometry(from, to, edge)
            const isSelected = selection?.kind === 'edge' && selection.id === edge.id
            const dimmed =
              selection !== null &&
              !isSelected &&
              (selection.kind === 'edge' ||
                (edge.from !== selection.id && edge.to !== selection.id))
            const tone = edge.hasError ? 'error' : edge.hasDone ? 'done' : 'default'
            return (
              <button
                key={`badge:${edge.id}`}
                type="button"
                className={css.edgeBadge}
                data-tone={tone}
                data-selected={isSelected || undefined}
                data-dimmed={dimmed || undefined}
                style={{ left: `${labelX}px`, top: `${labelY}px` }}
                title={t('swarm.graph.handoffTitle', {
                  from: edge.from,
                  to: edge.to,
                  count: edge.count,
                })}
                onClick={() =>
                  onSelect(isSelected ? null : { kind: 'edge', id: edge.id })
                }
              >
                ×{edge.count}
              </button>
            )
          })}
        </div>
      </div>
    </div>
  )
}
