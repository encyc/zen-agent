/** Shell layout and the session sidebar: the destination rail and the panel
 * beside it, the panel's height and fold, zen-workspace filtering, pinned and
 * project groups, row menus (pin, rename, delete, fork, export), the context
 * ring card and the collapsible project sections. */

import assert from 'node:assert/strict'
import { expect, test } from '@playwright/test'
import {
  boot,
  initialState,
  newSessionKey,
  openMoreActions,
  presetState,
  sidebarKey,
} from './harness.ts'

test('a new project joins the rail and can be deleted', async ({ page }) => {
  await boot(page, initialState({ running: false, dialogSelection: '/work/newproj' }))
  await page.getByRole('button', { name: '新建项目' }).click()
  await expect(page.locator('[data-sidebar-project-group="newproj"]')).toBeVisible()
  await expect.poll(() => page.evaluate(() => window.__ZEN_E2E__.projectOps?.length ?? 0)).toBe(1)
  assert.equal(
    await page.evaluate(() => window.__ZEN_E2E__.projectOps?.at(-1)?.root),
    '/work/newproj',
  )
  const group = page.locator('[data-sidebar-project-group="newproj"]')
  await group.locator('[data-project-menu]').click()
  await page.getByRole('menuitem', { name: '删除项目' }).click()
  await page.locator('[data-project-delete-confirm]').click()
  await expect(group).toHaveCount(0)
})
test('a project seen only in sessions can be deleted from its menu', async ({ page }) => {
  await boot(page, initialState({ running: false, sessionProjects: ['/work/ghost'] }))
  const group = page.locator('[data-sidebar-project-group="ghost"]')
  await expect(group).toBeVisible()
  await group.locator('[data-project-menu]').click()
  await page.getByRole('menuitem', { name: '删除项目' }).click()
  await expect(page.getByText('该项目的会话将移到回收站')).toBeVisible()
  await page.locator('[data-project-delete-confirm]').click()
  await expect(group).toHaveCount(0)
  assert.deepEqual(
    await page.evaluate(() => window.__ZEN_E2E__.projectOps?.at(-1)),
    { op: 'delete', root: '/work/ghost' },
  )
})
test('deleting the open project switches away first', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('zen.last.cwd', '/work/p')
    localStorage.setItem(
      'zen.projects',
      JSON.stringify([
        { path: '/work/p', name: 'p', at: 1 },
        { path: '/work/q', name: 'q', at: 1 },
      ]),
    )
  })
  await boot(page, initialState({ running: false }))
  const group = page.locator('[data-sidebar-project-group="p"]')
  await group.locator('[data-project-menu]').click()
  await page.getByRole('menuitem', { name: '删除项目' }).click()
  await page.locator('[data-project-delete-confirm]').click()
  const ops = await page.evaluate(() => window.__ZEN_E2E__.projectOps ?? [])
  assert.deepEqual(ops.slice(-2), [
    { op: 'switch', root: '/work/q' },
    { op: 'delete', root: '/work/p' },
  ])
})
test('a failed switch aborts the delete instead of leaving a dead shell', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('zen.last.cwd', '/work/p')
    localStorage.setItem(
      'zen.projects',
      JSON.stringify([
        { path: '/work/p', name: 'p', at: 1 },
        { path: '/work/q', name: 'q', at: 1 },
      ]),
    )
  })
  await boot(page, initialState({ running: false, switchError: '切换失败' }))
  const group = page.locator('[data-sidebar-project-group="p"]')
  await group.locator('[data-project-menu]').click()
  await page.getByRole('menuitem', { name: '删除项目' }).click()
  await page.locator('[data-project-delete-confirm]').click()
  const ops = await page.evaluate(() => window.__ZEN_E2E__.projectOps ?? [])
  assert.equal(
    ops.some((entry) => entry.op === 'delete'),
    false,
  )
  await expect(page.getByText('无法删除：切换项目失败，请先切到其他项目')).toBeVisible()
})
test('hovering the context ring shows the composition card', async ({ page }) => {
  await boot(page, initialState())
  const card = page.getByTestId('context-card')
  await expect(card).toHaveCount(0)

  await page.getByTestId('context-meter').hover()
  await expect(card).toBeVisible()
  await expect(card).toContainText('已用 32K')
  await expect(card).toContainText('25%')
  await expect(card).toContainText('32K / 128K')
  await expect(card).toContainText('系统提示词')
  await expect(card).toContainText('≈3.2K · 2.5%')
  await expect(card).toContainText('工具 schema')
  await expect(card).toContainText('≈4.8K · 3.8%')
  await expect(card).toContainText('会话')
  await expect(card).toContainText('≈24K · 18.8%')
  await expect(card).toContainText('空闲')
  await expect(card).toContainText('≈96K · 75.0%')

  // Reading takes time: moving onto the card must keep it open.
  await card.hover()
  await expect(card).toBeVisible()

  await page.mouse.move(5, 5)
  await expect(card).toHaveCount(0)
})
test('the shell keeps the sidebar full height and docks the composer inside the center column', async ({
  page,
}) => {
  await boot(page, initialState())
  const sidebar = await page.locator('[data-shell-sidebar]').boundingBox()
  const topbar = await page.getByRole('toolbar').first().boundingBox()
  const viewport = page.viewportSize()
  assert.ok(sidebar !== null && topbar !== null && viewport !== null)
  assert.equal(Math.round(sidebar.height + topbar.height), viewport.height)
  assert.equal(Math.round(sidebar.y), Math.round(topbar.height))
  const composer = await page.locator('[data-shell-composer]').boundingBox()
  const center = await page.locator('[data-shell-center]').boundingBox()
  assert.ok(composer !== null && center !== null)
  assert.ok(composer.x >= center.x)
  assert.ok(composer.x + composer.width <= center.x + center.width + 1)
  assert.ok(composer.y + composer.height <= center.y + center.height + 1)
})
test('collapsing the sidebar gives the conversation the full width', async ({ page }) => {
  await boot(page, initialState())
  const center = page.locator('[data-shell-center]')
  const open = await center.boundingBox()
  assert.ok(open !== null)
  assert.ok(open.x > 0, `center starts at ${open.x}`)

  await page.getByRole('button', { name: 'toggle sidebar' }).click()
  // Folding takes the panel and leaves the rail: the pane floats 2px off the
  // rail's 48 and keeps the frame's 8px inset on its other edges. The rail
  // stays so every destination is still one click away.
  const viewport = page.viewportSize()
  assert.ok(viewport !== null)
  await expect
    .poll(async () => {
      const box = await center.boundingBox()
      return box === null ? '' : `${Math.round(box.x)}x${Math.round(box.width)}`
    })
    .toBe(`50x${viewport.width - 58}`)
  await expect(page.locator('[data-rail-nav]')).toBeVisible()
  await expect(page.locator('[data-shell-sidebar]')).toHaveCount(1)
  await expect
    .poll(async () => (await page.locator('[data-shell-sidebar]').boundingBox())?.width ?? -1)
    .toBe(0)

  await page.keyboard.press(sidebarKey)
  await expect.poll(async () => (await center.boundingBox())?.x ?? -1).toBe(Math.round(open.x))
})
test('the rail stays when the panel folds, and its sessions key unfolds the list', async ({
  page,
}) => {
  await boot(page, initialState())
  // Five keys on the rail, none of them a nav row: three destinations, the
  // theme cycle and settings. Notifications is the bell above them and is not
  // a destination.
  const keys = page.locator('[data-rail-nav] [data-rail-item]')
  await expect(keys).toHaveCount(5)
  await expect(page.locator('[data-rail-item="chat"]')).toHaveAttribute('aria-current', 'page')
  await expect(page.locator('[data-rail-item="plugins"]')).toHaveCount(0)
  // The theme cycle used to sit in the panel's foot; it is the rail's now,
  // directly above the cog it belongs with.
  const theme = await page.locator('[data-rail-item="theme"]').boundingBox()
  const cog = await page.locator('[data-rail-item="settings"]').boundingBox()
  assert.ok(theme !== null && cog !== null)
  assert.ok(theme.y < cog.y && theme.y + theme.height <= cog.y, 'theme key sits above settings')
  await expect(page.locator('[data-sidebar-footer] button')).toHaveCount(0)

  await page.keyboard.press(sidebarKey)
  await expect(page.locator('[data-rail-nav]')).toBeVisible()
  // The panel is folded, not unmounted: it keeps no width, and what it holds
  // is clipped out of the viewport rather than gone from the DOM.
  await expect
    .poll(async () => (await page.locator('[data-shell-sidebar]').boundingBox())?.width ?? -1)
    .toBe(0)
  await expect(page.locator('[data-sidebar-new]')).not.toBeInViewport()

  // Already the open destination: the one thing left for it to do is bring
  // the list back.
  await page.locator('[data-rail-item="chat"]').click()
  await expect(page.locator('[data-sidebar-new]')).toBeInViewport()
})
test('a clicked key leaves no tip pinned over the list it opened; the pointer and the keyboard still name the keys', async ({
  page,
}) => {
  await boot(page, initialState())
  const automations = page.locator('[data-rail-item="automations"]')
  const bot = page.locator('[data-rail-item="bot"]')
  const tipOf = (id: string) => page.locator(`[data-rail-item="${id}"] ~ [role="tooltip"]`)

  // The click parks focus on the key and switches the list beside it.
  await automations.click()
  await expect(page.locator('[data-automations-page]')).toBeVisible()
  await expect(automations).toBeFocused()

  // The pointer resting on a key names it, focused or not …
  await automations.hover()
  await expect(tipOf('automations')).toHaveCSS('opacity', '1')

  // … and leaving it takes the name away: the focus the click left behind
  // must not keep the tip pinned over the list it just switched to.
  await page.mouse.move(700, 500)
  await expect(automations).toBeFocused()
  await expect(tipOf('automations')).toHaveCSS('opacity', '0')

  // A focus the keyboard places names the key too.
  await page.keyboard.press('Tab')
  await expect(bot).toBeFocused()
  await expect(tipOf('bot')).toHaveCSS('opacity', '1')
})
test('the theme cycle is a rail key above the settings cog, in every destination', async ({
  page,
}) => {
  await boot(page, initialState())
  const key = page.locator('[data-rail-item="theme"]')
  await expect(key).toBeVisible()
  const cycle = ['外观: 浅色', '外观: 深色', '外观: 跟随系统']
  const start = cycle.indexOf((await key.getAttribute('aria-label')) ?? '')
  assert.ok(start >= 0, `the key names where in the cycle it is: ${await key.getAttribute('aria-label')}`)

  // The cog is under it, and the panel's foot no longer carries a copy.
  const cog = await page.locator('[data-rail-item="settings"]').boundingBox()
  const box = await key.boundingBox()
  assert.ok(cog !== null && box !== null)
  assert.ok(box.y < cog.y && box.y + box.height <= cog.y, 'the theme key sits above the cog')

  // From a destination whose panel never held the key, one click walks the
  // cycle by one; the page wears the step that says so.
  await page.locator('[data-rail-item="automations"]').click()
  await expect(page.locator('[data-automations-page]')).toBeVisible()
  for (let step = 1; step <= cycle.length; step += 1) {
    const label = cycle[(start + step) % cycle.length]
    await key.click()
    await expect(key).toHaveAttribute('aria-label', label)
    if (label === '外观: 深色') {
      await expect(page.locator('body')).toHaveAttribute('data-ds-dark-theme', '')
    }
    if (label === '外观: 浅色') {
      await expect(page.locator('body')).not.toHaveAttribute('data-ds-dark-theme', '')
    }
  }
})
test('⌘N starts a session from the keyboard, from another destination too', async ({ page }) => {
  await boot(page, initialState())
  await page.keyboard.press(newSessionKey)
  await expect
    .poll(() =>
      page.evaluate(() =>
        window.__ZEN_E2E__.calls.some((call) => call.type === 'session' && call.op === 'new'),
      ),
    )
    .toBe(true)

  // The rail names where you are; a new session is a chat, so ⌘N leaves the
  // other destination for it. Its panel holds that destination's list, not
  // the sessions' "+" — the keyboard is the one new-session key that is there
  // in every view.
  await page.locator('[data-rail-item="automations"]').click()
  await expect(page.locator('[data-automations-page]')).toBeVisible()
  await expect(page.locator('[data-rail-item="automations"]')).toHaveAttribute(
    'aria-current',
    'page',
  )
  await expect(page.locator('[data-sidebar-new]')).toHaveCount(0)
  await page.keyboard.press(newSessionKey)
  await expect(page.locator('[data-automations-page]')).toHaveCount(0)
  await expect(page.locator('[data-sidebar-new]')).toBeVisible()
  await expect(page.locator('[data-rail-item="chat"]')).toHaveAttribute('aria-current', 'page')
})
test('the panel filter narrows the list in place, and its Escape only clears it', async ({
  page,
}) => {
  await boot(page, initialState())
  const filter = page.getByRole('textbox', { name: '搜索会话' })
  // A run is live throughout: an Escape spent on the filter must not reach
  // the shell's "stop the run".
  const cancels = () =>
    page.evaluate(() =>
      window.__ZEN_E2E__.calls.some((call) => call.type === 'cancel'),
    )

  await filter.fill('另一个')
  await expect(page.locator('[data-session-path]')).toHaveCount(2)
  await expect(page.locator('[data-project-group="q"]')).toBeVisible()
  await expect(page.locator('[data-session-path="/sessions/a.jsonl"]')).toHaveCount(0)

  // A folded project opens for a match it holds: hidden is not "no match".
  await filter.press('Escape')
  await expect(filter).toHaveValue('')
  const foldedRows = page.locator('[data-project-group="p"] [data-session-path]:visible')
  await page.getByRole('button', { name: '项目 p' }).click()
  await expect(foldedRows).toHaveCount(0)
  await filter.fill('修复登录')
  await expect(page.locator('[data-session-path="/sessions/a.jsonl"]')).toBeVisible()
  // The fold is the filter's to override, not the project's to lose.
  await filter.press('Escape')
  await expect(foldedRows).toHaveCount(0)

  await filter.fill('没有这个词')
  await expect(page.getByText('没有匹配的会话')).toBeVisible()
  await page.getByRole('button', { name: '清除搜索' }).click()
  await expect(filter).toHaveValue('')
  // …and the fold the filter had opened is the project's again.
  await expect(foldedRows).toHaveCount(0)
  await page.getByRole('button', { name: '项目 p' }).click()
  await expect(page.locator('[data-session-path="/sessions/a.jsonl"]')).toBeVisible()
  assert.equal(await cancels(), false)
})
test('the sidebar lists old zen-owned sessions as ordinary coding rows', async ({ page }) => {
  const row = (path: string, title: string, current: boolean) => ({
    path,
    name: title,
    title,
    project: 'p',
    project_path: '/work/p',
    messages: 1,
    current,
    pinned: false,
    created_at: 1,
    updated_at: current ? 2 : 1,
    model: 'deepseek-flash',
    derived_from: '',
  })
  await boot(
    page,
    initialState({
      title: 'coding chat',
      statusSession: '/sessions/coding.jsonl',
      heldSession: '/sessions/coding.jsonl',
      sessionRows: [
        row('/sessions/coding.jsonl', 'coding chat', true),
        row('/sessions/zen.jsonl', 'zen chat', false),
      ],
    }),
  )

  await expect(page.locator('[data-session-path="/sessions/coding.jsonl"]')).toBeVisible()
  await expect(page.locator('[data-session-path="/sessions/zen.jsonl"]')).toBeVisible()
})
test('the sidebar renders pinned, sessions and collapsible project groups', async ({ page }) => {
  await boot(page, initialState())
  // Project-less sessions are a removed concept: no standalone section.
  await expect(page.locator('[data-sidebar-section="sessions"]')).toHaveCount(0)
  await expect(page.locator('[data-project-group="p"]')).toBeVisible()
  const header = page.getByRole('button', { name: '项目 p' })
  await expect(header).toHaveAttribute('aria-expanded', 'true')
  // Every project names itself with a folder glyph on the left and a larger,
  // bolder title than the sessions it holds.
  await expect(header.locator('[data-project-folder]')).toBeVisible()
  // The glyph is the only mark in the header: no disclosure chevron.
  await expect(header.locator('svg')).toHaveCount(1)
  const name = header.locator('[data-project-name]')
  await expect(name).toHaveText('p')
  const look = await header.evaluate((toggle) => {
    const glyph = toggle.querySelector('[data-project-folder]')!.getBoundingClientRect()
    const label = toggle.querySelector('[data-project-name]')!
    const style = getComputedStyle(label)
    return {
      glyphLeftOfName: glyph.right <= label.getBoundingClientRect().left,
      fontSize: style.fontSize,
      fontWeight: style.fontWeight,
    }
  })
  expect(look).toEqual({ glyphLeftOfName: true, fontSize: '14px', fontWeight: '700' })
  await header.click()
  await expect(header).toHaveAttribute('aria-expanded', 'false')
  await expect(page.locator('[data-session-path="/sessions/b.jsonl"]')).toBeHidden()
  await header.click()
  await expect(page.locator('[data-session-path="/sessions/b.jsonl"]')).toBeVisible()
})
test('a filtered, collapsed project stays collapsed and loads more on demand', async ({ page }) => {
  await boot(page, initialState({ projectSessions: 12 }))
  const header = page.getByRole('button', { name: '项目 p' })
  const visibleRows = page.locator('[data-sidebar-project-group="p"] [data-session-path]:visible')
  await expect(visibleRows).toHaveCount(10)
  await expect(page.getByRole('button', { name: '显示另外 2 条' })).toBeVisible()
  await page.getByRole('button', { name: '显示另外 2 条' }).click()
  await expect(visibleRows).toHaveCount(12)

  await header.click()
  await expect(header).toHaveAttribute('aria-expanded', 'false')
  await expect(visibleRows).toHaveCount(0)
  await header.click()
  await expect(visibleRows).toHaveCount(12)
})
test('opening another project’s session switches the runtime there with that session', async ({ page }) => {
  await boot(page, initialState())
  await expect
    .poll(() =>
      page.evaluate(() =>
        window.__ZEN_E2E__.calls.some((call) => call.type === 'session' && call.op === 'list' && call.scope === 'all'),
      ),
    )
    .toBe(true)
  await expect(page.locator('[data-project-group="q"]')).toBeVisible()
  const cross = page.locator('[data-session-path="/sessions/c.jsonl"]')
  await expect(cross).not.toHaveAttribute('aria-disabled', 'true')
  await cross.click()
  // The resident host takes the request: one project op, no replacement
  // process, no separate resume round-trip for a cold slot.
  await expect
    .poll(() =>
      page.evaluate(() => {
        const op = window.__ZEN_E2E__.projectOps?.at(-1)
        return { root: op?.root, resume: op?.resume }
      }),
    )
    .toEqual({ root: '/work/q', resume: '/sessions/c.jsonl' })
  assert.equal(
    await page.evaluate(() =>
      window.__ZEN_E2E__.calls.some(
        (call) => call.type === 'session' && call.op === 'resume',
      ),
    ),
    false,
  )
  assert.equal(await page.evaluate(() => window.__ZEN_E2E__.starts.length), 1)

  // A late exit from a pid the shell no longer tracks must not end the run;
  // the tracked pid still does.
  const live = await page.evaluate(() => window.__ZEN_E2E__.starts[0]?.pid ?? 0)
  const emitExit = (pid: number) =>
    page.evaluate(
      (value) =>
        window.__ZEN_E2E_EMIT__('rpc:exit', {
          event: 'rpc:exit',
          id: 1,
          payload: { code: 0, pid: value },
        }),
      pid,
    )
  await emitExit(live + 999)
  await expect(page.locator('[data-shell-composer]')).toBeVisible()
  await expect(page.getByText(/会话进程已退出/)).toHaveCount(0)

  await emitExit(live)
  await expect(page.getByText(/会话进程已退出/)).toBeVisible()
})
test('a project discovered from sessions can start its own session', async ({ page }) => {
  await boot(page, initialState())
  await expect(page.locator('[data-project-group="q"]')).toBeVisible()
  await page.getByRole('button', { name: '在 q 中新建会话' }).click()
  await expect
    .poll(() =>
      page.evaluate(() => {
        const op = window.__ZEN_E2E__.projectOps?.at(-1)
        return op === undefined
          ? null
          : { root: op.root ?? null, resume: op.resume ?? null }
      }),
    )
    .toEqual({ root: '/work/q', resume: null })
  await expect
    .poll(() =>
      page.evaluate(() =>
        window.__ZEN_E2E__.calls.some((call) => call.type === 'session' && call.op === 'new'),
      ),
    )
    .toBe(true)
})
test('the current row menu pins and renames through the open conversation', async ({ page }) => {
  await boot(page, initialState())
  await page.locator('[data-session-path="/sessions/a.jsonl"] [data-action="menu"]').click()
  await page.getByRole('menuitem', { name: '置顶' }).click()
  await expect
    .poll(() =>
      page.evaluate(() =>
        window.__ZEN_E2E__.calls.some(
          (call) => call.type === 'command' && call.name === 'pin' && call.argument === 'on',
        ),
      ),
    )
    .toBe(true)

  await page.locator('[data-session-path="/sessions/a.jsonl"] [data-action="menu"]').click()
  await page.getByRole('menuitem', { name: '重命名' }).click()
  const input = page.locator('[data-session-path="/sessions/a.jsonl"] input')
  await input.fill('行内标题')
  await input.press('Enter')
  await expect
    .poll(() =>
      page.evaluate(() =>
        window.__ZEN_E2E__.calls.some(
          (call) => call.type === 'command' && call.name === 'rename' && call.argument === '行内标题',
        ),
      ),
    )
    .toBe(true)
})
test('a row nobody is looking at offers the same actions and acts on its own path', async ({
  page,
}) => {
  await boot(page, initialState())
  await page.locator('[data-session-path="/sessions/b.jsonl"] [data-action="menu"]').click()
  // Same menu as the open row — minus the two conversation-rewriting entries,
  // which never belonged in a row menu.
  await expect(page.getByRole('menuitem', { name: '置顶' })).toHaveCount(1)
  await expect(page.getByRole('menuitem', { name: '重命名' })).toHaveCount(1)
  await expect(page.getByRole('menuitem', { name: '撤销上一轮' })).toHaveCount(0)
  await expect(page.getByRole('menuitem', { name: '压缩上下文' })).toHaveCount(0)

  await page.getByRole('menuitem', { name: '置顶' }).click()
  await expect
    .poll(() =>
      page.evaluate(() =>
        window.__ZEN_E2E__.calls.some(
          (call) =>
            call.type === 'session' &&
            call.op === 'pin' &&
            call.path === '/sessions/b.jsonl' &&
            call.pinned === true,
        ),
      ),
    )
    .toBe(true)

  await page.locator('[data-session-path="/sessions/b.jsonl"] [data-action="menu"]').click()
  await page.getByRole('menuitem', { name: '重命名' }).click()
  const input = page.locator('[data-session-path="/sessions/b.jsonl"] input')
  await input.fill('行内标题')
  await input.press('Enter')
  await expect
    .poll(() =>
      page.evaluate(() =>
        window.__ZEN_E2E__.calls.some(
          (call) =>
            call.type === 'session' &&
            call.op === 'rename' &&
            call.path === '/sessions/b.jsonl' &&
            call.title === '行内标题',
        ),
      ),
    )
    .toBe(true)
})
test('delete needs two clicks on the same row', async ({ page }) => {
  await boot(page, initialState())
  await page.locator('[data-session-path="/sessions/b.jsonl"] [data-action="menu"]').click()
  await page.getByRole('menuitem', { name: '删除' }).click()
  assert.equal(
    await page.evaluate(() =>
      window.__ZEN_E2E__.calls.some((call) => call.type === 'session' && call.op === 'delete'),
    ),
    false,
  )
  // Closing the menu drops the arm: reopen and the label is plain delete again.
  await page.keyboard.press('Escape')
  await page.locator('[data-session-path="/sessions/b.jsonl"] [data-action="menu"]').click()
  await expect(page.getByRole('menuitem', { name: '删除？' })).toHaveCount(0)
  await page.getByRole('menuitem', { name: '删除' }).click()
  await page.getByRole('menuitem', { name: '删除？' }).click()
  await expect
    .poll(() =>
      page.evaluate(() =>
        window.__ZEN_E2E__.calls.some(
          (call) => call.type === 'session' && call.op === 'delete' && call.path === '/sessions/b.jsonl',
        ),
      ),
    )
    .toBe(true)
})
test('the projects head opens a session file and exports a chosen format', async ({ page }) => {
  await boot(page, initialState({ dialogSelection: '/tmp/imported.jsonl' }))
  await openMoreActions(page)
  await page.getByRole('menuitem', { name: '打开会话文件…' }).click()
  await expect
    .poll(() =>
      page.evaluate(() =>
        window.__ZEN_E2E__.calls.some(
          (call) => call.type === 'session' && call.op === 'import' && call.path === '/tmp/imported.jsonl',
        ),
      ),
    )
    .toBe(true)

  await openMoreActions(page)
  await page.getByRole('menuitem', { name: '导出为 HTML' }).click()
  await expect
    .poll(() =>
      page.evaluate(() =>
        window.__ZEN_E2E__.calls.some(
          (call) =>
            call.type === 'session' &&
            call.op === 'export' &&
            call.path === '/sessions/a.jsonl' &&
            call.format === 'html',
        ),
      ),
    )
    .toBe(true)
  await expect(page.getByRole('alert')).toHaveText('已导出到 /sessions/a.html')
})
test('a failed export surfaces in the notice banner', async ({ page }) => {
  await boot(page, initialState({ failExport: true }))
  await openMoreActions(page)
  await page.getByRole('menuitem', { name: '导出为 Markdown' }).click()
  // The banner belongs to the composer dock: it must clear the floating plate
  // instead of being painted underneath it at the window's bottom edge.
  await expect(page.locator('[data-shell-composer] [role="alert"]')).toHaveText('导出失败')
  const bannerBox = await page.getByRole('alert').boundingBox()
  const plateBox = await page.locator('[data-composer-plate]').boundingBox()
  assert.ok(bannerBox !== null && plateBox !== null)
  assert.ok(
    bannerBox.y + bannerBox.height <= plateBox.y,
    `banner bottom ${bannerBox.y + bannerBox.height} must sit above the plate top ${plateBox.y}`,
  )
})
test('a cancelled open dialog sends no import', async ({ page }) => {
  await boot(page, initialState({ dialogSelection: null }))
  await openMoreActions(page)
  await page.getByRole('menuitem', { name: '打开会话文件…' }).click()
  assert.equal(
    await page.evaluate(() =>
      window.__ZEN_E2E__.calls.some((call) => call.type === 'session' && call.op === 'import'),
    ),
    false,
  )
})
test('fork is offered on every session row and keeps the view', async ({ page }) => {
  await boot(page, initialState())
  await page.locator('[data-session-path="/sessions/a.jsonl"] [data-action="menu"]').click()
  await expect(page.getByRole('menuitem', { name: '从此分叉' })).toHaveCount(1)
  // A row that is not on screen forks beside its source, naming its own path.
  await page.locator('[data-session-path="/sessions/b.jsonl"] [data-action="menu"]').click()
  await page.getByRole('menuitem', { name: '从此分叉' }).click()
  await expect
    .poll(() =>
      page.evaluate(() =>
        window.__ZEN_E2E__.calls
          .filter((call) => call.type === 'session' && call.op === 'fork')
          .at(-1),
      ),
    )
    .toMatchObject({ path: '/sessions/b.jsonl' })
  await expect(page.locator('[data-session-path="/sessions/a.jsonl"]')).toHaveAttribute(
    'data-current',
    'true',
  )
})
test('escaping a row menu neither cancels the run nor traps the keyboard', async ({ page }) => {
  await boot(page, initialState())
  const trigger = page.locator('[data-session-path="/sessions/a.jsonl"] [data-action="menu"]')
  await trigger.focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('menuitem', { name: '重命名' })).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await expect(page.getByRole('menuitem', { name: '置顶' })).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('menu')).toHaveCount(0)
  await expect(trigger).toBeFocused()
  assert.equal(
    await page.evaluate(() =>
      window.__ZEN_E2E__.calls.some((call) => call.type === 'cancel'),
    ),
    false,
  )

  await openMoreActions(page)
  await expect(page.getByRole('menuitem', { name: '导出为 HTML' })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('menu')).toHaveCount(0)
  assert.equal(
    await page.evaluate(() =>
      window.__ZEN_E2E__.calls.some((call) => call.type === 'cancel'),
    ),
    false,
  )
})
test('a recorded project root stays openable without a current session', async ({ page }) => {
  await presetState(page, initialState({ noCurrent: true }))
  await page.goto('/')
  await expect(page.locator('[data-session-path="/sessions/a.jsonl"]')).toBeVisible()
  await expect(page.locator('[data-session-path="/sessions/a.jsonl"]')).not.toHaveAttribute('aria-disabled', 'true')
  await expect(page.locator('[data-session-path="/sessions/b.jsonl"]')).not.toHaveAttribute('aria-disabled', 'true')
  await expect(page.locator('[data-session-path="/sessions/c.jsonl"]')).not.toHaveAttribute('aria-disabled', 'true')
})
test('the projects list has no top-level fold; a project group still folds independently', async ({
  page,
}) => {
  // A fold persisted by an older build must not hide today's projects: the
  // list stays open, and only the project groups fold.
  await page.addInitScript(() => {
    localStorage.setItem('zen.sidebar.sections', JSON.stringify(['projects']))
  })
  await boot(page, initialState())
  const section = page.locator('[data-sidebar-section="projects"]')
  await expect(section).toBeVisible()
  await expect(section.getByText('项目', { exact: true })).toBeVisible()
  // Only the head's two actions are buttons: the list has no disclosure toggle.
  await expect(section.getByRole('button')).toHaveCount(2)
  await expect(page.locator('[data-sidebar-project-group="p"]')).toBeVisible()

  // The head's actions still open without a fold control.
  await openMoreActions(page)
  await expect(page.locator('[data-export-menu]')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-export-menu]')).toHaveCount(0)

  // The footer owns the leftover space, so the icon row stays on the
  // sidebar's bottom edge instead of riding up under the list.
  await expect(page.locator('[data-sidebar-footer]')).toBeVisible()
  const bottomGap = await page.evaluate(() => {
    const sidebar = document.querySelector('[data-shell-sidebar]')!.getBoundingClientRect()
    const footer = document.querySelector('[data-sidebar-footer]')!.getBoundingClientRect()
    return Math.round(sidebar.bottom - footer.bottom)
  })
  // The footer is a floating bar inside the track: it keeps the frame's own
  // bottom inset instead of sitting flush on the window edge.
  expect(Math.abs(bottomGap)).toBeLessThanOrEqual(8)

  await page.getByRole('button', { name: '设置' }).click()
  await page.getByRole('button', { name: '返回' }).click()
  await expect(page.locator('[data-sidebar-project-group="p"]')).toBeVisible()

  // Each project still folds on its own, and only itself.
  const header = page.getByRole('button', { name: '项目 p' })
  const rows = page.locator('[data-sidebar-project-group="p"] [data-session-path]:visible')
  await header.click()
  await expect(header).toHaveAttribute('aria-expanded', 'false')
  await expect(rows).toHaveCount(0)
  await expect(page.locator('[data-sidebar-project-group="q"]')).toBeVisible()
  await header.click()
  await expect(rows.first()).toBeVisible()
})
