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
const base = fs.readFileSync(path.join(SRC, 'styles/base.css'), 'utf8')

/** The title button's JSX, from its tag to the closing </button>. */
const titleButton = topbar.match(/<button[^>]*data-topbar-title[\s\S]*?<\/button>/)?.[0] ?? ''
/** The hotzone block around it, from <span className={css.titleHotzone}> to the closing span. */
const hotzone = topbar.match(/className=\{css\.titleHotzone\}[\s\S]*?<\/h1>/)?.[0] ?? ''

test('标题按钮是显式非拖区，且热区外仍可拖窗口', () => {
  assert.match(topbar, /data-topbar-title[\s\S]{0,200}data-tauri-drag-region="false"/)
  assert.match(topbar, /className=\{css\.titleWrap\}\s+data-tauri-drag-region/)
})

test('标题改名由双击触发，单击也保留键盘可达', () => {
  assert.match(titleButton, /onDoubleClick=\{startEditing\}/)
  assert.match(titleButton, /onClick=\{startEditing\}/)
})

test('提示气泡在按钮外，不污染按钮文本内容', () => {
  // e2e pins [data-topbar-title]'s textContent to the session title and
  // aria-hidden does not exclude it, so the hint must live beside the button,
  // absolutely positioned so it neither pushes layout nor clips.
  assert.ok(titleButton.length > 0, 'title button renders')
  assert.ok(!titleButton.includes('css.titleHint'), 'hint is outside the button')
  assert.ok(hotzone.includes('css.titleHint'), 'hint is in the hotzone block')
  assert.match(css, /\.titleHint\s*\{[^}]*position:\s*absolute/)
  assert.match(css, /\.titleHint\s*\{[^}]*pointer-events:\s*none/)
  const zone = css.match(/\.titleHotzone\s*\{[\s\S]*?\}/)?.[0] ?? ''
  assert.doesNotMatch(zone, /overflow:\s*hidden/)
})

test('悬停提示文案与底块存在', () => {
  assert.equal(zh['topbar.dblclickRename'], '双击重命名')
  assert.equal(en['topbar.dblclickRename'], 'Double-click to rename')
  assert.match(css, /\.titleHotzone:hover\s*\{[^}]*background:/)
  assert.match(css, /\.titleHotzone:hover \.titleHint[\s\S]{0,120}opacity:\s*1/)
})

test('热区所在标题栏不裁掉提示，且文字自己省略号', () => {
  // The hint hangs below the block; a clipping lane would swallow it, so the
  // ellipsis lives on the button text instead of the lane.
  const lane = css.match(/\.titleWrap\s*\{[\s\S]*?\}/)?.[0] ?? ''
  assert.ok(lane.length > 0, '.titleWrap rule exists')
  assert.doesNotMatch(lane, /overflow:\s*hidden/)
  const button = css.match(/\.titleButton\s*\{[\s\S]*?\}/)?.[0] ?? ''
  assert.match(button, /overflow:\s*hidden/)
  assert.match(button, /text-overflow:\s*ellipsis/)
})

test('显式非拖区在 CSS 里不是 drag，而是 no-drag', () => {
  // base.css matches by attribute presence, so `data-tauri-drag-region="false"`
  // would otherwise compute app-region: drag on Windows (wry WebView2 non-client
  // region) and swallow the click/hover the hotzone depends on.
  assert.match(base, /\[data-tauri-drag-region\]:not\(\[data-tauri-drag-region='false'\]\)\s*\{[^}]*app-region:\s*drag/)
  assert.match(base, /\[data-tauri-drag-region='false'\]\s*\{[^}]*app-region:\s*no-drag/)
})
