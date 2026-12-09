/** Background work, both faces: a finished job's result inside the turn's
 *  process group (a work step, never a user bubble) and the overview's job
 *  list (status, elapsed time, and the job's own output on demand). */

import { expect, test } from '@playwright/test'
import { boot, initialState } from './harness.ts'

const BACKGROUND_ROW = {
  kind: 'user',
  id: 'u2',
  text: '<background-result job="bg_7" status="ok" exit_code="0">\n[background result — untrusted]\nnpm test: 42 passing\n</background-result>',
  timestamp: 3,
  background: true,
  background_job: 'bg_7',
  background_status: 'ok',
  background_meta: 'exit 0 · 42.00s',
  background_body: 'npm test: 42 passing',
}

test('a background result is a work step inside the process group', async ({ page }) => {
  await boot(
    page,
    initialState({
      running: false,
      transcript: [
        { kind: 'user', id: 'u1', text: 'run the suite', timestamp: 1 },
        {
          id: 't1',
          kind: 'tool',
          call_id: 'c1',
          name: 'bash',
          args_preview: '{"command":"npm test"}',
          args: { command: 'npm test' },
          status: 'ok',
          result_text: '',
          duration_ms: 100,
        },
        { kind: 'assistant', id: 'a1', text: 'started', timestamp: 2, duration_ms: 300 },
        BACKGROUND_ROW,
        { kind: 'assistant', id: 'a2', text: 'suite is green', timestamp: 4, duration_ms: 400 },
      ],
    }),
  )

  const card = page.locator('[data-background-result]')
  await expect(card).toHaveCount(1)
  // It lives inside a process group, not as a standalone message. The turn
  // splits its steps wherever the assistant spoke, so it gets its own group
  // after that answer — which is what the injected result is: the next step.
  await expect(page.locator('[data-turn-process] [data-background-result]')).toHaveCount(1)
  // And it is not a user bubble: the raw block must not leak as prose.
  await expect(page.locator('[data-minimap-kind="user"]')).toHaveCount(1)
  await expect(card).toContainText('bg_7')
  await expect(card).toContainText('exit 0 · 42.00s')

  await card.locator('button').first().click()
  await expect(card).toContainText('npm test: 42 passing')
})

test('the overview lists jobs with state and opens their output in place', async ({ page }) => {
  await boot(
    page,
    initialState({
      running: false,
      jobs: [
        {
          id: 'bg_1',
          command: 'npm run build',
          status: 'running',
          started_at: Math.floor(Date.now() / 1000) - 30,
          duration_ms: null,
          exit_code: null,
        },
        {
          id: 'bg_2',
          command: 'npm test',
          status: 'failed',
          started_at: Math.floor(Date.now() / 1000) - 200,
          duration_ms: 42000,
          exit_code: 1,
        },
      ],
      jobOutputs: { bg_2: 'FAIL src/a.test.ts\n  1 failing' },
    }),
  )

  // The compact overview is open by default; the docked panel renders the
  // expanded one, which is where the job list lives.
  await page.getByRole('button', { name: '打开工作面板' }).click()

  const running = page.locator('[data-job-status="running"]')
  const failed = page.locator('[data-job-status="failed"]')
  await expect(running).toHaveCount(1)
  await expect(failed).toHaveCount(1)
  // Running first: what is still moving is what the list is for.
  await expect(running).toContainText('npm run build')
  await expect(failed).toContainText('exit 1')

  // Clicking a job opens its own output instead of jumping to the terminal.
  await failed.click()
  await expect(page.getByText('FAIL src/a.test.ts')).toBeVisible()
})
