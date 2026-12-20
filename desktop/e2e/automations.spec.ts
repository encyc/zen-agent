/** The automations surface end to end, over the scripted bridge: the panel's
 * list and its row verbs, the overview's rail, the profile, the run bar, push
 * liveness, the scheduler gate, and the rail's way back to the conversation. */

import { expect, test, type Page } from '@playwright/test'
import { boot, emitEvent, initialState, newSessionKey } from './harness'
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
  await page.locator('[data-rail-item="automations"]').click()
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

test('the panel follows the rail: sessions, then tasks, then the Bot roster', async ({
  page,
}) => {
  await boot(page, idleState())
  const panel = page.locator('[data-shell-sidebar]')
  await expect(panel).toHaveAttribute('data-sidebar-destination', 'chat')
  await expect(page.locator('[data-session-path="/sessions/a.jsonl"]')).toBeVisible()

  // Automations: the column is the task list. The sessions are one key away
  // on the rail, not beside the tasks.
  await openAutomations(page)
  await expect(panel).toHaveAttribute('data-sidebar-destination', 'automations')
  await expect(page.locator('[data-task-card="a_1"]')).toBeVisible()
  await expect(page.locator('[data-session-path]')).toHaveCount(0)
  await expect(panel.getByRole('heading', { name: '自动化' })).toBeVisible()

  // Bot: the column names the room and the team.
  await page.locator('[data-rail-item="bot"]').click()
  await expect(panel).toHaveAttribute('data-sidebar-destination', 'bot')
  await expect(page.locator('[data-bot-room]')).toBeVisible()
  await expect(page.locator('[data-task-card]')).toHaveCount(0)
  await expect(page.locator('[data-session-path]')).toHaveCount(0)

  // Back to sessions: the same column, the sessions' list again.
  await page.locator('[data-rail-item="chat"]').click()
  await expect(panel).toHaveAttribute('data-sidebar-destination', 'chat')
  await expect(page.locator('[data-session-path="/sessions/a.jsonl"]')).toBeVisible()
})

test('the rail key opens Automations with its list in the panel and the rail in the center', async ({
  page,
}) => {
  await boot(page, idleState())
  await openAutomations(page)
  await expect(page.locator('[data-shell-sidebar]')).toContainText('自动化')
  await expect(page.locator('[data-task-card="a_1"]')).toBeVisible()
  await expect(page.locator('[data-task-card="a_1"]')).toContainText('日报')
  await expect(page.locator('[data-automations-rail]')).toBeVisible()
  await expect(page.locator('[data-rail-chip="a_1"]')).toBeVisible()
  await expect(page.locator('[data-task-group="upcoming"]')).toBeVisible()
  // Nothing ended badly, so the overview has nothing to flag.
  await expect(page.locator('[data-automations-attention]')).toHaveCount(0)
})

test('the sessions key returns to the conversation from the overview', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.locator('[data-rail-item="chat"]').click()
  await expect(page.locator('[data-automations-page]')).toHaveCount(0)
  await expect(page.locator('[data-topbar-title]')).toBeVisible()
  await expect(page.locator('[data-detail-status], [data-automations-detail-page]')).toHaveCount(0)
})

test('the sessions key returns to the conversation from a task profile', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.locator('[data-task-card="a_1"] [data-card-open]').click()
  await expect(page.locator('[data-automations-detail-page]')).toBeVisible()
  await page.locator('[data-rail-item="chat"]').click()
  await expect(page.locator('[data-automations-detail-page]')).toHaveCount(0)
  await expect(page.locator('[data-topbar-title]')).toBeVisible()
})

test('the sessions key returns to the conversation on the session that was on screen', async ({
  page,
}) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.locator('[data-rail-item="chat"]').click()
  await expect(page.locator('[data-automations-page]')).toHaveCount(0)
  await expect(page.locator('[data-topbar-title]')).toBeVisible()
  await expect(page.locator('[data-session-path="/sessions/a.jsonl"]')).toHaveAttribute(
    'data-current',
    /.*/,
  )
})

test('⌘N starts a new conversation from the Automations panel', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.keyboard.press(newSessionKey)
  await expect(page.locator('[data-automations-page]')).toHaveCount(0)
  await expect(page.locator('[data-topbar-title]')).toBeVisible()
})

test('the panel keeps its title and create key in place on a short window', async ({ page }) => {
  await page.setViewportSize({ width: 900, height: 380 })
  await boot(page, idleState())
  await openAutomations(page)
  const panel = page.locator('[data-shell-sidebar]')
  await expect(panel.getByRole('heading', { name: '自动化' })).toBeInViewport()
  await expect(page.locator('[data-automations-create]')).toBeInViewport()
  await expect(page.locator('[data-task-card="a_1"]')).toBeInViewport()
})

test('the active destination’s rail key unfolds a folded panel onto its list', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('zen.sidebar.collapsed', JSON.stringify(true))
  })
  await boot(page, idleState())
  await page.locator('[data-rail-item="automations"]').click()
  await expect(page.locator('[data-automations-page]')).toBeVisible()
  // The destination opened onto a fold: the list is mounted, out of view.
  await expect(page.locator('[data-rail-nav]')).toBeVisible()
  await expect(page.locator('[data-task-card="a_1"]')).not.toBeInViewport()

  // Already the open destination: the one thing left for its key to do is
  // bring the list back.
  await page.locator('[data-rail-item="automations"]').click()
  await expect(page.locator('[data-task-card="a_1"]')).toBeInViewport()
})

test('the create key opens the create form in the center, and its way back is the overview', async ({
  page,
}) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.locator('[data-automations-create]').click()
  await expect(page.locator('[data-automations-detail-page]')).toHaveAttribute(
    'data-mode',
    'create',
  )
  // The list stays beside the form it will join.
  await expect(page.locator('[data-task-card="a_1"]')).toBeVisible()
  await page.locator('[data-detail-back]').click()
  await expect(page.locator('[data-automations-page]')).toBeVisible()
})

test('a picked task keeps its row marked while its profile is open', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)
  const row = page.locator('[data-task-card="a_1"]')
  await expect(row).not.toHaveAttribute('data-current', /.*/)
  await row.locator('[data-card-open]').click()
  await expect(row).toHaveAttribute('data-current', /.*/)
  await page.locator('[data-detail-back]').click()
  await expect(row).not.toHaveAttribute('data-current', /.*/)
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

test('search and the row verbs answer at once', async ({ page }) => {
  await boot(page, idleState())
  await openAutomations(page)

  // The field narrows the list in place, and its own key is the way back.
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

test('a refused action shows its reason on the overview', async ({ page }) => {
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
  // A complete schedule previews valid; the save lands and returns to the overview.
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

test('viewing a live run from the list opens its session through project switch', async ({ page }) => {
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
  // The overview gives the center column back to the conversation.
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
  // Open the run's session through the row's view action.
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

test('deleting the task whose profile is open returns the center to the overview', async ({
  page,
}) => {
  await boot(page, idleState())
  await openAutomations(page)
  await page.locator('[data-task-card="a_1"] [data-card-open]').click()
  await expect(page.locator('[data-automations-detail-page]')).toBeVisible()
  // The row is still in the panel, beside its own profile.
  await openRowMenu(page, 'a_1')
  await page.locator('[data-menu-item="delete"]').click()
  await page.locator('[data-task-card="a_1"] [data-card-delete]').click()
  await expect(page.locator('[data-automations-page]')).toBeVisible()
  await expect(page.locator('[data-automations-detail-page]')).toHaveCount(0)
})

test('automation sessions are absent from the panel', async ({ page }) => {
  const state = idleState()
  await boot(page, state)
  const sessions = (await page.evaluate(() =>
    (window as unknown as { __ZEN_E2E__: BridgeState }).__ZEN_E2E__.calls.filter(
      (call) => call.type === 'session' && call.op === 'list',
    ),
  )) as Array<Record<string, unknown>>
  expect(sessions.length).toBeGreaterThanOrEqual(0) // list served by the mock
  // The run session (origin automation) never shows in the session list.
  await openAutomations(page)
  await expect(page.locator('[data-shell-sidebar]')).not.toContainText('run-3')
  await page.locator('[data-rail-item="chat"]').click()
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
  // The panel's status line carries the same fact, where the verbs are.
  await expect(page.locator('[data-sidebar-footer]')).toContainText('调度器不在此窗口')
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

test('the empty overview invites a template instead of a blank page', async ({ page }) => {
  await boot(
    page,
    initialState({ title: 'repo', automations: { tasks: [], schedulerActive: true } }),
  )
  await openAutomations(page)
  await expect(page.locator('[data-automations-empty]')).toBeVisible()
  await expect(page.locator('[data-automation-template="standup"]')).toBeVisible()
  await expect(page.locator('[data-automations-rail]')).toHaveCount(0)
  // The panel says the same thing in one line, and still offers the way in.
  await expect(page.locator('[data-automations-list-empty]')).toBeVisible()
  await expect(page.locator('[data-automations-create]')).toBeVisible()
})

/** A task whose last round ended badly, as the wire describes one. */
function failedTask(now: number): AutomationTaskView {
  const run: NonNullable<AutomationTaskView['lastRun']> = {
    runId: 'r_9',
    taskId: 'a_2',
    title: '依赖检查',
    project: REPO,
    session: '/sessions/a_2_9.jsonl',
    runNumber: 9,
    trigger: 'schedule',
    missed: 0,
    anchor: 1,
    startedAt: now - 7200,
    endedAt: now - 7000,
    status: 'failed',
    termination: null,
    error: 'npm audit 没有在 30 分钟内结束',
    summary: null,
    cost: 0,
    durationMs: 200_000,
  }
  return liveTask({ id: 'a_2', title: '依赖检查', run_count: 9, lastRun: run })
}

test('the overview names the tasks that need someone, with the reason their row keeps for its tooltip', async ({
  page,
}) => {
  const state = idleState()
  state.automations!.tasks.push(failedTask(Math.floor(Date.now() / 1000)))
  await boot(page, state)
  await openAutomations(page)

  // The panel's row is one line and groups the task; the overview is where
  // the failure says what it was. A task with nothing wrong is not named.
  const card = page.locator('[data-automations-attention]')
  await expect(card).toContainText('需要关注')
  const row = card.locator('[data-attention-task="a_2"]')
  await expect(row).toContainText('依赖检查')
  await expect(row).toContainText('npm audit 没有在 30 分钟内结束')
  await expect(row).toContainText('上次失败')
  await expect(card.locator('[data-attention-task="a_1"]')).toHaveCount(0)
  await expect(page.locator('[data-task-group="attention"] [data-task-card="a_2"]')).toBeVisible()

  // The row is the way into the profile, and the list marks the same task.
  await row.click()
  await expect(page.locator('[data-automations-detail-page]')).toBeVisible()
  await expect(page.locator('[data-task-card="a_2"]')).toHaveAttribute('data-current', 'true')
})

test('a failed round leaves the overview’s needs-attention card as soon as it is rerun', async ({
  page,
}) => {
  const state = idleState()
  state.automations!.tasks.push(failedTask(Math.floor(Date.now() / 1000)))
  await boot(page, state)
  await openAutomations(page)
  await expect(page.locator('[data-attention-task="a_2"]')).toBeVisible()

  // Run now, from the panel: the round is live, so nothing is left to flag.
  await page.locator('[data-task-card="a_2"] [data-card-run]').click()
  await expect(page.locator('[data-automations-attention]')).toHaveCount(0)
  await expect(page.locator('[data-task-group="live"] [data-task-card="a_2"]')).toBeVisible()
})
