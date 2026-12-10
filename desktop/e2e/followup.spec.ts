/** The two injected lanes share one card. While a turn runs, Enter is the
 * default lane (continue: answer when this turn would stop) and Ctrl/Cmd+Enter
 * is the explicit one (steer: interrupt at the next step boundary). */

import { expect, test, type Page } from '@playwright/test'

import { boot, initialState } from './harness'

const steerKey = process.platform === 'darwin' ? 'Meta+Enter' : 'Control+Enter'

test('Enter continues the running turn', async ({ page }) => {
  await boot(page, initialState({ running: true }))

  const input = page.locator('[data-composer-plate] textarea')
  // the busy placeholder is the discovery surface for both lanes
  await expect(input).toHaveAttribute('placeholder', /Ctrl\+Enter/)

  await input.fill('顺便把测试补上')
  await input.press('Enter')

  await expect(input).toHaveValue('')
  const sent = await page.evaluate(() =>
    (window.__ZEN_E2E__.calls as { type: string; text?: string }[]).filter(
      (call) => call.type === 'follow_up',
    ),
  )
  expect(sent).toHaveLength(1)
  expect(sent[0]?.text).toBe('顺便把测试补上')
})

test('the modifier steers instead of continuing', async ({ page }) => {
  await boot(page, initialState({ running: true }))

  const input = page.locator('[data-composer-plate] textarea')
  await input.fill('停一下')
  await input.press(steerKey)

  const sent = await page.evaluate(() =>
    (window.__ZEN_E2E__.calls as { type: string; text?: string }[]).filter(
      (call) => call.type === 'steer',
    ),
  )
  expect(sent).toHaveLength(1)
  expect(sent[0]?.text).toBe('停一下')
})

interface PendingRow {
  id: number
  lane: 'queue' | 'steer'
  text: string
  images: number
  created_at: number
}

async function setPending(page: Page, items: PendingRow[]) {
  await page.evaluate((pending) => {
    window.__ZEN_E2E__.pending = pending as never
  }, items)
}

test('a steering row can be taken back into the composer', async ({ page }) => {
  await boot(page, initialState({ running: true }))
  await setPending(page, [
    { id: 21, lane: 'steer', text: '停，先看日志', images: 0, created_at: 5 },
  ])
  const group = page.locator('[data-pending-card] [data-lane="steer"]')
  await expect(group).toContainText('停，先看日志', { timeout: 10_000 })

  await group.getByRole('button', { name: '取回' }).click()
  await expect(page.locator('[data-composer-plate] textarea')).toHaveValue('停，先看日志')
  await expect(group).toHaveCount(0)
})

test('a continuation row can be dropped on its own', async ({ page }) => {
  await boot(page, initialState({ running: true }))
  await setPending(page, [
    { id: 51, lane: 'continue', text: '顺便补测试', images: 0, created_at: 8 },
  ])

  const card = page.locator('[data-pending-card]')
  await expect(card).toContainText('顺便补测试', { timeout: 10_000 })
  await card.getByRole('button', { name: '丢弃' }).click()

  await expect
    .poll(() =>
      page.evaluate(() =>
        window.__ZEN_E2E__.calls.some(
          (call) =>
            call.type === 'session' &&
            call.op === 'pending_drop' &&
            call.pending_id === 51,
        ),
      ),
    )
    .toBe(true)
  await expect(card).toHaveCount(0)
})

test('a steering row can be sent now instead of waiting', async ({ page }) => {
  await boot(page, initialState({ running: true }))
  await setPending(page, [
    { id: 31, lane: 'steer', text: '先停下看日志', images: 0, created_at: 6 },
    { id: 32, lane: 'steer', text: '另一个想法', images: 0, created_at: 7 },
  ])
  const card = page.locator('[data-pending-card]')
  await expect(card).toContainText('先停下看日志', { timeout: 10_000 })

  // the row's own button, not the card's: the sibling row survives
  await card
    .getByRole('listitem')
    .filter({ hasText: '先停下看日志' })
    .getByRole('button', { name: '立即插话' })
    .click()

  await expect
    .poll(() =>
      page.evaluate(() =>
        window.__ZEN_E2E__.calls.some(
          (call) =>
            call.type === 'session' &&
            call.op === 'interrupt_pending' &&
            call.pending_id === 31,
        ),
      ),
    )
    .toBe(true)
  await expect(card).not.toContainText('先停下看日志')
  await expect(card).toContainText('另一个想法')
})

test('steering and continuation share one card', async ({ page }) => {
  // `continuing` must be seeded too: the old separate card only rendered above
  // zero, so without it this test's last assertion would pass on the old code
  // as well and prove nothing. Verified by re-adding the old card: it goes red.
  await boot(page, initialState({ running: true, continuing: 1 }))
  await setPending(page, [
    { id: 41, lane: 'steer', text: '停一下', images: 0, created_at: 1 },
    { id: 42, lane: 'continue', text: '顺便补测试', images: 0, created_at: 2 },
  ])
  const card = page.locator('[data-pending-card]')
  await expect(card).toHaveCount(1)
  await expect(card).toContainText('停一下')
  await expect(card).toContainText('顺便补测试')
  await expect(page.locator('[data-continuing-dock]')).toHaveCount(0)
})

test('with Enter set to newline, a run still steers on the modifier', async ({ page }) => {
  // The preference is read from localStorage at store init (`load()` in
  // state/stores.ts), so seed it before boot instead of reaching into the store.
  await page.addInitScript(() => {
    localStorage.setItem('zen.composer.enterToSend', 'false')
  })
  await boot(page, initialState({ running: true }))
  const input = page.locator('[data-composer-plate] textarea')
  await input.fill('别插队')
  await input.press(steerKey)

  await expect
    .poll(() =>
      page.evaluate(() =>
        window.__ZEN_E2E__.calls.some((call) => call.type === 'steer'),
      ),
    )
    .toBe(true)
  // the draft stayed a draft: the newline preference must not turn Enter into
  // a submit on the way out
  await expect(page.locator('[data-pending-card]')).toHaveCount(0)
})
