/** Structured preview builder for the approval card.
 *
 * Turns raw JSON tool arguments into a human-scannable summary plus an
 * optional synthetic unified diff for `edit_file` / `write_file` so reviewers
 * see the exact lines about to land on disk instead of a bare file path.
 */

export interface ApprovalPreview {
  summary: string
  diff: string | null
  diffTruncated: boolean
  rawPretty: string | null
}

const MAX_PREVIEW_LINES = 36
const MAX_EDIT_SIDE_LINES = MAX_PREVIEW_LINES / 2

function splitLines(text: string): string[] {
  if (text === '') return []
  const lines = text.replaceAll('\r\n', '\n').split('\n')
  if (lines.length > 0 && lines[lines.length - 1] === '') lines.pop()
  return lines
}

function buildEditDiff(oldText: string, newText: string): { diff: string; truncated: boolean } {
  const oldLines = splitLines(oldText)
  const newLines = splitLines(newText)
  const oldTruncated = oldLines.length > MAX_EDIT_SIDE_LINES
  const newTruncated = newLines.length > MAX_EDIT_SIDE_LINES
  const oldKept = (oldTruncated ? oldLines.slice(0, MAX_EDIT_SIDE_LINES) : oldLines).map(
    (line) => `-${line}`,
  )
  const newKept = (newTruncated ? newLines.slice(0, MAX_EDIT_SIDE_LINES) : newLines).map(
    (line) => `+${line}`,
  )
  const body = [
    ...oldKept,
    ...(oldTruncated ? [` … (${oldLines.length - MAX_EDIT_SIDE_LINES} removed lines omitted)`] : []),
    ...newKept,
    ...(newTruncated ? [` … (${newLines.length - MAX_EDIT_SIDE_LINES} added lines omitted)`] : []),
  ]
  const header = `@@ -1,${oldLines.length} +1,${newLines.length} @@`
  return { diff: [header, ...body].join('\n'), truncated: oldTruncated || newTruncated }
}

function buildWriteDiff(content: string): { diff: string | null; truncated: boolean } {
  const lines = splitLines(content)
  if (lines.length === 0) return { diff: null, truncated: false }
  const truncated = lines.length > MAX_PREVIEW_LINES
  const kept = (truncated ? lines.slice(0, MAX_PREVIEW_LINES) : lines).map((line) => `+${line}`)
  const header = `@@ -0,0 +1,${lines.length} @@`
  return { diff: [header, ...kept].join('\n'), truncated }
}

export function parseApprovalPreview(toolName: string, rawArgs: string): ApprovalPreview {
  let parsed: Record<string, unknown> | null = null
  try {
    const value: unknown = JSON.parse(rawArgs)
    if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
      parsed = value as Record<string, unknown>
    }
  } catch {
    return { summary: rawArgs, diff: null, diffTruncated: false, rawPretty: null }
  }
  if (parsed === null) {
    return { summary: rawArgs, diff: null, diffTruncated: false, rawPretty: null }
  }

  const first =
    parsed.command ?? parsed.path ?? parsed.query ?? parsed.pattern ?? parsed.url
  let summary = typeof first === 'string' && first.trim() !== '' ? first : rawArgs
  if (toolName === 'bash' && typeof parsed.cwd === 'string' && parsed.cwd.trim() !== '') {
    summary = `${summary}\n(cwd: ${parsed.cwd})`
  }
  if (toolName === 'edit_file' && parsed.replace_all === true) {
    summary = `${summary} (replace_all)`
  }

  let diff: string | null = null
  let diffTruncated = false
  if (toolName === 'edit_file') {
    const oldVal = parsed.old_string ?? parsed.old_text ?? parsed.old
    const newVal = parsed.new_string ?? parsed.new_text ?? parsed.new
    if (typeof oldVal === 'string' && typeof newVal === 'string') {
      const built = buildEditDiff(oldVal, newVal)
      diff = built.diff
      diffTruncated = built.truncated
    }
  } else if (toolName === 'write_file' && typeof parsed.content === 'string') {
    const built = buildWriteDiff(parsed.content)
    diff = built.diff
    diffTruncated = built.truncated
  }

  const pretty = JSON.stringify(parsed, null, 2)
  const rawPretty = pretty !== summary && Object.keys(parsed).length > 1 ? pretty : null
  return { summary, diff, diffTruncated, rawPretty }
}

/** Extract the Swarm member name from a scoped `agentId` (`swarm:<name>`). */
export function swarmApprovalMember(agentId: string | null | undefined): string | null {
  if (typeof agentId !== 'string' || !agentId.startsWith('swarm:')) return null
  const name = agentId.slice('swarm:'.length).trim()
  return name === '' ? null : name
}
