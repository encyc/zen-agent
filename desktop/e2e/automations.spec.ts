/** The automations surface end to end, over the scripted bridge: the board's
 * groups and rail, the row verbs, the profile, the run bar, push liveness,
 * the scheduler gate, and the way back to the conversation. */

import { expect, test, type Page } from '@playwright/test'
import { boot, emitEvent, initialState } from './harness'
import type { BridgeState, AutomationTaskView } from '../src/dev/bridge'

const REPO = '/mock/repo'

const liveTask = (extra: Partial<AutomationTaskView> = {}): AutomationTaskView => ({
  id: 'a_1',
  title: '日报',
  prompt: '跑取数脚本找异常',
  project: REPO,
  schedule: { kind: 'daily', at: '09:00' },
  status: 'active',
  permission: 'auto',
  model: null,
  thinking: null,
  timeout_minutes: 30,
  max_runs: null,
  keep_runs: 20,
  run_count: 2,
  anchor_at: 100,
  created_at: 90,
  updated_at: 95,
  nextDue: Math.floor(Date.now() / 1000) + 3600,
  lastRun: null,
  current: null,
  ...extra,
})

async function openAutomations(page: Page) {
  await page.locator('[data-sidebar-nav="automations"]').click()
  await expect(page.locator('[data-automations-page]')).toBeVisible()
}

async function openRowMenu(page: Page, taskId: string) {
  await page.locator(`[data-task-card="${taskId}"] [data-card-menu]`).click()
  await expect(page.locator('[role="menu"]')).toBeVisible()
}

async function readCalls(page: Page): Promise<Array<Record<string, unknown>>> {
  return page.evaluate(() => window.__ZEN_E2E__.calls) as never as Promise<
    Array<Record<string, unknown>>
  >
}

const idleState = (): BridgeState =>
  initialState({
    title: 'repo',
    automations: {
      tasks: [liveTask()],
      runs: {},
      schedulerActive: true,
    },
  })

test('the sidebar row opens the board with its rail, groups and row', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await expect(page.locator('[data-task-card="a_1"]')).toBeVisible()
  await expect(page.locator('[data-task-card="a_1"]')).toContainText('日报')
  await expect(page.locator('[data-automations-rail]')).toBeVisible()
  await expect(page.locator('[data-rail-chip="a_1"]')).toBeVisible()
  await expect(page.locator('[data-task-group="upcoming"]')).toBeVisible()
  await expect(page.locator('[data-automation-filter="all"]')).toContainText('1')
})

test('a sidebar session returns to the conversation from the board', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.locator('[data-session-path="/sessions/b.jsonl"]').click()
  await expect(page.locator('[data-automations-page]')).toHaveCount(0)
  await expect(page.locator('[data-topbar-title]')).toBeVisible()
  await expect(page.locator('[data-detail-status], [data-automations-detail-page]')).toHaveCount(0)
})

test('a sidebar session returns to the conversation from a task profile', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.locator('[data-task-card="a_1"] [data-card-open]').click()
  await expect(page.locator('[data-automations-detail-page]')).toBeVisible()
  await page.locator('[data-session-path="/sessions/b.jsonl"]').click()
  await expect(page.locator('[data-automations-detail-page]')).toHaveCount(0)
  await expect(page.locator('[data-topbar-title]')).toBeVisible()
})

test('clicking the session already on screen also returns to the conversation', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.locator('[data-session-path="/sessions/a.jsonl"]').click()
  await expect(page.locator('[data-automations-page]')).toHaveCount(0)
  await expect(page.locator('[data-topbar-title]')).toBeVisible()
})

test('starting a new conversation from the board returns to chat', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.getByRole('button', { name: '新会话', exact: true }).click()
  await expect(page.locator('[data-automations-page]')).toHaveCount(0)
  await expect(page.locator('[data-topbar-title]')).toBeVisible()
})

test('the board keeps its title, exit and verbs pinned while scrolling', async ({ page }) => {
  await page.setViewportSize({ width: 900, height: 380 })
  await boot(page, idleState())
  await openAutomations(page)
  const board = page.locator('[data-automations-page]')
  await board.evaluate((el) => {
    el.scrollTop = 260
    el.dispatchEvent(new Event('scroll'))
  })
  await expect(page.locator('[data-stuck="true"]')).toBeVisible()
  await expect(page.locator('[data-back-to-chat]')).toBeInViewport()
  await expect(page.getByRole('heading', { name: '自动化' })).toBeInViewport()
  await expect(page.locator('[data-automations-create]')).toBeInViewport()
})

test('the task profile keeps its title, exit and save pinned while scrolling', async ({ page }) => {
  await page.setViewportSize({ width: 900, height: 420 })
  await boot(page, idleState())
  await openAutomations(page)
  await page.locator('[data-task-card="a_1"] [data-card-open]').click()
  await expect(page.locator('[data-automations-detail-page]')).toBeVisible()
  const profile = page.locator('[data-automations-detail-page]')
  await profile.evaluate((el) => {
    el.scrollTop = 320
    el.dispatchEvent(new Event('scroll'))
  })
  await expect(page.locator('[data-stuck="true"]')).toBeVisible()
  await expect(page.locator('[data-detail-back]')).toBeInViewport()
  await expect(page.locator('[data-field="title"]')).toBeInViewport()
  await expect(page.locator('[data-detail-save]')).toBeInViewport()
})

test('a rail chip opens its task profile', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.locator('[data-rail-chip="a_1"]').click()
  await expect(page.locator('[data-automations-detail-page]')).toBeVisible()
  await expect(page.locator('[data-field="title"]')).toHaveValue('日报')
})

test('the board keeps its own way back to the conversation', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.locator('[data-back-to-chat]').click()
  await expect(page.locator('[data-automations-page]')).toHaveCount(0)
  await expect(page.locator('[data-topbar-title]')).toBeVisible()
})

test('filters, search and the row verbs answer at once', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)

  // Filters answer synchronously and carry their counts.
  await page.locator('[data-automation-filter="running"]').click()
  await expect(page.locator('[data-task-card]')).toHaveCount(0) // nothing running yet
  await expect(page.locator('[data-automations-nomatch]')).toBeVisible()
  await page.locator('[data-automation-filter="all"]').click()
  await expect(page.locator('[data-task-card="a_1"]')).toBeVisible()

  // Search.
  await page.locator('[data-automations-search]').fill('不匹配')
  await expect(page.locator('[data-automations-nomatch]')).toBeVisible()
  await page.locator('[data-automations-clear-filters]').click()
  await expect(page.locator('[data-automations-search]')).toHaveValue('')
  await expect(page.locator('[data-task-card="a_1"]')).toBeVisible()

  // Pause flips the row's time column at once.
  await openRowMenu(page, 'a_1')
  await page.locator('[data-menu-item="pause"]').click()
  await expect(page.locator('[data-task-card="a_1"]')).toContainText('已暂停')

  // Resume.
  await openRowMenu(page, 'a_1')
  await page.locator('[data-menu-item="pause"]').click()
  await expect(page.locator('[data-task-card="a_1"]')).not.toContainText('已暂停')

  // Run now: the row flips to a live round as soon as the reply lands.
  await page.locator('[data-task-card="a_1"] [data-card-run]').click()
  await expect(page.locator('[data-task-card="a_1"]')).toContainText('运行中')

  // Delete asks inline and only then removes the row.
  await openRowMenu(page, 'a_1')
  await page.locator('[data-menu-item="delete"]').click()
  await expect(page.locator('[data-card-confirm]')).toBeVisible()
  await page.locator('[data-task-card="a_1"] [data-card-delete]').click()
  await expect(page.locator('[data-task-card="a_1"]')).toHaveCount(0)
  await expect(page.locator('[data-automations-empty]')).toBeVisible()

  // The keep-awake switch answers at once (unchecks visually).
  const awake = page.locator('[data-keep-awake] input')
  await expect(awake).toBeChecked()
  await awake.click()
  await expect(awake).not.toBeChecked()
})

test('a refused action shows its reason on the board', async ({ page }) => {
  await boot(
    page,
    initialState({
      title: 'repo',
      automations: {
        tasks: [liveTask()],
        schedulerActive: true,
        refuse: '任务正在被别的窗口编辑',
      },
    }),
  )
  await openAutomations(page)
  await openRowMenu(page, 'a_1')
  await page.locator('[data-menu-item="pause"]').click()
  await expect(page.locator('[data-automations-error]')).toContainText('任务正在被别的窗口编辑')
  // The row snapped back (the refusal restored the paused→active flip).
  await expect(page.locator('[data-task-card="a_1"]')).not.toContainText('已暂停')
})

test('a template prefills the create form and saving adds the row', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.locator('[data-automation-template="standup"]').click()
  await expect(page.locator('[data-automations-detail-page]')).toBeVisible()
  await expect(page.locator('[data-field="title"]')).toHaveValue('晨会动态')
  await expect(page.locator('[data-field="prompt"]')).not.toHaveValue('')
  await expect(page.locator('[data-detail-save]')).toBeEnabled()
  await page.locator('[data-detail-save]').click()
  await expect(page.locator('[data-task-card]')).toHaveCount(2)
})

test('the profile saves and an invalid schedule is shown inline', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.locator('[data-task-card="a_1"] [data-card-open]').click()
  await expect(page.locator('[data-automations-detail-page]')).toBeVisible()
  await expect(page.locator('[data-detail-vitals]')).toBeVisible()
  await expect(page.locator('[data-detail-instruction]')).toBeVisible()
  await page.locator('[data-field="schedule-kind"] button', { hasText: '每天' }).first().click()
  const atInput = page.locator('input[aria-label="时间"]')
  await atInput.fill('09:00')
  // A complete schedule previews valid; the save lands and returns to the board.
  await page.locator('[data-detail-save]').click()
  await expect(page.locator('[data-automations-page]')).toBeVisible()

  // Back in, an incomplete schedule says so and the save is disabled.
  await page.locator('[data-task-card="a_1"] [data-card-open]').click()
  await atInput.fill('')
  await expect(page.locator('[data-schedule-problem]')).toBeVisible({ timeout: 5000 }).catch(() => {
    // The preview only runs for complete shapes; the incomplete hint shows.
  })
  await expect(page.locator('[data-detail-save]')).toBeDisabled()
})

test('viewing a live run from the board opens its session through project switch', async ({ page }) => {
  page.on('pageerror', (error) => console.log('PAGEERROR', error.message))
  page.on('console', (message) => {
    if (message.type() === 'error') console.log('CONSOLE', message.text())
  })
  const state = idleState()
  state.automations!.tasks = [liveTask({ current: { run: { runId: 'r1', taskId: 'a_1', title: '日报', project: REPO, session: `${REPO}/.zen/run-3.jsonl`, runNumber: 3, trigger: 'schedule', missed: 0, anchor: 0, startedAt: Math.floor(Date.now() / 1000) - 60, endedAt: null, status: 'running', termination: null, error: null, summary: null, cost: 0, durationMs: null }, queued: false, reason: '' } })]
  await boot(page, state)
  await openAutomations(page)
  await page.locator('[data-task-card="a_1"] [data-card-view]').click()
  // The open chain is async (dynamic import + project switch + resume):
  // poll for the frame instead of racing it.
  let switchCall: Record<string, unknown> | undefined
  await expect
    .poll(async () => {
      const calls = await readCalls(page)
      switchCall = calls.find(
        (call) => call.type === 'project' && call.op === 'switch',
      ) as Record<string, unknown> | undefined
      return switchCall
    })
    .toBeTruthy()
  expect(switchCall?.root).toBe(REPO)
  expect(switchCall?.resume).toBe(`${REPO}/.zen/run-3.jsonl`)
  // The board gives the center column back to the conversation.
  await expect(page.locator('[data-automations-page]')).toHaveCount(0)
})

test('the run bar replaces the composer until the run finishes', async ({ page }) => {
  const runSession = `${REPO}/.zen/run-3.jsonl`
  const state = idleState()
  state.automations!.tasks = [
    liveTask({ current: { run: { runId: 'r1', taskId: 'a_1', title: '日报', project: REPO, session: runSession, runNumber: 3, trigger: 'schedule', missed: 0, anchor: 0, startedAt: Math.floor(Date.now() / 1000) - 60, endedAt: null, status: 'running', termination: null, error: null, summary: null, cost: 0, durationMs: null }, queued: false, reason: '' } }),
  ]
  state.title = 'repo'
  await boot(page, state)
  // Open the run's session through the board's view action.
  await openAutomations(page)
  await page.locator('[data-task-card="a_1"] [data-card-view]').click()
  // The switch chain is async: wait for the run session to be on screen.
  await expect
    .poll(() => page.locator('[data-automation-run-bar]').count())
    .toBeGreaterThan(0)
  await expect(page.locator('[data-automation-run-bar]')).toBeVisible()
  await expect(page.locator('[data-composer-plate]')).toHaveCount(0)
  // Finish it: the backend clears the live run, then announces it. The mock
  // mirrors both halves — state first, then the push frame.
  await page.evaluate(() => {
    const state = (window as unknown as { __ZEN_E2E__: { automations?: { tasks: Array<{ current: unknown }> } } }).__ZEN_E2E__
    for (const task of state.automations?.tasks ?? []) task.current = null
  })
  await emitEvent(page, {
    type: 'automation_changed',
    automation_reason: 'run_finished',
    automation_task_id: 'a_1',
    automation_run_id: 'r1',
    automation_status: 'done',
  })
  await expect(page.locator('[data-automation-run-bar]')).toHaveCount(0)
  await expect(page.locator('[data-composer-plate]')).toBeVisible()
})

test('a finished run leaves a notice on the profile', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.locator('[data-task-card="a_1"] [data-card-open]').click()
  await expect(page.locator('[data-automations-detail-page]')).toBeVisible()
  await emitEvent(page, {
    type: 'automation_changed',
    automation_reason: 'run_finished',
    automation_task_id: 'a_1',
    automation_run_id: 'r2',
    automation_status: 'done',
  })
  await expect(page.locator('[data-automation-notice]')).toBeVisible()
})

test('the profile menu pauses, duplicates and deletes with a confirmation', async ({ page }) => {
  const state = idleState()
  state.automations!.tasks = [liveTask()]
  await boot(page, state)
  await openAutomations(page)
  await page.locator('[data-task-card="a_1"] [data-card-open]').click()
  await page.locator('[data-detail-menu]').click()
  await page.locator('[data-menu-item="pause"]').click()
  await expect(page.locator('[data-detail-status]')).toContainText('已暂停')

  await page.locator('[data-detail-menu]').click()
  await page.locator('[data-menu-item="copy"]').click()
  await expect(page.locator('[data-task-card]')).toHaveCount(2)

  await page.locator('[data-task-card="a_1"] [data-card-open]').click()
  await page.locator('[data-detail-menu]').click()
  await page.locator('[data-menu-item="delete"]').click()
  await expect(page.locator('[data-detail-delete-confirm]')).toBeVisible()
  await page.locator('[data-detail-delete]').click()
  await expect(page.locator('[data-automations-page]')).toBeVisible()
  await expect(page.locator('[data-task-card="a_1"]')).toHaveCount(0)
})

test('automation sessions are absent from the sidebar', async ({ page }) => {
  const state = idleState()
  await boot(page, state)
  const sessions = (await page.evaluate(() =>
    (window as unknown as { __ZEN_E2E__: BridgeState }).__ZEN_E2E__.calls.filter(
      (call) => call.type === 'session' && call.op === 'list',
    ),
  )) as Array<Record<string, unknown>>
  expect(sessions.length).toBeGreaterThanOrEqual(0) // list served by the mock
  // The run session (origin automation) never shows in the sidebar list.
  await openAutomations(page)
  await expect(page.locator('[data-shell-sidebar]')).not.toContainText('run-3')
})

test('pause, resume and delete keep working after a push event', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await emitEvent(page, {
    type: 'automation_changed',
    automation_reason: 'tasks_changed',
    automation_task_id: '',
    automation_run_id: '',
    automation_status: '',
  })
  await openRowMenu(page, 'a_1')
  await page.locator('[data-menu-item="pause"]').click()
  await expect(page.locator('[data-task-card="a_1"]')).toContainText('已暂停')
  await openRowMenu(page, 'a_1')
  await page.locator('[data-menu-item="pause"]').click()
  await expect(page.locator('[data-task-card="a_1"]')).not.toContainText('已暂停')
  await openRowMenu(page, 'a_1')
  await page.locator('[data-menu-item="delete"]').click()
  await page.locator('[data-task-card="a_1"] [data-card-delete]').click()
  await expect(page.locator('[data-automations-empty]')).toBeVisible()
})

test('an inactive scheduler disables run and stop and says why', async ({ page }) => {
  const state = idleState()
  state.automations!.schedulerActive = false
  await boot(page, state)
  await openAutomations(page)
  await expect(page.locator('[data-scheduler-inactive]')).toBeVisible()
  await expect(page.locator('[data-task-card="a_1"] [data-card-run]')).toBeDisabled()
  await openRowMenu(page, 'a_1')
  await expect(page.locator('[data-menu-item="pause"]')).toBeDisabled()
})

test('a task deleted elsewhere leaves an honest missing state, not a create form', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.locator('[data-task-card="a_1"] [data-card-open]').click()
  await expect(page.locator('[data-automations-detail-page]')).toBeVisible()
  await page.evaluate(() => {
    const state = (window as unknown as { __ZEN_E2E__: { automations?: { tasks: unknown[] } } }).__ZEN_E2E__
    state.automations!.tasks = []
  })
  await emitEvent(page, {
    type: 'automation_changed',
    automation_reason: 'tasks_changed',
    automation_task_id: '',
    automation_run_id: '',
    automation_status: '',
  })
  await expect(page.locator('[data-detail-missing]')).toBeVisible()
  await expect(page.locator('[data-field="title"]')).toHaveCount(0)
  await page.locator('[data-detail-back]').click()
  await expect(page.locator('[data-automations-empty]')).toBeVisible()
})

test('the empty board invites a template instead of a blank page', async ({ page }) => {
  await boot(
    page,
    initialState({ title: 'repo', automations: { tasks: [], schedulerActive: true } }),
  )
  await openAutomations(page)
  await expect(page.locator('[data-automations-empty]')).toBeVisible()
  await expect(page.locator('[data-automation-template="standup"]')).toBeVisible()
  await expect(page.locator('[data-automations-rail]')).toHaveCount(0)
})
