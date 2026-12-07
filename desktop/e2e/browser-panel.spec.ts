import { expect, test } from '@playwright/test'
import { boot, emitFrame, initialState } from './harness.ts'

// 1x1 white JPEG base64 for offline canvas rendering verification.
const TINY_JPEG_B64 =
  '/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AVN//2Q=='

test('built-in browser auto-opens, renders live frame, handles takeover + Esc without cancelling run, and answers dialog', async ({
  page,
}) => {
  await boot(
    page,
    initialState({
      running: true,
      activeRoot: '/work/p',
      browserState: {
        phase: 'live',
        url: 'https://example.com/login',
        title: 'Login',
        takeover: false,
        waiting_calls: 0,
        viewport: { width: 1280, height: 800 },
      },
    }),
  )

  const activeProject = await page.evaluate(
    () =>
      ((window as unknown as { __ZEN_E2E__?: { activeRoot?: string } }).__ZEN_E2E__?.activeRoot ??
        ''),
  )

  // Background project state must be ignored (must NOT auto-open).
  await emitFrame(page, {
    type: 'event',
    project: '/work/other-project',
    session: '/sessions/a.jsonl',
    event: {
      type: 'browser',
      kind: 'state',
      phase: 'live',
      url: 'https://other.test/',
      takeover: false,
      waiting_calls: 0,
    },
  })
  await expect(page.locator('[data-browser-pane]')).toHaveCount(0)

  // Emit browser live state for active project & session -> right panel auto-opens.
  await emitFrame(page, {
    type: 'event',
    ...(activeProject ? { project: activeProject } : {}),
    session: '/sessions/a.jsonl',
    event: {
      type: 'browser',
      kind: 'state',
      phase: 'live',
      url: 'https://example.com/login',
      title: 'Login',
      takeover: false,
      waiting_calls: 0,
      viewport: { width: 1280, height: 800 },
    },
  })

  const browserPane = page.locator('[data-browser-pane]')
  await expect(browserPane).toBeVisible()
  await expect(browserPane).toContainText('example.com')

  // Push a JPEG frame; canvas renders without CSP violations.
  await emitFrame(page, {
    type: 'event',
    ...(activeProject ? { project: activeProject } : {}),
    session: '/sessions/a.jsonl',
    event: {
      type: 'browser',
      kind: 'frame',
      seq: 1,
      width: 1280,
      height: 800,
      data: TINY_JPEG_B64,
    },
  })

  // Click Take over -> takeover banner appears.
  await page.locator('[data-browser-takeover-btn]').click()
  await expect(page.locator('[data-browser-takeover-banner]')).toBeVisible()

  // Press Escape during takeover -> releases takeover and does NOT send cancel.
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-browser-takeover-banner]')).toHaveCount(0)
  const callsAfterEsc = await page.evaluate(
    () =>
      ((window as unknown as { __ZEN_E2E__: { calls: Record<string, unknown>[] } }).__ZEN_E2E__
        ?.calls ?? []),
  )
  expect(callsAfterEsc.some((c) => c.type === 'cancel')).toBe(false)
  expect(
    callsAfterEsc.some((c) => c.type === 'browser_takeover' && c.on === false),
  ).toBe(true)

  // Emit JS confirm dialog -> overlay appears and OK sends browser_dialog.
  await emitFrame(page, {
    type: 'event',
    ...(activeProject ? { project: activeProject } : {}),
    session: '/sessions/a.jsonl',
    event: {
      type: 'browser',
      kind: 'state',
      phase: 'live',
      url: 'https://example.com/login',
      takeover: false,
      dialog: { kind: 'confirm', message: '确认提交？' },
      viewport: { width: 1280, height: 800 },
    },
  })
  await expect(page.locator('[data-browser-dialog]')).toContainText('确认提交？')
  await page.locator('[data-browser-dialog-ok]').click()
  const callsAfterDialog = await page.evaluate(
    () =>
      ((window as unknown as { __ZEN_E2E__: { calls: Record<string, unknown>[] } }).__ZEN_E2E__
        ?.calls ?? []),
  )
  expect(
    callsAfterDialog.some((c) => c.type === 'browser_dialog' && c.accept === true),
  ).toBe(true)
})

test('unavailable browser shows reason and fallback button updates builtin_browser pref', async ({
  page,
}) => {
  await boot(
    page,
    initialState({
      running: false,
      browserState: {
        phase: 'unavailable',
        reason: '没找到 Chrome',
        takeover: false,
        waiting_calls: 0,
      },
    }),
  )

  await page.getByRole('button', { name: '打开工作面板' }).click()
  await page.getByRole('button', { name: '打开工作面板标签' }).click()
  await page.locator('[data-launcher-item="browser"]').click()

  const overlay = page.locator('[data-browser-overlay="unavailable"]')
  await expect(overlay).toBeVisible()
  await expect(overlay).toContainText('没找到 Chrome')

  await page.locator('[data-browser-fallback-btn]').click()
  const calls = await page.evaluate(
    () =>
      ((window as unknown as { __ZEN_E2E__: { calls: Record<string, unknown>[] } }).__ZEN_E2E__
        ?.calls ?? []),
  )
  expect(
    calls.some(
      (c) => c.type === 'set_pref' && c.name === 'builtin_browser' && c.value === false,
    ),
  ).toBe(true)
})
