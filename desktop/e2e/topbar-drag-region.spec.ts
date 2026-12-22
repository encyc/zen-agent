/** The top bar's window-drag contract, pinned against Tauri 2's own drag script
 * (tauri-2.12.5/src/window/scripts/drag.js, shipped as a webview init script).
 *
 * That script decides "does this mousedown drag the window?" with isDragRegion()
 * over the composed path: a bare `data-tauri-drag-region` only fires when the
 * target IS that element; `"deep"` covers the whole subtree; clickable elements
 * (button, input, …) block unless they carry the attribute; `"false"` blocks.
 *
 * The regression this guards: the bar used bare attributes on the bar and on
 * the title lane, and the lane's flex-1 heading sat between them — every mouse
 * position over the empty middle hit the heading first, walked up to a bare
 * ancestor that was not the target, and the window refused to drag. Only the
 * title hotzone and real controls may be no-drag inside the bar. */

import { expect, test } from '@playwright/test'
import { boot, initialState } from './harness.ts'

/** The isDragRegion() walk, kept faithful to tauri 2.12.5's drag.js. */
const DRAG_SCRIPT = `(function(){
  const CLICKABLE_TAGS = new Set(['A','BUTTON','INPUT','SELECT','TEXTAREA','LABEL','SUMMARY'])
  const ROLES = new Set(['button','link','menuitem','tab','checkbox','radio','switch','option'])
  function clickable(el) {
    return CLICKABLE_TAGS.has(el.tagName)
      || (el.hasAttribute('contenteditable') && el.getAttribute('contenteditable') !== 'false')
      || (el.hasAttribute('tabindex') && el.getAttribute('tabindex') !== '-1')
      || ROLES.has(el.getAttribute('role'))
  }
  return function isDragRegion(target) {
    const path = []
    let cur = target
    while (cur !== null && cur !== document.documentElement) { path.push(cur); cur = cur.parentElement }
    for (const el of path) {
      if (!(el instanceof HTMLElement)) continue
      const attr = el.getAttribute('data-tauri-drag-region')
      if (clickable(el) && attr === null) return false
      if (attr === null) continue
      if (attr === 'false') return false
      if (attr === 'deep') return true
      if (attr === '' || attr === 'true') return el === path[0]
    }
    return false
  }
})()`

interface Cell {
  x: number
  y: number
  drag: boolean
  inButton: boolean
}

/** Sweep the bar and classify every probe point the way Tauri would. */
async function sweep(page: import('@playwright/test').Page): Promise<Cell[]> {
  return page.evaluate((fnSrc) => {
    const isDragRegion = eval(fnSrc) as (el: Element) => boolean
    const out: { x: number; y: number; drag: boolean; inButton: boolean }[] = []
    for (let y = 4; y < 45; y += 8) {
      for (let x = 12; x < window.innerWidth - 8; x += 24) {
        const el = document.elementFromPoint(x, y)
        if (el === null) continue
        out.push({ x, y, drag: isDragRegion(el), inButton: el.closest('button') !== null })
      }
    }
    return out
  }, DRAG_SCRIPT)
}

test('顶栏除标题热区与控件外，处处可拖窗口', async ({ page }) => {
  await boot(page, initialState())
  const cells = await sweep(page)

  // Every no-drag point must sit on a real control (button or inside one).
  const strayNoDrag = cells.filter((c) => !c.drag && !c.inButton)
  expect(strayNoDrag).toEqual([])
  // The bar's empty middle — the reported dead zone — must drag.
  const mid = cells.filter((c) => c.x > 520 && c.x < 1150 && c.y > 8 && c.y < 40)
  expect(mid.length).toBeGreaterThan(10)
  expect(mid.every((c) => c.drag)).toBe(true)
})

test('标题热区本身不可拖，双击可改名', async ({ page }) => {
  await boot(page, initialState())
  const title = page.locator('[data-topbar-title]')
  await expect(title).toHaveAttribute('data-tauri-drag-region', 'false')
  await title.dblclick()
  await expect(page.getByRole('textbox', { name: '会话标题' })).toBeVisible()
})
