/** First launch, branding and the update surface: the home hero, the
 * about page's wordmark and update button, sidebar notifications and
 * the live light that breathes while a turn streams. */

import assert from 'node:assert/strict'
import { expect, test, type Page } from '@playwright/test'
import { boot, emitFrame, initialState, presetState } from './harness.ts'

/** The keys a keyframe carries besides the properties it animates. */
const KEYFRAME_META = new Set(['offset', 'computedOffset', 'easing', 'composite'])

test('a returning user lands on the home hero and auto-connects', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('zen.last.cwd', '/work'))
  await presetState(page, initialState())
  await page.goto('/')
  await expect(page.getByRole('heading', { level: 1, name: /ZenAgent/ })).toBeVisible()
  await expect(page.locator('[data-shell-composer]')).toBeVisible()
  await expect(page.locator('[data-home-hero]')).toBeVisible()
})
test('the home hero shows the padded app icon', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('zen.last.cwd', '/work'))
  await presetState(page, initialState())
  await page.goto('/')
  const logo = page.locator('[data-home-hero] [data-home-logo]')
  await expect(logo).toBeVisible()
  const metrics = await logo.evaluate(async (element) => {
    const img = element as HTMLImageElement
    await img.decode()
    const canvas = document.createElement('canvas')
    canvas.width = img.naturalWidth
    canvas.height = img.naturalHeight
    const context = canvas.getContext('2d')!
    context.drawImage(img, 0, 0)
    const { data } = context.getImageData(0, 0, canvas.width, canvas.height)
    let left = canvas.width
    let top = canvas.height
    let right = -1
    let bottom = -1
    for (let y = 0; y < canvas.height; y += 1) {
      for (let x = 0; x < canvas.width; x += 1) {
        if (data[(y * canvas.width + x) * 4 + 3] < 8) continue
        if (x < left) left = x
        if (x > right) right = x
        if (y < top) top = y
        if (y > bottom) bottom = y
      }
    }
    return {
      width: canvas.width,
      height: canvas.height,
      left,
      top,
      right,
      bottom,
      cornerAlpha: data[3],
    }
  })
  assert.equal(metrics.width, metrics.height)
  assert.equal(metrics.cornerAlpha, 0)
  const widthRatio = (metrics.right - metrics.left + 1) / metrics.width
  const heightRatio = (metrics.bottom - metrics.top + 1) / metrics.height
  // macOS icons keep the artwork inside an 824px tile of a 1024px canvas.
  assert.ok(widthRatio > 0.76 && widthRatio < 0.85, `width ratio ${widthRatio}`)
  assert.ok(heightRatio > 0.76 && heightRatio < 0.85, `height ratio ${heightRatio}`)
})
test('the about page carries the ZEN wordmark', async ({ page }) => {
  await boot(page, initialState({ running: false }))
  await page.getByRole('button', { name: '设置' }).click()
  await page.getByRole('button', { name: '信息' }).click()
  const mark = page.locator('[data-page="settings"] [data-zen-wordmark]')
  await expect(mark).toBeVisible()
  await expect(mark).toHaveAttribute('role', 'img')
  await expect(mark).toHaveAttribute('aria-label', 'ZEN')
})
test('the about page offers an update button beside the manual check', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem(
      'zen.update.cache',
      JSON.stringify({ checkedAt: Date.now(), latest: '99.0.0', notified: null }),
    )
  })
  await boot(page, initialState({ running: false }))
  await page.getByRole('button', { name: '设置' }).click()
  await page.getByRole('button', { name: '信息' }).click()
  const about = page.locator('[data-page="settings"]')
  await expect(about.getByRole('button', { name: '检查更新' })).toBeVisible()
  await expect(about.getByRole('button', { name: '更新', exact: true })).toBeEnabled()
})
test('the about update button stays disabled without a newer release', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem(
      'zen.update.cache',
      JSON.stringify({ checkedAt: Date.now(), latest: '0.0.1', notified: null }),
    )
  })
  await boot(page, initialState({ running: false }))
  await page.getByRole('button', { name: '设置' }).click()
  await page.getByRole('button', { name: '信息' }).click()
  await expect(
    page.locator('[data-page="settings"]').getByRole('button', { name: '更新', exact: true }),
  ).toBeDisabled()
})
test('the about update button waits while a turn is running', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem(
      'zen.update.cache',
      JSON.stringify({ checkedAt: Date.now(), latest: '99.0.0', notified: null }),
    )
  })
  await boot(
    page,
    initialState({
      running: true,
      transcript: [{ kind: 'user', id: 'u1', text: 'go', timestamp: 1 }],
    }),
  )
  await page.getByRole('button', { name: '设置' }).click()
  await page.getByRole('button', { name: '信息' }).click()
  await expect(
    page.locator('[data-page="settings"]').getByRole('button', { name: '更新', exact: true }),
  ).toBeDisabled()
})
test('the topbar brand keeps the ZEN wordmark in the DOM', async ({ page }) => {
  await boot(page, initialState({ running: false }))
  await expect(page.locator('[data-zen-wordmark]')).toHaveCount(1)
})
test('a waiting release lives in the sidebar notifications, not above the chat', async ({
  page,
}) => {
  await page.addInitScript(() => {
    localStorage.setItem('zen.locale', JSON.stringify('en'))
    localStorage.setItem(
      'zen.update.cache',
      JSON.stringify({ checkedAt: Date.now(), latest: '99.0.0', notified: null }),
    )
  })
  await boot(page, initialState({ running: false }))

  const bell = page.getByRole('button', { name: 'Notifications' })
  await expect(page.getByTestId('notification-dot')).toBeVisible()
  await expect(page.getByText('ZenAgent 99.0.0 is available')).toHaveCount(0)

  await bell.click()
  const notice = page.locator('[data-update-notice="available"]')
  await expect(notice).toBeVisible()
  await expect(notice.getByText('ZenAgent 99.0.0 is available')).toBeVisible()
  await expect(notice.getByRole('button', { name: 'Update and restart' })).toBeVisible()

  // Dismissing clears both the card and the bell badge.
  await notice.getByRole('button', { name: 'Dismiss' }).click()
  await expect(page.locator('[data-update-notice]')).toHaveCount(0)
  await expect(page.getByTestId('notification-dot')).toHaveCount(0)
})
test('a running turn is a light that breathes and never turns', async ({ page }) => {
  await boot(
    page,
    initialState({
      running: true,
      transcript: [{ kind: 'user', id: 'u1', text: 'go', timestamp: 1 }],
    }),
  )
  const light = page.locator('[data-chat-flow] [data-live]')
  await expect(light).toBeVisible()
  // The spinning app mark used to sit here. A mark that rotates drags the eye
  // and turns the stomach; the light that replaced it breathes — and a breath
  // is opacity and nothing else, so nothing on the row ever moves.
  const animated = await light.evaluate((element) =>
    element
      .getAnimations()
      .flatMap((animation) => animation.effect?.getKeyframes() ?? []),
  )
  const breathed = new Set(
    animated.flatMap((frame) =>
      Object.keys(frame).filter((key) => !KEYFRAME_META.has(key)),
    ),
  )
  assert.deepEqual([...breathed], ['opacity'])
  // The sidebar marks the running session itself, not the project.
  await expect(
    page.locator('[data-session-path="/sessions/a.jsonl"] [data-session-running]'),
  ).toBeVisible()

  await page.emulateMedia({ reducedMotion: 'reduce' })
  assert.equal(
    await light.evaluate((element) => getComputedStyle(element).animationName),
    'none',
  )
})
test('an idle session shows no live light', async ({ page }) => {
  await boot(
    page,
    initialState({
      running: false,
      transcript: [
        { kind: 'user', id: 'u1', text: 'go', timestamp: 1 },
        { kind: 'assistant', id: 'a1', text: 'done', timestamp: 2 },
      ],
    }),
  )
  await expect(page.locator('[data-chat-flow] [data-live]')).toHaveCount(0)
  await expect(page.locator('[data-session-running]')).toHaveCount(0)
})
test('a running session keeps an obvious dot, and the project header has none', async ({ page }) => {
  await boot(page, initialState({ running: false }))
  const row = page.locator('[data-session-path="/sessions/b.jsonl"]')
  await expect(row.locator('[data-session-running]')).toHaveCount(0)

  // A start streamed from a background slot lights that row, wherever the
  // person is looking, and no project-level dot takes its place.
  await emitFrame(page, {
    type: 'event',
    event: { type: 'agent_start' },
    project: '/Users/e2e',
    session: '/sessions/b.jsonl',
  })
  await expect(row.locator('[data-session-running]')).toBeVisible()
  // It is the shared light, not a colour of the sidebar's own: the same
  // source as the "Working" light in the flow, so "on" is one colour wherever
  // it appears.
  await expect(row.locator('[data-session-running]')).toHaveAttribute('data-state', 'running')
  await expect(row.locator('[data-session-running]')).toHaveAttribute('data-live', 'true')
  // The old project-header dot (titled "当前项目") left with the per-session
  // indicator: an open project is not a running session.
  await expect(page.getByTitle('当前项目')).toHaveCount(0)

  await emitFrame(page, {
    type: 'event',
    event: { type: 'agent_end', termination: 'stop' },
    project: '/Users/e2e',
    session: '/sessions/b.jsonl',
  })
  await expect(row.locator('[data-session-running]')).toHaveCount(0)
})
test('a finished run raises one system notification while the app is hidden', async ({ page }) => {
  // The webview's focus is the notifier's "is the person looking" signal.
  await page.addInitScript(() => {
    document.hasFocus = () => false
  })
  await boot(page, initialState({ running: false }))
  await emitFrame(page, {
    type: 'event',
    event: { type: 'agent_start' },
    project: '/Users/e2e',
    session: '/sessions/b.jsonl',
  })
  await emitFrame(page, {
    type: 'event',
    event: { type: 'agent_end', termination: 'stop' },
    project: '/Users/e2e',
    session: '/sessions/b.jsonl',
  })
  await expect
    .poll(() => page.evaluate(() => window.__ZEN_E2E__.notifications?.length ?? 0))
    .toBe(1)
  const note = await page.evaluate(() => window.__ZEN_E2E__.notifications?.[0])
  assert.equal(note?.title, '运行结束')
  assert.match(note?.body ?? '', /另一个会话/)
})
test('a running tool turn lights the process header', async ({ page }) => {
  await boot(
    page,
    initialState({
      running: true,
      transcript: [
        { kind: 'user', id: 'u1', text: 'go', timestamp: 1 },
        {
          id: 't1',
          kind: 'tool',
          call_id: 'c1',
          name: 'read_file',
          args_preview: '{"path":"/work/a.ts"}',
          status: 'ok',
          result_text: 'export {}',
          duration_ms: 20,
        },
      ],
    }),
  )
  await expect(page.locator('[data-turn-process] [data-live]')).toBeVisible()
  await expect(page.locator('[data-chat-flow] [data-live]')).toHaveCount(1)
  // Every step is settled, so nothing is in flight: the turn is thinking.
  await expect(page.locator('[data-turn-process]')).toHaveAttribute('data-phase', 'thinking')
  await expect(page.locator('[data-turn-process] > button')).toContainText('思考中 · 1 个步骤')
})
/** A running turn with a single tool step: `tool` still in flight — or, with
 * `null`, a settled read, so the turn is between tools. */
async function bootRunningTool(page: Page, tool: string | null) {
  const transcript: Record<string, unknown>[] = [{ kind: 'user', id: 'u1', text: 'go', timestamp: 1 }]
  transcript.push({
    id: 't1',
    kind: 'tool',
    call_id: 'c1',
    name: tool ?? 'read_file',
    args_preview: '{}',
    status: tool === null ? 'ok' : 'running',
    result_text: '',
    duration_ms: tool === null ? 5 : null,
  })
  await boot(page, initialState({ running: true, transcript }))
}
test('the process row says what kind of thing is happening', async ({ context }) => {
  // "Working" was true of all of these and told the person none of what they
  // track while they wait: is it looking, is it changing something, is
  // something executing. The phase is read from the tool that is active now.
  const cases = [
    ['read_file', 'gathering', '查阅中 · 1 个步骤'],
    ['web_search', 'gathering', '查阅中 · 1 个步骤'],
    ['edit_file', 'editing', '编辑中 · 1 个步骤'],
    ['bash', 'executing', '执行中 · 1 个步骤'],
    ['mcp__docs__lookup', 'executing', '执行中 · 1 个步骤'],
    [null, 'thinking', '思考中 · 1 个步骤'],
  ] as const
  for (const [tool, phase, label] of cases) {
    const page = await context.newPage()
    await bootRunningTool(page, tool)
    const row = page.locator('[data-turn-process]')
    await expect(row).toHaveAttribute('data-phase', phase)
    await expect(row.locator('> button')).toContainText(label)
    await page.close()
  }
})
test('the vitals mark is a still lattice the light travels through, and never turns', async ({
  page,
}) => {
  await bootRunningTool(page, 'bash')
  const mark = page.locator('[data-turn-process] [data-vitals]')
  await expect(mark).toBeVisible()
  // Nothing in it rotates: the lattice holds still and the only thing that
  // moves is the light inside it, and it moves by translation.
  const frames = await mark.evaluate((element) =>
    element
      .getAnimations({ subtree: true })
      .flatMap((animation) => animation.effect?.getKeyframes() ?? []),
  )
  const moving = new Set(
    frames.flatMap((frame) => Object.keys(frame).filter((key) => !KEYFRAME_META.has(key))),
  )
  assert.deepEqual([...moving], ['transform'])
  for (const frame of frames) {
    const value = String(frame.transform ?? '')
    assert.ok(!/rotate|matrix/.test(value), `a keyframe that turns: ${value}`)
  }
  await page.emulateMedia({ reducedMotion: 'reduce' })
  // The light holds still at the centre: lit, no longer travelling.
  assert.equal(
    await mark.evaluate((element) => getComputedStyle(element, '::before').animationName),
    'none',
  )
})
test('the composer carries a running light along its rim, and nothing turns', async ({ page }) => {
  await bootRunningTool(page, 'bash')
  // A run is on, so the plate is marked and its edge light is on with it.
  const plate = page.locator('[data-composer-plate]')
  await expect(plate).toHaveAttribute('data-running', 'true')
  const edge = plate.locator('[data-composer-edge]')
  await expect(edge).toBeVisible()
  // The glint slides; that is all it does.
  const frames = await edge.evaluate((element) =>
    element
      .getAnimations({ subtree: true })
      .flatMap((animation) => animation.effect?.getKeyframes() ?? []),
  )
  const moving = new Set(
    frames.flatMap((frame) => Object.keys(frame).filter((key) => !KEYFRAME_META.has(key))),
  )
  assert.deepEqual([...moving], ['transform'])
  for (const frame of frames) {
    const value = String(frame.transform ?? '')
    assert.ok(!/rotate|matrix/.test(value), `a keyframe that turns: ${value}`)
  }
  // And the glint rests mid-rim rather than snapping back to its start.
  await page.emulateMedia({ reducedMotion: 'reduce' })
  assert.equal(
    await edge.evaluate((element) => getComputedStyle(element, '::before').animationName),
    'none',
  )
  assert.notEqual(
    await edge.evaluate((element) => getComputedStyle(element, '::before').transform),
    'none',
  )
})
test('a first launch goes straight into the chat shell', async ({ page }) => {
  await presetState(page, initialState())
  await page.goto('/')
  await expect(page.locator('[data-shell-composer]')).toBeVisible()
  await expect
    .poll(() => page.evaluate(() => window.__ZEN_E2E__.starts[0]?.cwd))
    .toBe('/Users/e2e')
  // The shell boots hidden; reaching the ready tree must reveal the window.
  await expect
    .poll(() => page.evaluate(() => window.__ZEN_E2E__.showCalls ?? 0))
    .toBe(1)
})
test('a shell that never reaches ready still reveals its window', async ({ page }) => {
  // `rpc_start` never settles, so the ready tree (and its show) never runs.
  // The unconditional boot fail-safe must reveal the window anyway.
  await presetState(page, initialState({ startHangs: true }))
  await page.goto('/')
  await expect(page.locator('[data-topbar-title]')).toHaveCount(0)
  await expect
    .poll(() => page.evaluate(() => window.__ZEN_E2E__.showCalls ?? 0), { timeout: 5000 })
    .toBeGreaterThanOrEqual(1)
})
