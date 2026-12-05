/** Approval preview parser: builds structured inline diffs for edit_file and
 * write_file and preserves readable command + raw-args inspection. */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { parseApprovalPreview } from '../src/ui/approval/approvalPreview.ts'

test('edit_file produces an inline unified diff preview', () => {
  const preview = parseApprovalPreview(
    'edit_file',
    JSON.stringify({
      path: 'src/app.py',
      old_text: 'x = 1\ny = 2',
      new_text: 'x = 10\ny = 2',
    }),
  )
  assert.equal(preview.summary, 'src/app.py')
  assert.ok(preview.diff !== null)
  assert.match(preview.diff, /^@@ -1,2 \+1,2 @@/)
  assert.match(preview.diff, /-x = 1/)
  assert.match(preview.diff, /\+x = 10/)
  assert.ok(preview.rawPretty !== null)
})

test('write_file produces an all-added diff preview and truncates long files', () => {
  const manyLines = Array.from({ length: 50 }, (_, i) => `line ${i + 1}`).join('\n')
  const preview = parseApprovalPreview(
    'write_file',
    JSON.stringify({ path: 'notes.txt', content: manyLines }),
  )
  assert.equal(preview.summary, 'notes.txt')
  assert.equal(preview.diffTruncated, true)
  assert.ok(preview.diff !== null)
  assert.match(preview.diff, /\+line 1/)
  assert.doesNotMatch(preview.diff, /\+line 50/)
})

test('bash includes optional cwd alongside command and leaves diff null', () => {
  const preview = parseApprovalPreview(
    'bash',
    JSON.stringify({ command: 'pytest -q', cwd: 'desktop' }),
  )
  assert.equal(preview.summary, 'pytest -q\n(cwd: desktop)')
  assert.equal(preview.diff, null)
})

test('malformed JSON falls back to raw args cleanly', () => {
  const preview = parseApprovalPreview('bash', '{"command": "echo hi"...')
  assert.equal(preview.summary, '{"command": "echo hi"...')
  assert.equal(preview.diff, null)
  assert.equal(preview.rawPretty, null)
})

test('long edit_file keeps both removed and added lines visible and flags replace_all', () => {
  const oldBlock = Array.from({ length: 40 }, (_, i) => `old ${i + 1}`).join('\n')
  const newBlock = Array.from({ length: 40 }, (_, i) => `new ${i + 1}`).join('\n')
  const preview = parseApprovalPreview(
    'edit_file',
    JSON.stringify({
      path: 'src/big.py',
      old_string: oldBlock,
      new_string: newBlock,
      replace_all: true,
    }),
  )
  assert.equal(preview.summary, 'src/big.py (replace_all)')
  assert.equal(preview.diffTruncated, true)
  assert.ok(preview.diff !== null)
  assert.match(preview.diff, /-old 1\n/)
  assert.match(preview.diff, /\+new 1\n/)
  assert.doesNotMatch(preview.diff, /-old 40/)
  assert.doesNotMatch(preview.diff, /\+new 40/)
})

test('empty write_file omits malformed empty hunk', () => {
  const preview = parseApprovalPreview(
    'write_file',
    JSON.stringify({ path: 'empty.txt', content: '' }),
  )
  assert.equal(preview.diff, null)
  assert.equal(preview.diffTruncated, false)
})
