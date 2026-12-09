/** Tool call card — the dsh ToolRow shape: one collapsible row with icon,
 * title, summary, state cue, duration/diff totals suffix, and a lazily
 * mounted body (diff block, terminal-ish output, or IN/OUT card). */

import { memo, useEffect, useMemo, useRef, useState } from 'react'
import clsx from 'clsx'
import type { ToolNode } from '../../state/chatStore'
import { useAppStore } from '../../state/appStore'
import { useSessionStore, useWorkPanelStore } from '../../state/stores'
import { useShellSlots } from '../../shell/index.ts'
import { useT } from '../../i18n/locale'
import type { FsReadResult, WorkspaceFile } from '../../rpc/types'
import { toWorkspacePath } from '../../shared/workspacePath.ts'
import { clip, clipTail, textLength } from '../../shared/text.ts'
import { readImageTarget } from './readImagePreview'
import { ChartCard } from './ChartCard'
import { ImageLightbox } from './ImageLightbox'
import {
  ActivityIcon,
  BotIcon,
  CheckIcon,
  ChevronRightIcon,
  FileIcon,
  ListTodoIcon,
  PanelRightIcon,
  SearchIcon,
  TerminalIcon,
  WarningIcon,
} from '../icons'
import { StateDot, TextShimmer } from '../primitives'
import { formatDuration } from '../format'
import { toolCue } from '../toolState'
import { CopyAction } from './TurnActions'
import css from './ToolRowView.module.css'

const DIFF_MAX_LINES = 400
const OUTPUT_MAX_CHARS = 8000
const ARGS_BODY_LIMIT = 4000

const FAMILY_ICONS: Record<string, (props: { size?: number }) => React.ReactNode> = {
  read_file: FileIcon,
  read_image: FileIcon,
  render_chart: ActivityIcon,
  list_dir: FileIcon,
  glob: SearchIcon,
  grep: SearchIcon,
  bash: TerminalIcon,
  wait: TerminalIcon,
  write_file: FileIcon,
  edit_file: FileIcon,
  web_search: ActivityIcon,
  fetch: ActivityIcon,
  task: BotIcon,
  todo: ListTodoIcon,
}

/** The operation hue role a tool rides (--zen-op-*); unknown tools stay
 * neutral. Roles are fixed across palettes — each theme supplies its own
 * values, so the coding survives a palette switch. */
export type ToolFamily = 'read' | 'search' | 'exec' | 'write' | 'edit' | 'think' | 'task'

const TOOL_FAMILIES: Record<string, ToolFamily> = {
  read_file: 'read',
  read_image: 'read',
  render_chart: 'read',
  list_dir: 'read',
  glob: 'search',
  grep: 'search',
  web_search: 'search',
  fetch: 'search',
  bash: 'exec',
  wait: 'exec',
  write_file: 'write',
  edit_file: 'edit',
  task: 'task',
  todo: 'think',
}

function titleFor(name: string): string {
  return name
}

function summaryFor(node: ToolNode): string {
  const args = node.args
  const get = (key: string): string => {
    const value = args[key]
    return typeof value === 'string' ? value : ''
  }
  switch (node.name) {
    case 'bash':
    case 'wait':
      return get('command') || node.argsPreview
    case 'read_file':
    case 'read_image':
    case 'write_file':
    case 'edit_file':
    case 'list_dir':
      return get('path') || node.argsPreview
    case 'render_chart':
      return get('title') || node.argsPreview
    case 'glob':
      return get('pattern') || node.argsPreview
    case 'grep':
      return get('pattern') || node.argsPreview
    case 'web_search':
      return get('query') || node.argsPreview
    case 'fetch':
      return get('url') || node.argsPreview
    case 'task':
      return get('name') || get('description') || node.argsPreview
    case 'todo':
      return String(args.op ?? '') || node.argsPreview
    default:
      return node.argsPreview
  }
}

interface DiffLine {
  kind: 'add' | 'del' | 'ctx' | 'meta'
  text: string
}

function parseDiff(diff: string): { lines: DiffLine[]; added: number; removed: number; truncated: boolean } {
  const rawLines = diff.split('\n')
  const lines: DiffLine[] = []
  let added = 0
  let removed = 0
  for (const raw of rawLines.slice(0, DIFF_MAX_LINES)) {
    if (raw.startsWith('+++') || raw.startsWith('---')) {
      lines.push({ kind: 'meta', text: raw })
    } else if (raw.startsWith('+')) {
      lines.push({ kind: 'add', text: raw.slice(1) })
      added += 1
    } else if (raw.startsWith('-')) {
      lines.push({ kind: 'del', text: raw.slice(1) })
      removed += 1
    } else if (raw.startsWith('@@')) {
      lines.push({ kind: 'meta', text: raw })
    } else {
      lines.push({ kind: 'ctx', text: raw.startsWith(' ') ? raw.slice(1) : raw })
    }
  }
  return { lines, added, removed, truncated: rawLines.length > DIFF_MAX_LINES }
}

export const ToolRowView = memo(function ToolRowView({ node }: { node: ToolNode }) {
  const t = useT()
  const [open, setOpen] = useState(false)
  const running = node.state === 'running'
  const cue = toolCue(node.state)
  const summary = running && node.progress ? node.progress : summaryFor(node)
  const isTask = node.name === 'task'
  const taskName =
    typeof node.args.name === 'string' && node.args.name.trim() !== ''
      ? node.args.name
      : 'task'
  // A task row is a door to the work panel, not an inline IN/OUT card: the
  // child's conversation is too wide for the folded process body.
  const expandable = !running && !isTask
  const hasDiff = node.diff !== null
  const diff = useMemo(() => (hasDiff ? parseDiff(node.diff ?? '') : null), [hasDiff, node.diff])
  // The tail matters (a failure's cause is the last line), so the cut is at
  // the front — still by code point, so a cut emoji never renders as ◆.
  const output = node.resultText
    ? `${textLength(node.resultText) > OUTPUT_MAX_CHARS ? '…\n' : ''}${clipTail(node.resultText, OUTPUT_MAX_CHARS)}`
    : ''
  const Icon = FAMILY_ICONS[node.name] ?? FileIcon
  const family = TOOL_FAMILIES[node.name]
  const target = useMemo(() => readImageTarget(node), [node])
  const imagePath = target === null ? null : target.path
  // The result event carries the picture itself (result_images), so the
  // preview shows what the model saw - including paths outside the workspace
  // (/tmp screenshots), which the panel's fs_read would refuse. The fs_read
  // fetch below is only the fallback for results that shipped no images.
  const inlineImages = node.resultImages ?? []
  const hasInline = inlineImages.length > 0
  const [image, setImage] = useState<WorkspaceFile | null>(null)
  const [imageState, setImageState] = useState<'idle' | 'loading' | 'ready' | 'error'>('idle')
  const [zoomPane, setZoomPane] = useState<HTMLElement | null>(null)
  const fetchStarted = useRef(false)
  // The zoom mask portals into the chat pane (found at click time) so it
  // covers the conversation area only, never the sidebar or the work rail.
  const rootRef = useRef<HTMLDivElement | null>(null)
  const zoomSrc = hasInline
    ? (inlineImages[0]?.data_url ?? null)
    : image !== null && image.kind === 'image'
      ? image.data_url
      : null

  // The image loads on first expansion (user request): the folded card stays
  // as-is and no bytes move until the person opens the body. One fetch per
  // card, guarded by a ref — the guard must NOT be `imageState` in the dep
  // array, and the fetch must carry no stale-flag cleanup: setting
  // `loading` re-renders and re-runs the effect, whose cleanup would mark
  // the in-flight request stale before its answer lands (the endless-
  // loading bug this replaces). React drops setState after unmount anyway.
  useEffect(() => {
    if (!open || imagePath === null || hasInline || fetchStarted.current) return
    fetchStarted.current = true
    setImageState('loading')
    const path = toWorkspacePath(imagePath, useAppStore.getState().project)
    useAppStore
      .getState()
      .client()
      .send<FsReadResult>({ type: 'fs_read', path }, 8000)
      .then((result) => {
        // read_image only ever produces images, but the file may have changed
        // since the call ran; anything else reads as a failed preview.
        if (result.ok === true && result.file.kind === 'image') {
          setImage(result.file)
          setImageState('ready')
        } else {
          setImageState('error')
        }
      })
      .catch(() => setImageState('error'))
  }, [open, imagePath, hasInline])

  const inlineRenderer = useShellSlots().chatInlineRenderer
  const currentSessionPath = useSessionStore((state) => state.currentPath)
  const inlineContent = inlineRenderer?.({
    kind: 'tool',
    node,
    sessionPath: currentSessionPath,
  })
  return (
    <div
      ref={rootRef}
      className={css.root}
      data-state={node.state}
      data-tool={node.name}
      data-family={family}
    >
      <button
        type="button"
        className={css.row}
        title={isTask ? t('panel.openSubagent') : undefined}
        onClick={() => {
          if (isTask) {
            useWorkPanelStore.getState().openSubagent({
              callId: node.callId,
              name: taskName,
            })
            return
          }
          if (expandable) setOpen((value) => !value)
        }}
        aria-expanded={isTask ? undefined : open}
      >
        <span className={css.chevron}>
          {expandable ? <ChevronRightIcon size={10} /> : null}
        </span>
        <span className={css.leading}>
          <Icon size={13} />
        </span>
        <span className={css.title}>{titleFor(node.name)}</span>
        <span className={css.summary}>
          {running ? <TextShimmer>{summary}</TextShimmer> : summary}
        </span>
        {diff !== null && node.state === 'ok' && (
          <span className={clsx(css.suffix, css.diffStat)}>
            <span className={css.added}>+{diff.added}</span>{' '}
            <span className={css.removed}>-{diff.removed}</span>
          </span>
        )}
        {isTask && (
          <span className={css.panelHint} aria-hidden>
            <PanelRightIcon size={12} />
          </span>
        )}
        {cue.kind === 'running' ? (
          <StateDot state="running" size={7} />
        ) : cue.kind === 'failed' ? (
          <span className={css.errorCue}>
            <WarningIcon size={12} />
            <span>{t(cue.label)}</span>
          </span>
        ) : cue.kind === 'stopped' ? (
          <span className={css.interruptedCue}>
            {node.durationMs !== null && node.durationMs !== undefined && (
              <span>{formatDuration(node.durationMs)}</span>
            )}
            <span>{t(cue.label)}</span>
          </span>
        ) : (
          <span className={css.okCue}>
            {node.durationMs !== null && node.durationMs !== undefined && (
              <span>{formatDuration(node.durationMs)}</span>
            )}
            <CheckIcon size={11} />
          </span>
        )}
      </button>
      {/* A finished render_chart draws its card right under the row, folded or
          not — the row's own IN/OUT stays behind the chevron. Historic charts
          keep rendering with the pref off: the switch gates the tool's
          registration, never the transcript. */}
      {node.name === 'render_chart' && !node.isError && node.state !== 'running' && (
        <ChartCard args={node.args} />
      )}
      {open && (
        <div className={css.bodyWrap}>
          {target !== null && (
            <div className={css.imageCard}>
              {hasInline ? (
                inlineImages.map((img, index) => (
                  <button
                    key={index}
                    type="button"
                    className={css.imageButton}
                    onClick={() => setZoomPane(rootRef.current?.closest<HTMLElement>('[data-chat-pane]') ?? null)}
                    aria-label={t('tool.zoomImage')}
                  >
                    <img
                      className={css.imagePreview}
                      src={img.data_url}
                      alt={inlineImages.length > 1 ? `${target.path} (${index + 1})` : target.path}
                    />
                  </button>
                ))
              ) : imageState === 'loading' ? (
                <div className={css.imageNote}>{t('panel.files.loading')}</div>
              ) : imageState === 'error' ? (
                <div className={css.imageNote}>{t('panel.files.error')}</div>
              ) : image !== null && image.kind === 'image' ? (
                <button
                  type="button"
                  className={css.imageButton}
                  onClick={() => setZoomPane(rootRef.current?.closest<HTMLElement>('[data-chat-pane]') ?? null)}
                  aria-label={t('tool.zoomImage')}
                >
                  <img className={css.imagePreview} src={image.data_url} alt={target.path} />
                </button>
              ) : null}
            </div>
          )}
          {diff !== null && (
            <div className={css.diffWrap}>
              <div className={css.blockHead}>
                <span className={css.ioLabel}>{t('tool.diff')}</span>
                <CopyAction text={node.diff ?? ''} />
              </div>
              <div className={css.diffBlock} data-selectable>
                {diff.lines.map((line, index) => (
                  <div key={index} className={css.diffLine} data-kind={line.kind}>
                    <span className={css.diffMarker}>
                      {line.kind === 'add' ? '+' : line.kind === 'del' ? '-' : ''}
                    </span>
                    <span className={css.diffText}>{line.text || ' '}</span>
                  </div>
                ))}
                {diff.truncated && <div className={css.diffLine}>…</div>}
              </div>
            </div>
          )}
          {!hasDiff && (
            <div className={css.ioCard} data-selectable>
              {Object.keys(node.args).length > 0 && (
                <div className={css.ioSection}>
                  <div className={css.blockHead}>
                    <span className={css.ioLabel}>{t('tool.input')}</span>
                    <CopyAction text={formatArgs(node.args)} />
                  </div>
                  <pre className={css.ioText}>{formatArgs(node.args)}</pre>
                </div>
              )}
              {output !== '' && (
                <div className={css.ioSection}>
                  <div className={css.blockHead}>
                    <span className={css.ioLabel}>{t('tool.output')}</span>
                    <CopyAction text={output} />
                  </div>
                  <pre className={css.ioText} data-error={node.isError || undefined}>
                    {output}
                  </pre>
                </div>
              )}
            </div>
          )}
        </div>
      )}
      {inlineContent !== null && inlineContent !== undefined && inlineContent !== false && (
        <div data-chat-inline-slot="tool">{inlineContent}</div>
      )}
      {zoomPane !== null && target !== null && zoomSrc !== null && (
        <ImageLightbox src={zoomSrc} alt={target.path} mount={zoomPane} onClose={() => setZoomPane(null)} />
      )}
    </div>
  )
})

function formatArgs(args: Record<string, unknown>): string {
  return clip(JSON.stringify(args, null, 2), ARGS_BODY_LIMIT, '...')
}
