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

function splitLines(text: string): string[] {
  if (text === '') return []
  return text.replaceAll('\r\n', '\n').split('\n')
}

function buildEditDiff(oldText: string, newText: string): { diff: string; truncated: boolean } {
  const oldLines = splitLines(oldText)
  const newLines = splitLines(newText)
  const all = [
    ...oldLines.map((line) => `-${line}`),
    ...newLines.map((line) => `+${line}`),
  ]
  const truncated = all.length > MAX_PREVIEW_LINES
  const kept = truncated ? all.slice(0, MAX_PREVIEW_LINES) : all
  const header = `@@ -1,${oldLines.length} +1,${newLines.length} @@`
  return { diff: [header, ...kept].join('\n'), truncated }
}

function buildWriteDiff(content: string): { diff: string; truncated: boolean } {
  const lines = splitLines(content)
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
