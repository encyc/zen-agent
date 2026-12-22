/** Live Dispatch Graph for SwarmPanel:
 * - Responsive layered rich agent cards (status + live headline + model/workspace)
 * - Pan & zoom viewport with automatic fit-to-width
 * - Clickable nodes & @handoff edges driving an inline Inspector drawer
 * - Quick actions: open transcript, @mention in composer, kill member */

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
import { XIcon } from '../icons'
import { StateDot } from '../primitives'
import {
  buildSwarmGraph,
  computeFitScale,
  type SwarmGraphEdge,
  type SwarmGraphNode,
} from './swarmGraphLayout'
import {
  classifyBoardMessage,
  formatBoardTime,
  memberDotState,
  shortModelName,
  summarizeBoardMessage,
} from './swarmViewHelpers'
import css from './SwarmGraphView.module.css'

export interface SwarmGraphViewProps {
  members: readonly SwarmMemberRecord[]
  messages: readonly SwarmBoardMessage[]
  isActive: boolean
  busy: boolean
  onOpenMember(name: string): void
  onMentionMember(name: string): void
  onKillMember(name: string): void
}

type Selection =
  | { kind: 'node'; id: string }
  | { kind: 'edge'; id: string }
  | null

function edgeGeometry(
  from: SwarmGraphNode,
  to: SwarmGraphNode,
  edge: SwarmGraphEdge,
): { d: string; labelX: number; labelY: number } {
  const fx = from.x + from.width / 2
  const tx = to.x + to.width / 2

  if (Math.abs(from.y - to.y) < 4) {
    // Same horizontal row: lift arc higher when jumping across intermediate nodes.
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
  // Place badge slightly closer to the target end to stay clear of middle rows.
  const labelT = 0.35
  const labelX = startX + (endX - startX) * labelT
  const labelY = startY + (endY - startY) * labelT
  return {
    d: `M ${startX} ${startY} C ${startX} ${midY}, ${endX} ${midY}, ${endX} ${endY}`,
    labelX,
    labelY,
  }
}

export function SwarmGraphView({
  members,
  messages,
  isActive,
  busy,
  onOpenMember,
  onMentionMember,
  onKillMember,
}: SwarmGraphViewProps) {
  const t = useT()
  const workspaceRef = useRef<HTMLDivElement | null>(null)
  const canvasRef = useRef<HTMLDivElement | null>(null)
  const dragRef = useRef<{ x: number; y: number; panX: number; panY: number } | null>(null)

  const [workspaceSize, setWorkspaceSize] = useState<{ w: number; h: number }>({ w: 420, h: 420 })
  const [scale, setScale] = useState(1)
  const [pan, setPan] = useState<{ x: number; y: number }>({ x: 0, y: 0 })
  const [userZoomed, setUserZoomed] = useState(false)
  const [selection, setSelection] = useState<Selection>(null)

  // Observe the outer workspace (never the inner flex child) so switching
  // between stacked and side-by-side layout can NEVER oscillate width.
  useEffect(() => {
    const el = workspaceRef.current
    if (el === null) return
    const update = () => {
      const w = Math.round(el.clientWidth)
      const h = Math.round(el.clientHeight)
      setWorkspaceSize((prev) =>
        Math.abs(prev.w - w) < 2 && Math.abs(prev.h - h) < 2 ? prev : { w, h },
      )
    }
    update()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(update)
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  const isWide = workspaceSize.w >= 760
  const canvasAvailW = isWide ? Math.max(280, workspaceSize.w - 300) : workspaceSize.w
  const canvasAvailH = isWide ? workspaceSize.h : Math.max(200, Math.round(workspaceSize.h * 0.62))
  const maxCols = canvasAvailW >= 620 ? 3 : 2

  const graph = useMemo(
    () => buildSwarmGraph(members, messages, isActive, maxCols),
    [members, messages, isActive, maxCols],
  )

  useEffect(() => {
    if (userZoomed) return
    const nextScale = computeFitScale(graph.width, graph.height, canvasAvailW, canvasAvailH)
    setScale(nextScale)
    setPan({ x: 0, y: 0 })
  }, [graph.width, graph.height, canvasAvailW, canvasAvailH, userZoomed])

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

  const msgBySeq = useMemo(() => {
    const map = new Map<number, SwarmBoardMessage>()
    for (const m of messages) map.set(m.seq, m)
    return map
  }, [messages])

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
    setScale(computeFitScale(graph.width, graph.height, canvasAvailW, canvasAvailH))
    setPan({ x: 0, y: 0 })
  }

  const nudgeZoom = (delta: number) => {
    setUserZoomed(true)
    setScale((prev) => Math.max(0.55, Math.min(1.4, Math.round((prev + delta) * 20) / 20)))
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
    const dx = event.clientX - dragRef.current.x
    const dy = event.clientY - dragRef.current.y
    setPan({ x: dragRef.current.panX + dx, y: dragRef.current.panY + dy })
  }

  const onPointerUp = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (dragRef.current === null) return
    const moved =
      Math.abs(event.clientX - dragRef.current.x) +
      Math.abs(event.clientY - dragRef.current.y)
    dragRef.current = null
    if (moved < 4 && (event.target as HTMLElement).closest('button') === null) {
      setSelection(null)
    }
  }

  if (members.length === 0) {
    return (
      <div className={css.emptyWrap}>
        <p className={css.empty}>{t('swarm.graph.empty')}</p>
      </div>
    )
  }

  const spawnEdges = graph.edges.filter((e) => e.kind === 'spawn')
  const handoffEdges = graph.edges.filter((e) => e.kind === 'handoff')

  const selectedNode =
    selection?.kind === 'node' ? nodeMap.get(selection.id) ?? null : null
  const selectedEdge =
    selection?.kind === 'edge' ? edgeMap.get(selection.id) ?? null : null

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

      <div ref={workspaceRef} className={css.workspace} data-wide={isWide || undefined}>
        <div
          ref={canvasRef}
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

            {handoffEdges.map((edge) => {
              const from = nodeMap.get(edge.from)
              const to = nodeMap.get(edge.to)
              if (!from || !to) return null
              const { labelX, labelY } = edgeGeometry(from, to, edge)
              const isSelected = selection?.kind === 'edge' && selection.id === edge.id
              const tone = edge.hasError ? 'error' : edge.hasDone ? 'done' : 'default'
              return (
                <button
                  key={`badge:${edge.id}`}
                  type="button"
                  className={css.edgeBadge}
                  data-tone={tone}
                  data-selected={isSelected || undefined}
                  style={{ left: `${labelX}px`, top: `${labelY}px` }}
                  title={t('swarm.graph.handoffTitle', {
                    from: edge.from,
                    to: edge.to,
                    count: edge.count,
                  })}
                  onClick={() =>
                    setSelection(isSelected ? null : { kind: 'edge', id: edge.id })
                  }
                >
                  ×{edge.count}
                </button>
              )
            })}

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
                    setSelection(isSelected ? null : { kind: 'node', id: node.id })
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
          </div>
        </div>

        <aside className={css.inspector} aria-label="Swarm graph inspector">
          {selectedNode !== null ? (
            <NodeInspector
              node={selectedNode}
              messages={selectedNode.relatedSeqs
                .slice(-5)
                .reverse()
                .map((seq) => msgBySeq.get(seq))
                .filter((m): m is SwarmBoardMessage => m !== undefined)}
              canAct={isActive && selectedNode.state !== 'killed'}
              busy={busy}
              onClose={() => setSelection(null)}
              onOpen={() => onOpenMember(selectedNode.id)}
              onMention={() => onMentionMember(selectedNode.id)}
              onKill={() => onKillMember(selectedNode.id)}
            />
          ) : selectedEdge !== null ? (
            <EdgeInspector
              edge={selectedEdge}
              messages={selectedEdge.messageSeqs
                .map((seq) => msgBySeq.get(seq))
                .filter((m): m is SwarmBoardMessage => m !== undefined)}
              onClose={() => setSelection(null)}
            />
          ) : (
            <div className={css.inspectorEmpty}>{t('swarm.graph.selectPrompt')}</div>
          )}
        </aside>
      </div>
    </div>
  )
}

function NodeInspector({
  node,
  messages,
  canAct,
  busy,
  onClose,
  onOpen,
  onMention,
  onKill,
}: {
  node: SwarmGraphNode
  messages: SwarmBoardMessage[]
  canAct: boolean
  busy: boolean
  onClose(): void
  onOpen(): void
  onMention(): void
  onKill(): void
}) {
  const t = useT()
  const isCoordinator = node.role === 'coordinator'
  const wsLabel = node.workspace !== 'inherit' ? t(`swarm.workspace.${node.workspace}`) : ''
  const subtitle = isCoordinator
    ? t('swarm.graph.coordinatorRole')
    : [t(`swarm.state.${node.state}`), shortModelName(node.model), wsLabel]
        .filter(Boolean)
        .join(' · ')

  return (
    <div className={css.inspectorBody}>
      <div className={css.inspectorHead}>
        <div className={css.inspectorTitleRow}>
          <StateDot state={memberDotState(node.state)} size={7} />
          <span className={css.inspectorTitle}>{node.id}</span>
          <span className={css.inspectorSub}>{subtitle}</span>
        </div>
        <button
          type="button"
          className={css.closeBtn}
          aria-label={t('panel.close')}
          onClick={onClose}
        >
          <XIcon size={12} />
        </button>
      </div>

      {node.briefSummary !== '' && (
        <div className={css.inspectorSection}>
          <span className={css.sectionLabel}>{t('swarm.graph.briefLabel')}</span>
          <p className={css.briefText}>{node.briefSummary}</p>
        </div>
      )}

      <div className={css.inspectorSection}>
        <span className={css.sectionLabel}>{t('swarm.graph.recentActivity')}</span>
        {messages.length === 0 ? (
          <p className={css.emptySmall}>{t('swarm.graph.noActivity')}</p>
        ) : (
          <ul className={css.activityList}>
            {messages.map((msg) => {
              const tone = classifyBoardMessage(msg)
              return (
                <li key={msg.seq} className={css.activityRow} data-tone={tone}>
                  <span className={css.actSeq}>#{msg.seq}</span>
                  <span className={css.actAuthor}>{msg.author}</span>
                  <span className={css.actText}>
                    {summarizeBoardMessage(msg.text, 120)}
                  </span>
                  <span className={css.actTime}>{formatBoardTime(msg.ts)}</span>
                </li>
              )
            })}
          </ul>
        )}
      </div>

      <div className={css.inspectorActions}>
        {!isCoordinator && (
          <button type="button" className={css.primaryBtn} onClick={onOpen}>
            {t('swarm.graph.openTranscript')}
          </button>
        )}
        {canAct && (
          <button type="button" className={css.secondaryBtn} onClick={onMention}>
            {t('swarm.graph.mentionMember', { name: node.id })}
          </button>
        )}
        {!isCoordinator && canAct && (
          <button
            type="button"
            className={css.dangerBtn}
            disabled={busy}
            onClick={onKill}
          >
            {t('swarm.action.kill')}
          </button>
        )}
      </div>
    </div>
  )
}

function EdgeInspector({
  edge,
  messages,
  onClose,
}: {
  edge: SwarmGraphEdge
  messages: SwarmBoardMessage[]
  onClose(): void
}) {
  const t = useT()
  return (
    <div className={css.inspectorBody}>
      <div className={css.inspectorHead}>
        <span className={css.inspectorTitle}>
          {t('swarm.graph.handoffTitle', {
            from: edge.from,
            to: edge.to,
            count: edge.count,
          })}
        </span>
        <button
          type="button"
          className={css.closeBtn}
          aria-label={t('panel.close')}
          onClick={onClose}
        >
          <XIcon size={12} />
        </button>
      </div>
      <ul className={css.activityList}>
        {messages.map((msg) => {
          const tone = classifyBoardMessage(msg)
          return (
            <li key={msg.seq} className={css.activityRow} data-tone={tone}>
              <span className={css.actSeq}>#{msg.seq}</span>
              <span className={css.actText}>{summarizeBoardMessage(msg.text, 160)}</span>
              <span className={css.actTime}>{formatBoardTime(msg.ts)}</span>
            </li>
          )
        })}
      </ul>
    </div>
  )
}
