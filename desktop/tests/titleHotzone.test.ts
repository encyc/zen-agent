/** The session-title hotzone: a text-hugging block that only appears on hover,
 * a hint that it renames on double-click, and drag-region discipline so the
 * rest of the bar still drags the window. These are source guards — the
 * interactions live in the Tauri drag script and CSS, neither of which the
 * node runner can mount. */

import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { zh, en } from '../src/i18n/messages.ts'

const SRC = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'src')
const topbar = fs.readFileSync(path.join(SRC, 'ui/ConversationTopbar.tsx'), 'utf8')
const css = fs.readFileSync(path.join(SRC, 'ui/ConversationTopbar.module.css'), 'utf8')

test('标题按钮是显式非拖区，且热区外仍可拖窗口', () => {
  assert.match(topbar, /data-topbar-title[\s\S]{0,200}data-tauri-drag-region="false"/)
  assert.match(topbar, /className=\{css\.titleWrap\}\s+data-tauri-drag-region/)
})

test('标题改名只由双击触发', () => {
  assert.match(topbar, /onDoubleClick=\{startEditing\}/)
  assert.doesNotMatch(topbar, /onClick=\{startEditing\}/)
})

test('悬停提示文案与底块存在', () => {
  assert.equal(zh['topbar.dblclickRename'], '双击重命名')
  assert.equal(en['topbar.dblclickRename'], 'Double-click to rename')
  assert.match(topbar, /className=\{css\.titleHint\}/)
  assert.match(css, /\.titleButton:hover[\s\S]{0,200}background:/)
  assert.match(css, /\.titleButton:hover \.titleHint[\s\S]{0,120}opacity:\s*1/)
})

test('热区所在标题栏不裁掉提示，且文字自己省略号', () => {
  // The hint hangs below the button; a clipping lane would swallow it, so
  // the ellipsis lives on .titleText instead of the lane.
  const lane = css.match(/\.titleWrap\s*\{[\s\S]*?\}/)?.[0] ?? ''
  assert.ok(lane.length > 0, '.titleWrap rule exists')
  assert.doesNotMatch(lane, /overflow:\s*hidden/)
  const text = css.match(/\.titleText\s*\{[\s\S]*?\}/)?.[0] ?? ''
  assert.match(text, /overflow:\s*hidden/)
  assert.match(text, /text-overflow:\s*ellipsis/)
})
