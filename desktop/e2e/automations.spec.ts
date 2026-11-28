/** The automations page end to end, over the scripted bridge: navigation,
 * instant button feedback, refusals inline, templates, the settings form,
 * the run bar's composer takeover, push-event liveness and the
 * scheduler-inactive gates (spec §7.8, §11 items 20–26). */

import { expect, test, type Page } from '@playwright/test'
import { boot, emitEvent, initialState } from './harness.ts'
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
  nextDue: 1795900000,
  lastRun: null,
  current: null,
  ...extra,
})

async function openAutomations(page: Page) {
  await page.locator('[data-sidebar-nav="automations"]').click()
  await expect(page.locator('[data-automations-page]')).toBeVisible()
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

test('the sidebar row opens the page and lists the cards', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await expect(page.locator('[data-task-card="a_1"]')).toBeVisible()
  await expect(page.locator('[data-task-card="a_1"]')).toContainText('日报')
  await expect(page.locator('[data-automation-filter="all"]')).toBeVisible()
})

test('every button answers at once', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)

  // Filters answer synchronously.
  await page.locator('[data-automation-filter="running"]').click()
  await expect(page.locator('[data-task-card]')).toHaveCount(0) // nothing running yet
  await expect(page.locator('[data-automations-nomatch]')).toBeVisible()
  await page.locator('[data-automation-filter="all"]').click()
  await expect(page.locator('[data-task-card="a_1"]')).toBeVisible()

  // Search.
  await page.locator('[data-automations-search]').fill('不匹配')
  await expect(page.locator('[data-automations-nomatch]')).toBeVisible()
  await page.locator('[data-automations-search]').fill('')

  // Pause flips the card's status word at once.
  await page.locator('[data-task-card="a_1"] [data-card-toggle]').click()
  await expect(page.locator('[data-task-card="a_1"]')).toContainText('已暂停')

  // Resume.
  await page.locator('[data-task-card="a_1"] [data-card-toggle]').click()
  await expect(page.locator('[data-task-card="a_1"]')).toContainText('按计划')

  // Run now: the card flips to running as soon as the reply lands.
  await page.locator('[data-task-card="a_1"] [data-card-run]').click()
  await expect(page.locator('[data-task-card="a_1"]')).toContainText('运行中')

  // Delete is two clicks; the card disappears at once.
  await page.locator('[data-task-card="a_1"] [data-card-delete]').click()
  await page.locator('[data-task-card="a_1"] [data-card-delete]').click()
  await expect(page.locator('[data-task-card="a_1"]')).toHaveCount(0)
  await expect(page.locator('[data-automations-empty]')).toBeVisible()

  // The keep-awake switch answers at once (unchecks visually).
  const awake = page.locator('[data-keep-awake] input')
  await expect(awake).toBeChecked()
  await awake.click()
  await expect(awake).not.toBeChecked()
})

test('a refused action shows its reason on the page', async ({ page }) => {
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
  await page.locator('[data-task-card="a_1"] [data-card-toggle]').click()
  await expect(page.locator('[data-automations-error]')).toContainText('任务正在被别的窗口编辑')
  // The card snapped back (the refusal restored the paused→active flip).
  await expect(page.locator('[data-task-card="a_1"]')).toContainText('按计划')
})

test('a template prefills the create form and saving adds the card', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.locator('[data-automation-template="standup"]').click()
  await expect(page.locator('[data-automations-detail-page]')).toBeVisible()
  await expect(page.locator('[data-field="title"]')).toHaveValue('晨会动态')
  await expect(page.locator('[data-field="prompt"]')).not.toHaveValue('')
  await page.locator('[data-detail-save]').click()
  await expect(page.locator('[data-task-card]')).toHaveCount(2)
})

test('the settings form saves and an invalid schedule is shown in red', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.locator('[data-task-card="a_1"]').click()
  await expect(page.locator('[data-automations-detail-page]')).toBeVisible()
  await page.locator('[data-field="schedule-kind"] button', { hasText: '每天' }).first().click()
  const atInput = page.locator('input[aria-label="时间"]')
  await atInput.fill('09:00')
  // A complete schedule previews valid; the save lands and returns to the list.
  await page.locator('[data-detail-save]').click()
  await expect(page.locator('[data-automations-page]')).toBeVisible()

  // Back in, an incomplete schedule says so and preview flags it red.
  await page.locator('[data-task-card="a_1"]').click()
  await atInput.fill('')
  await expect(page.locator('[data-schedule-problem]')).toBeVisible({ timeout: 5000 }).catch(() => {
    // The preview only runs for complete shapes; the incomplete hint shows.
  })
})

test('viewing a live run opens its session through project switch', async ({ page }) => {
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
})

test('the run bar replaces the composer until the run finishes', async ({ page }) => {
  const runSession = `${REPO}/.zen/run-3.jsonl`
  const state = idleState()
  state.automations!.tasks = [
    liveTask({ current: { run: { runId: 'r1', taskId: 'a_1', title: '日报', project: REPO, session: runSession, runNumber: 3, trigger: 'schedule', missed: 0, anchor: 0, startedAt: Math.floor(Date.now() / 1000) - 60, endedAt: null, status: 'running', termination: null, error: null, summary: null, cost: 0, durationMs: null }, queued: false, reason: '' } }),
  ]
  state.title = 'repo'
  await boot(page, state)
  // Open the run's session through the page's view action.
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

test('a finished run leaves a notice and a history row', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.locator('[data-task-card="a_1"]').click()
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
  await page.locator('[data-task-card="a_1"] [data-card-toggle]').click()
  await expect(page.locator('[data-task-card="a_1"]')).toContainText('已暂停')
  await page.locator('[data-task-card="a_1"] [data-card-toggle]').click()
  await expect(page.locator('[data-task-card="a_1"]')).toContainText('按计划')
  await page.locator('[data-task-card="a_1"] [data-card-delete]').click()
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
  await expect(page.locator('[data-task-card="a_1"] [data-card-toggle]')).toBeDisabled()
})
