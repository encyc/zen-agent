import { expect, test } from '@playwright/test'

import { boot, initialState } from './harness.ts'

/** A session with a couple of records, so the conversation (and therefore the
 * tab strip) renders instead of the empty-state hero. */
const transcript = [
  { kind: 'user', id: 'u1', text: '修复登录超时', timestamp: 1_764_300_000_000 },
  {
    kind: 'tool',
    id: 'v2',
    call_id: 'c1',
    name: 'bash',
    args_preview: 'pnpm test',
    args: { command: 'pnpm test' },
    status: 'ok',
    is_error: false,
    result_text: 'ok',
    duration_ms: 1200,
    started_at: 1_764_300_000_500,
  },
  {
    kind: 'assistant',
    id: 'a1',
    text: '改好了',
    timestamp: 1_764_300_002_000,
    duration_ms: 1400,
    first_token_at: 1_764_300_000_300,
  },
]

test('the conversation has chat and trace tabs', async ({ page }) => {
  await boot(page, initialState({ transcript }))
  await expect(page.getByRole('tab', { name: /对话|chat/i })).toBeVisible()
  await expect(page.getByRole('tab', { name: /轨迹|trace/i })).toBeVisible()
})

test('switching to trace paints the ledger', async ({ page }) => {
  await boot(page, initialState({ transcript }))
  await page.getByRole('tab', { name: /轨迹|trace/i }).click()
  await expect(page.locator('[data-trace-view]')).toBeVisible()
  await expect(page.locator('[data-trace-ledger]')).toBeVisible()
})

test('switching back to chat restores the conversation', async ({ page }) => {
  await boot(page, initialState({ transcript }))
  await page.getByRole('tab', { name: /轨迹|trace/i }).click()
  await expect(page.locator('[data-trace-view]')).toBeVisible()
  await page.getByRole('tab', { name: /对话|chat/i }).click()
  await expect(page.locator('[data-chat-pane]')).toBeVisible()
})

test('the trace tab hides the composer', async ({ page }) => {
  await boot(page, initialState({ transcript }))
  await expect(page.locator('[data-shell-composer]')).toBeVisible()
  await page.getByRole('tab', { name: /轨迹|trace/i }).click()
  // A read-only surface must not offer an input that sends nothing.
  await expect(page.locator('[data-shell-composer]')).toHaveCount(0)
  await page.getByRole('tab', { name: /对话|chat/i }).click()
  await expect(page.locator('[data-shell-composer]')).toBeVisible()
})
