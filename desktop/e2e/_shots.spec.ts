/** TEMPORARY: capture the appearance switch before/after a change. Delete. */
import { expect, test } from '@playwright/test'
import { boot, initialState } from './harness.ts'

test.use({ deviceScaleFactor: 2, viewport: { width: 1280, height: 860 } })

const OUT = process.env.SHOT_DIR ?? '/tmp/zen-shots'

async function clipAround(
  page: import('@playwright/test').Page,
  selector: string,
  path: string,
  pad = 26,
) {
  const box = await page.locator(selector).first().boundingBox()
  if (box === null) throw new Error(`no box for ${selector}`)
  await page.screenshot({
    path,
    clip: {
      x: Math.max(0, box.x - pad),
      y: Math.max(0, box.y - pad),
      width: box.width + pad * 2,
      height: box.height + pad * 2,
    },
  })
}

/** Click a stop and hold every animation at `at` ms in the same task. */
async function clickAndFreeze(
  page: import('@playwright/test').Page,
  name: string,
  at: number,
) {
  await page.evaluate(
    ({ label, ms }) => {
      const stop = [...document.querySelectorAll('[role="radio"]')].find(
        (el) => el.getAttribute('aria-label') === label,
      )
      if (stop === undefined) throw new Error(`no stop ${label}`)
      void getComputedStyle(document.body).backgroundColor
      ;(stop as HTMLElement).click()
      for (const animation of document.getAnimations()) {
        animation.pause()
        animation.currentTime = ms
      }
    },
    { label: name, ms: at },
  )
}

test('appearance switch shots', async ({ page }) => {
  await boot(page, initialState())
  await page.waitForTimeout(400)

  await clipAround(page, '[data-sidebar-footer]', `${OUT}/footer-light.png`)

  await page.getByRole('radio', { name: '深色' }).first().click()
  await expect(page.locator('body')).toHaveAttribute('data-ds-dark-theme', '')
  await page.waitForTimeout(1400)
  await clipAround(page, '[data-sidebar-footer]', `${OUT}/footer-dark.png`)

  await clickAndFreeze(page, '浅色', 190)
  await clipAround(page, '[data-sidebar-footer]', `${OUT}/footer-mid.png`)
  await page.evaluate(() => {
    for (const animation of document.getAnimations()) {
      const timing = animation.effect?.getComputedTiming()
      if (timing?.iterations === Infinity) continue
      animation.finish()
    }
  })
  await page.waitForTimeout(600)

  await page.getByRole('button', { name: '设置' }).click()
  await page.waitForTimeout(700)
  await clipAround(page, '[role="radiogroup"]', `${OUT}/settings-light.png`, 40)

  await page.getByRole('radio', { name: '深色' }).click()
  await page.waitForTimeout(1400)
  await clipAround(page, '[role="radiogroup"]', `${OUT}/settings-dark.png`, 40)

  await clickAndFreeze(page, '浅色', 190)
  await clipAround(page, '[role="radiogroup"]', `${OUT}/settings-mid.png`, 40)

  await clickAndFreeze(page, '跟随系统', 320)
  await clipAround(page, '[role="radiogroup"]', `${OUT}/settings-mid2.png`, 40)
})
