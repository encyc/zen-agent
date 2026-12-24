/** The transcript: the topbar crumb with inline rename, settled tool
 * steps expanded by default, the bounded window over long transcripts,
 * the width handles with their minimap, and undo/compact from the row
 * menu. */

import assert from 'node:assert/strict'
import { expect, test } from '@playwright/test'
import { boot, initialState } from './harness.ts'

test('the topbar shows the project crumb and renames the current session inline', async ({
  page,
}) => {
  await boot(page, initialState())
  await expect(page.locator('[data-topbar-project]')).toContainText('p')
  await expect(page.locator('[data-topbar-project] svg')).toBeVisible()
  await expect(page.locator('[data-topbar-sep]')).toHaveText('/')
  await page.getByRole('button', { name: '重命名会话标题' }).click()
  const input = page.getByRole('textbox', { name: '会话标题' })
  await input.fill('新的标题')
  await input.press('Enter')
  await expect(page.locator('[data-topbar-title]')).toHaveText('新的标题')
  await expect(page.getByRole('alert')).toHaveCount(0)
  await expect
    .poll(() =>
      page.evaluate(() =>
        window.__ZEN_E2E__.calls.some(
          (call) => call.type === 'command' && call.name === 'rename' && call.argument === '新的标题',
        ),
      ),
    )
    .toBe(true)
})
test('a settled turn keeps its tool steps expanded by default', async ({ page }) => {
  await boot(
    page,
    initialState({
      running: false,
      transcript: [
        { kind: 'user', id: 'u1', text: 'go', timestamp: 1 },
        { kind: 'assistant', id: 'a1', text: 'done', timestamp: 2, duration_ms: 900 },
        {
          id: 't1',
          kind: 'tool',
          call_id: 'c1',
          name: 'read_file',
          args_preview: '{"path":"a.ts"}',
          args: { path: 'a.ts' },
          status: 'ok',
          result_text: 'file',
          duration_ms: 400,
        },
        {
          id: 't2',
          kind: 'tool',
          call_id: 'c2',
          name: 'bash',
          args_preview: '{"command":"ls"}',
          args: { command: 'ls' },
          status: 'ok',
          result_text: 'a.ts',
          duration_ms: 600,
        },
      ],
    }),
  )
  const fold = page.getByRole('button', { name: /已处理.*步骤/ })
  await expect(fold).toBeVisible()
  await expect(fold).toHaveAttribute('aria-expanded', 'true')
  await expect(page.getByText('read_file')).toBeVisible()
  await fold.click()
  await expect(fold).toHaveAttribute('aria-expanded', 'false')
  await expect(page.getByText('read_file')).toHaveCount(0)
})
test('a long transcript mounts a bounded window and reveals earlier turns on demand', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 720 })
  const transcript = Array.from({ length: 150 }, (_, index) => [
    { kind: 'user', id: `u${index}`, text: `第 ${index} 轮提问`, timestamp: index * 2 + 1 },
    { kind: 'assistant', id: `a${index}`, text: `回复 ${index}`, timestamp: index * 2 + 2 },
  ]).flat()
  await boot(page, initialState({ running: false, transcript }))

  const rows = page.locator('[data-chat-flow] [data-minimap-id]')
  const earlier = page.locator('[data-earlier]')
  const dashes = page.locator('[data-minimap-dash]')
  await expect(rows).toHaveCount(60)
  // The rail covers the whole session, including turns not yet mounted.
  await expect(dashes).toHaveCount(150)
  await expect(earlier).toHaveText('显示更早的 240 条')
  // The trailing window keeps the newest turn and drops the oldest rows.
  await expect(page.locator('[data-minimap-id="a149"]')).toHaveCount(1)
  await expect(page.locator('[data-minimap-id="u0"]')).toHaveCount(0)

  await earlier.click()
  await expect(rows).toHaveCount(100)
  await expect(earlier).toHaveText('显示更早的 200 条')

  // Clicking a dash above the mounted window mounts everything down to it.
  await dashes.first().click()
  await expect(rows).toHaveCount(300)
  await expect(page.locator('[data-minimap-id="u0"]')).toHaveCount(1)
})
test('the band fills the center column and follows the window; the minimap marks each turn', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1100, height: 900 })
  await boot(
    page,
    initialState({
      running: false,
      transcript: [
        { kind: 'user', id: 'u1', text: 'go', timestamp: 1 },
        {
          kind: 'assistant',
          id: 'a1',
          text: '段落与工具行共用一条右边缘。'.repeat(20),
          timestamp: 2,
        },
        {
          id: 't1',
          kind: 'tool',
          call_id: 'c1',
          name: 'read_file',
          args_preview: '{"path":"a.ts"}',
          args: { path: 'a.ts' },
          status: 'ok',
          result_text: 'file',
          duration_ms: 400,
        },
      ],
    }),
  )
  await expect(page.locator('[data-minimap-dash]').first()).toBeVisible()
  // Only the user's own turns get a dash; the assistant reply does not.
  await expect(page.locator('[data-minimap-dash]')).toHaveCount(1)
  // The manual width handles are gone: the band is the center column less its
  // two gutters, not a 760px plateau the window cannot move.
  await expect(page.locator('[data-chat-width-handles]')).toHaveCount(0)
  // Measure the shapes that carry the band: the transcript lane, a prose
  // paragraph and a tool row. No class names: CSS Modules hash them.
  const geometry = () =>
    page.evaluate(() => {
      const box = (el: Element | null) => {
        if (el === null) return null
        const r = el.getBoundingClientRect()
        return { left: Math.round(r.left), right: Math.round(r.right), width: Math.round(r.width) }
      }
      const flow = document.querySelector('[data-chat-flow]')
      const prose = flow?.querySelector('div[data-selectable] p') ?? null
      const toolRow = flow?.querySelector('[data-tool] button') ?? null
      return {
        center: box(document.querySelector('[data-shell-center]')),
        flow: box(flow),
        prose: box(prose),
        toolRow: box(toolRow),
      }
    })
  const before = await geometry()
  assert.ok(before.center !== null && before.flow !== null)
  assert.ok(before.prose !== null && before.toolRow !== null)
  // The band is the center column less its two 24px gutters — no 760px plateau
  // — capped at 1000px.
  assert.equal(before.flow.width, Math.min(1000, before.center.width - 48))
  // Prose reaches the band: the retired 600px reading measure no longer caps it,
  // and the paragraph ends where the tool row ends.
  assert.ok(
    before.prose.width > 600,
    `prose ${before.prose.width} must exceed the retired 600px measure`,
  )
  assert.ok(
    Math.abs(before.prose.right - before.toolRow.right) <= 2,
    `prose right ${before.prose.right} vs tool row right ${before.toolRow.right}`,
  )
  // Widening the window widens the band; it is not capped at the retired 900px
  // drag ceiling either.
  assert.ok(before.flow.width < 1000, `band ${before.flow.width} must start below the cap`)
  await page.setViewportSize({ width: 1400, height: 900 })
  await expect
    .poll(async () => (await geometry()).flow?.width ?? 0)
    .toBeGreaterThan(before.flow.width + 100)
  // At the 1000px ceiling the band stops while the center column keeps growing,
  // and prose still ends where the tool row ends.
  await page.setViewportSize({ width: 2600, height: 900 })
  const wide = await geometry()
  assert.ok(wide.center !== null && wide.flow !== null)
  assert.ok(wide.prose !== null && wide.toolRow !== null)
  assert.ok(wide.center.width - 48 > 1000, `center ${wide.center.width} must exceed the cap`)
  assert.equal(wide.flow.width, 1000)
  assert.ok(
    Math.abs(wide.prose.right - wide.toolRow.right) <= 2,
    `prose right ${wide.prose.right} vs tool row right ${wide.toolRow.right}`,
  )
})
test('undo and compact are composer commands, not row-menu entries', async ({ page }) => {
  await boot(page, initialState({ running: false }))
  // They rewrite the conversation on screen, so the row menu leaves them out…
  await page.locator('[data-session-path="/sessions/a.jsonl"] [data-action="menu"]').click()
  await expect(page.getByRole('menuitem', { name: '撤销上一轮' })).toHaveCount(0)
  await expect(page.getByRole('menuitem', { name: '压缩上下文' })).toHaveCount(0)
  await page.keyboard.press('Escape')
  // …and the composer command still reaches the session op.
  const input = page.locator('[data-composer-plate] textarea')
  await input.fill('/compact')
  // The first Enter accepts the slash menu's completion; the second sends.
  await input.press('Enter')
  await input.press('Enter')
  await expect
    .poll(() =>
      page.evaluate(() =>
        window.__ZEN_E2E__.calls.some(
          (call) => call.type === 'command' && call.name === 'compact',
        ),
      ),
    )
    .toBe(true)
})
test('reasoning renders as markdown inside the thinking card', async ({ page }) => {
  await boot(
    page,
    initialState({
      running: false,
      transcript: [
        { kind: 'user', id: 'u1', text: 'go', timestamp: 1 },
        {
          kind: 'assistant',
          id: 'a1',
          text: 'done',
          thinking: '## Plan\n\n- read **views.py**\n- run `npm test`',
          timestamp: 2,
        },
      ],
    }),
  )
  await page.getByTestId('thinking-row').getByRole('button').click()
  const body = page.getByTestId('thinking-body')
  await expect(body.locator('strong')).toHaveText('views.py')
  await expect(body.locator('li')).toHaveCount(2)
  await expect(body.locator('code')).toContainText('npm test')
  // The collapsed summary keeps the text, not the markers.
  await expect(page.getByTestId('thinking-row')).not.toContainText('##')
})
