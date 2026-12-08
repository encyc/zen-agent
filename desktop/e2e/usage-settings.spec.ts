/** The Settings「使用统计 / Usage」page: the trend chart's tooltip must
 * survive pointer rest, and the page must not refetch usage_stats in a
 * loop. Both regressed together once: `load` depended on `t`, and `useT`
 * hands out a fresh function per render — the fetch effect re-ran on every
 * commit, and each refetch's notMerge setOption tore the tooltip down
 * (flicker on move, gone at rest). */

import assert from 'node:assert/strict'
import { expect, test } from '@playwright/test'
import { boot, initialState } from './harness.ts'

const TREND = '[aria-label*="Token 趋势"]'

async function openUsage(page: import('@playwright/test').Page) {
  await boot(page, initialState())
  await page.getByRole('button', { name: '设置' }).click()
  await page.getByRole('button', { name: '使用统计' }).click()
  await expect(page.locator(`${TREND} canvas`).first()).toBeVisible()
}

const usageStatsCalls = (page: import('@playwright/test').Page) =>
  page.evaluate(
    () =>
      (window.__ZEN_E2E__.calls as { type?: string }[]).filter((call) => call.type === 'usage_stats').length,
  )

test('usage_stats is fetched once per mount, not in a loop', async ({ page }) => {
  await openUsage(page)
  const first = await usageStatsCalls(page)
  expect(first).toBeGreaterThanOrEqual(1)
  await page.waitForTimeout(1200)
  // A `t`-dependent load would keep fetching on every render commit.
  expect(await usageStatsCalls(page)).toBe(first)
})

test('the trend tooltip stays visible when the pointer rests on the plot', async ({ page }) => {
  await openUsage(page)
  const box = await page.locator(TREND).boundingBox()
  if (!box) throw new Error('trend chart not visible')
  const y = box.y + box.height * 0.55
  for (let i = 0; i <= 6; i++) {
    await page.mouse.move(box.x + box.width * (0.2 + i * 0.08), y, { steps: 2 })
    await page.waitForTimeout(60)
  }
  await page.waitForTimeout(600)
  // ECharts keeps the tooltip wrapper in the container while shown; the
  // refetch loop's notMerge setOption removed it entirely at rest.
  const tooltip = await page.evaluate((rootSel) => {
    const root = document.querySelector(rootSel)
    if (!root) return { present: false }
    const shown = [...root.querySelectorAll('div')].filter(
      (el) => getComputedStyle(el).position === 'absolute' && (el.textContent ?? '').length > 0,
    )
    return { present: shown.length > 0, text: shown[0]?.textContent?.slice(0, 40) ?? '' }
  }, TREND)
  expect(tooltip.present, `tooltip should stay mounted at rest: ${JSON.stringify(tooltip)}`).toBe(true)
})

test('heatmap rows carry weekday labels and a hovered cell shows a token popup', async ({ page }) => {
  await openUsage(page)
  const card = page.locator('[aria-label*="Token 活动"]')
  await expect(card).toBeVisible()

  // The y axis labels only Sun/Mon/Wed/Fri (sparse, GitHub-style); the
  // other rows stay empty so the rail doesn't crowd.
  const rows = page.locator('[data-role="heatmap-rows"] span')
  await expect(rows).toHaveCount(4)

  // Hovering a real cell pops a tooltip with that day's exact token count.
  await card.locator('span[data-date]').first().hover()
  const popup = page.locator('[data-role="heatmap-tip"]')
  await expect(popup).toBeVisible()
  const text = (await popup.textContent()) ?? ''
  assert.match(text, /\d{4}-\d{2}-\d{2}/)
  assert.match(text, /\d/)
  // Structured popup: a date title line plus one row per metric.
  await expect(popup.locator('[class*="tipTitle"]')).toHaveCount(1)
  await expect(popup.locator('[class*="tipRow"]')).toHaveCount(2)
})

test('model usage renders as a stacked bar chart', async ({ page }) => {
  await openUsage(page)
  const card = page.locator('[aria-label*="模型用量"]')
  await expect(card).toBeVisible()
  await expect(card.locator('canvas').first()).toBeVisible()
  // The old table's rows are gone; the chart carries the data now.
  await expect(card.locator('[class*="breakdownRow"]')).toHaveCount(0)
})
