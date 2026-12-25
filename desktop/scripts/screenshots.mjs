#!/usr/bin/env node
/** Shoot the screenshots the READMEs embed.
 *
 *   pnpm dev --port 5173   # in another shell
 *   node scripts/screenshots.mjs
 *   node scripts/screenshots.mjs --only review
 *
 * The desktop boots in a plain browser against the scripted bridge
 * (`src/dev/bridge.ts`), so each scene is a fixture, not a live runtime: the
 * same sessions, diffs and automations the e2e suite drives. Writes into
 * `assets/screenshots/` at 2× so the images stay sharp on a retina README.
 *
 * Design review, which leaves the README's files alone:
 *
 *   ZEN_SHOTS_OUT=/tmp/zen-shots ZEN_SHOTS_CSS=/tmp/try.css node scripts/screenshots.mjs --review
 *
 * `--review` adds a running-turn scene and 2× close-ups of the surfaces a
 * restyle touches first (the composer, the session list, the process rows).
 * `ZEN_SHOTS_CSS` is a stylesheet added after boot, so a candidate token set
 * can be compared against the shipped one without editing the source.
 */

import { mkdir } from 'node:fs/promises'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { chromium } from '@playwright/test'

const HERE = dirname(fileURLToPath(import.meta.url))
const ROOT = resolve(HERE, '..', '..')
const OUT = process.env.ZEN_SHOTS_OUT
  ? resolve(process.env.ZEN_SHOTS_OUT)
  : resolve(ROOT, 'assets', 'screenshots')

const BASE = process.env.ZEN_SHOTS_BASE ?? 'http://127.0.0.1:5173'
/** `--only dark` or `--only dark,chat`: the scenes to shoot, with or without
 * the `desktop-` prefix. */
const onlyArgs = process.argv.includes('--only')
  ? process.argv[process.argv.indexOf('--only') + 1]
      .split(',')
      .map((name) => name.trim())
      .filter(Boolean)
  : null
const wanted = (name) =>
  onlyArgs === null || onlyArgs.includes(name) || onlyArgs.includes(name.replace(/^desktop-/, ''))
const review = process.argv.includes('--review')
const overrideCss = process.env.ZEN_SHOTS_CSS ?? null
/** `en` is the README's language; `zh` shows the Latin face beside CJK. */
const locale = process.env.ZEN_SHOTS_LOCALE ?? 'en'

/** Close-ups for the review: where a restyle shows first. `climb` counts the
 * ancestors between the selector's element and the surface to frame. */
const DETAILS = [
  { name: 'composer', selector: ['textarea'], climb: 3, pad: 16 },
  { name: 'sidebar', selector: ['[data-shell-sidebar]'], climb: 0, pad: 0, maxHeight: 440 },
  // The live process row when there is one; otherwise the turn's settled steps.
  {
    name: 'process',
    selector: ['[data-turn-process][data-running]', '[data-turn-process]'],
    climb: 0,
    pad: 14,
  },
  // The conversation opener: the one place the app speaks, at its largest size.
  {
    name: 'hero',
    selector: ['[data-home-hero]'],
    climb: 0,
    pad: 0,
  },
  // What floats: a menu, the command palette, the notifications popover. Each
  // is only in a shot that opened it.
  { name: 'menu', selector: ['[role="menu"]'], climb: 0, pad: 10 },
  { name: 'palette', selector: ['[data-palette]'], climb: 0, pad: 14 },
  { name: 'notify', selector: ['[data-notifications-popover]'], climb: 0, pad: 10 },
]

async function shootDetails(page, shotName) {
  await mkdir(resolve(OUT, 'details'), { recursive: true })
  for (const detail of DETAILS) {
    const rect = await page.evaluate(
      ({ selector, pick = 0, climb, pad, maxHeight, maxWidth }) => {
        let element = null
        for (const candidate of selector) {
          element = document.querySelectorAll(candidate)[pick] ?? null
          if (element !== null) break
        }
        for (let step = 0; element !== null && step < climb; step += 1) {
          element = element.parentElement
        }
        if (element === null) return null
        const box = element.getBoundingClientRect()
        const height = maxHeight === undefined ? box.height : Math.min(box.height, maxHeight)
        const width = maxWidth === undefined ? box.width : Math.min(box.width, maxWidth)
        // A clip has to sit inside the viewport; the composer rests on its floor.
        const top = Math.max(0, box.top - pad)
        const left = Math.max(0, box.left - pad)
        return {
          x: left,
          y: top,
          width: Math.min(width + pad * 2, window.innerWidth - left),
          height: Math.min(height + pad * 2, window.innerHeight - top),
        }
      },
      detail,
    )
    if (rect === null) continue
    await page.screenshot({
      path: resolve(OUT, 'details', `${shotName}-${detail.name}.png`),
      clip: rect,
    })
  }
}

const now = Math.floor(Date.now() / 1000)

/** One row per session; `project` groups the sidebar, `updated_at` prints the
 * relative age. */
const row = (path, title, project, messages, ageMinutes, current = false) => ({
  path,
  name: title,
  title,
  project,
  project_path: `/work/${project}`,
  messages,
  current,
  pinned: false,
  created_at: now - ageMinutes * 60 - 3600,
  updated_at: now - ageMinutes * 60,
  model: 'deepseek-flash',
  derived_from: '',
})

export const sessions = [
  row('/sessions/reconnect.jsonl', 'Fix the reconnect listener', 'zen-agent', 12, 27, true),
  row('/sessions/budget.jsonl', 'Token budget panel', 'zen-agent', 8, 120),
  row('/sessions/search.jsonl', 'Session search tools', 'zen-agent', 9, 1500),
  row('/sessions/compact.jsonl', 'Compact keeps the session id', 'zen-agent', 4, 2900),
  row('/sessions/vendor.jsonl', 'Vendor scorecard refresh', 'website', 6, 4300),
  row('/sessions/landing.jsonl', 'Landing page copy', 'website', 3, 5800),
]

const todo = (content, status) => ({ content, status })
export const todos = [
  {
    name: 'Tasks',
    tasks: [
      todo('Trace the listener lifecycle in the RPC client', 'completed'),
      todo('Patch client.ts', 'completed'),
      todo('Run the full desktop suite', 'in_progress'),
    ],
  },
]

export const readReconnectTranscript = [
  {
    kind: 'user',
    id: 'u1',
    timestamp: 1,
    text: 'The RPC client stops receiving events after a reconnect. Find the cause and patch it.',
  },
  {
    kind: 'assistant',
    id: 'a1',
    timestamp: 2,
    duration_ms: 1400,
    thinking:
      'The event path is connect() → register a listener → disconnect. I need to see whether the old listener is released before a new connection registers.',
    text: "I'll trace the listener lifecycle in the RPC client first.",
  },
  {
    id: 't1',
    kind: 'tool',
    call_id: 'c1',
    name: 'grep',
    args_preview: '{"pattern":"unlisten","path":"desktop/src"}',
    args: { pattern: 'unlisten', path: 'desktop/src' },
    status: 'ok',
    result_text: '3 matches',
    duration_ms: 24,
    timestamp: 3,
  },
  {
    id: 't2',
    kind: 'tool',
    call_id: 'c2',
    name: 'read_file',
    args_preview: '{"path":"desktop/src/rpc/client.ts"}',
    args: { path: 'desktop/src/rpc/client.ts' },
    status: 'ok',
    result_text: 'export async function connect(…)',
    duration_ms: 17,
    timestamp: 4,
  },
  {
    kind: 'assistant',
    id: 'a2',
    timestamp: 5,
    duration_ms: 2100,
    text: 'Found it. `connect()` replaces the client but leaves the previous `unlisten` handler registered, so the stale listener still owns the callback map and the next subscription silently drops every frame. Release the old listeners before a new connection registers:',
  },
  {
    id: 't3',
    kind: 'tool',
    call_id: 'c3',
    name: 'edit_file',
    args_preview: '{"path":"desktop/src/rpc/client.ts"}',
    args: { path: 'desktop/src/rpc/client.ts' },
    status: 'ok',
    result_text: '+3 -1',
    duration_ms: 38,
    timestamp: 6,
  },
  {
    kind: 'assistant',
    id: 'a3',
    timestamp: 7,
    duration_ms: 5200,
    text: 'Patched `client.ts`: stale listeners are released before a new connection is registered. The existing reconnect e2e case passes.',
  },
  {
    kind: 'user',
    id: 'u2',
    timestamp: 8,
    text: 'Now add a regression case and run the desktop suite.',
  },
  {
    kind: 'assistant',
    id: 'a4',
    timestamp: 9,
    duration_ms: 1100,
    text: 'Added `reconnect.spec.ts`: open, drop, reconnect, assert a frame still arrives.',
  },
  {
    id: 't4',
    kind: 'tool',
    call_id: 'c4',
    name: 'write_file',
    args_preview: '{"path":"desktop/e2e/reconnect.spec.ts"}',
    args: { path: 'desktop/e2e/reconnect.spec.ts' },
    status: 'ok',
    result_text: 'written',
    duration_ms: 12,
    timestamp: 10,
  },
  {
    id: 't5',
    kind: 'tool',
    call_id: 'c5',
    name: 'bash',
    args_preview: '{"command":"pnpm --dir desktop test:e2e reconnect"}',
    args: { command: 'pnpm --dir desktop test:e2e reconnect' },
    status: 'running',
    result_text: '',
    duration_ms: 3400,
    timestamp: 11,
  },
]

export const gitChanges = {
  is_repo: true,
  branch: 'main',
  files: [
    { path: 'desktop/src/rpc/client.ts', state: 'staged', plus: 3, minus: 1 },
    { path: 'desktop/e2e/reconnect.spec.ts', state: 'staged', plus: 48, minus: 0 },
    { path: 'desktop/src/ui/automations/AutomationsPage.module.css', state: 'unstaged', plus: 18, minus: 4 },
    { path: 'desktop/src/ui/automations/TaskDetailPage.tsx', state: 'unstaged', plus: 24, minus: 12 },
    { path: 'desktop/src/ui/composer/ComposerPlate.module.css', state: 'unstaged', plus: 9, minus: 9 },
    { path: 'desktop/src/ui/automations/useStuckHead.ts', state: 'untracked', plus: null, minus: null },
  ],
  untracked_more: 0,
}

export const gitDiff = {
  text: [
    '@@ -112,10 +112,13 @@ export async function connect(cwd: string) {',
    '   if (active !== null) {',
    '-    // A reconnect replaces the client but leaves the old listeners open.',
    '+    // A reconnect replaces the client; release its listeners first, or the',
    '+    // stale ones keep the callback map and every arriving frame is dropped.',
    '+    active.unlisten()',
    '     active = null',
    "   }",
    '   active = await open(cwd)',
    ' }',
    '',
  ].join('\n'),
  binary: false,
  truncated: false,
  missing: false,
}

export const worktrees = {
  root: '/work/zen-agent',
  is_repo: true,
  is_worktree: false,
  main: '/work/zen-agent',
  branch: 'main',
  worktrees: [
    {
      path: '/work/zen-agent',
      head: 'a81b2c3d',
      branch: 'main',
      timestamp: now - 3000,
      bare: false,
      detached: false,
      current: true,
    },
    {
      path: '/work/zen-agent-review',
      head: '4d5e6f70',
      branch: 'fix/reconnect',
      timestamp: now - 86400,
      bare: false,
      detached: false,
      current: false,
    },
  ],
  status: { branch: 'main', staged: 2, dirty: 3, untracked: 1, clean: false },
}

export const gitLog = [
  {
    hash: 'a81b2c3d4e5f6071',
    short: 'a81b2c3',
    parents: ['b2c3d4e5f6071829'],
    subject: 'fix(rpc): release stale listeners on reconnect',
    author: 'Justin Gao',
    timestamp: now - 3000,
    refs: ['HEAD', 'main'],
  },
  {
    hash: 'b2c3d4e5f6071829',
    short: 'b2c3d4e',
    parents: ['c3d4e5f607182930'],
    subject: 'feat(automations): a timetable for the board',
    author: 'Justin Gao',
    timestamp: now - 21600,
    refs: [],
  },
  {
    hash: 'c3d4e5f607182930',
    short: 'c3d4e5f',
    parents: ['d4e5f60718293041'],
    subject: 'feat(desktop): keep the automations head warm',
    author: 'Justin Gao',
    timestamp: now - 86400,
    refs: [],
  },
  {
    hash: 'd4e5f60718293041',
    short: 'd4e5f60',
    parents: ['e5f6071829304152'],
    subject: 'chore: release 0.19.0',
    author: 'Justin Gao',
    timestamp: now - 172800,
    refs: ['v0.19.0'],
  },
  {
    hash: 'e5f6071829304152',
    short: 'e5f6071',
    parents: ['f607182930415263'],
    subject: 'feat(desktop): give every palette its own light',
    author: 'Justin Gao',
    timestamp: now - 259200,
    refs: [],
  },
  {
    hash: 'f607182930415263',
    short: 'f607182',
    parents: ['0718293041526374'],
    subject: 'feat(mcp): builtin Computer Use server',
    author: 'Justin Gao',
    timestamp: now - 345600,
    refs: [],
  },
]

export const fsEntries = {
  '': [
    { name: 'desktop', path: 'desktop', kind: 'dir', size: 0, hidden: false },
    { name: 'docs', path: 'docs', kind: 'dir', size: 0, hidden: false },
    { name: 'zenagent', path: 'zenagent', kind: 'dir', size: 0, hidden: false },
    { name: 'README.md', path: 'README.md', kind: 'file', size: 9842, hidden: false },
    { name: 'pyproject.toml', path: 'pyproject.toml', kind: 'file', size: 2140, hidden: false },
  ],
  desktop: [
    { name: 'src', path: 'desktop/src', kind: 'dir', size: 0, hidden: false },
    { name: 'e2e', path: 'desktop/e2e', kind: 'dir', size: 0, hidden: false },
  ],
  'desktop/src': [{ name: 'rpc', path: 'desktop/src/rpc', kind: 'dir', size: 0, hidden: false }],
  'desktop/src/rpc': [
    { name: 'client.ts', path: 'desktop/src/rpc/client.ts', kind: 'file', size: 4820, hidden: false },
  ],
  'desktop/e2e': [
    { name: 'reconnect.spec.ts', path: 'desktop/e2e/reconnect.spec.ts', kind: 'file', size: 1840, hidden: false },
  ],
}

export const fsFiles = {
  'desktop/src/rpc/client.ts': {
    path: 'desktop/src/rpc/client.ts',
    kind: 'text',
    size: 4820,
    text: 'export async function connect(cwd: string) {\n  if (active !== null) {\n    active.unlisten()\n    active = null\n  }\n  active = await open(cwd)\n}\n',
    total_lines: 7,
    truncated: false,
  },
}

const runView = (task, runNumber, status, extra = {}) => ({
  runId: `r_${task.id}_${runNumber}`,
  taskId: task.id,
  title: task.title,
  project: task.project,
  session: `/sessions/run-${task.id}-${runNumber}.jsonl`,
  runNumber,
  trigger: 'schedule',
  missed: 0,
  anchor: 0,
  startedAt: now - 180,
  endedAt: status === 'running' ? null : now - 120,
  status,
  termination: null,
  error: null,
  summary: null,
  cost: 0.01,
  durationMs: status === 'running' ? null : 60_000,
  ...extra,
})

const liveTask = (over) => ({
  id: 'a_1',
  title: 'Risk scan',
  prompt:
    'Read-only scan of uncommitted changes, TODO/FIXME markers, dependency advisories and dangerous traces. Order findings by what would bite first.',
  project: '/work/zen-agent',
  schedule: { kind: 'weekly', at: '09:30', days: [1, 2, 3] },
  status: 'active',
  permission: 'read-only',
  model: 'deepseek-flash',
  thinking: 'high',
  timeout_minutes: 30,
  max_runs: null,
  keep_runs: 20,
  run_count: 37,
  anchor_at: now - 4000,
  created_at: now - 90000,
  updated_at: now - 600,
  nextDue: now + 86400,
  lastRun: null,
  current: null,
  ...over,
})

export const automations = {
  tasks: [
    liveTask({
      id: 'a_1',
      title: 'Risk scan',
      status: 'active',
      current: { run: runView(liveTask({ id: 'a_1' }), 38, 'running'), queued: false, reason: '' },
      run_count: 38,
    }),
    liveTask({
      id: 'a_2',
      title: 'Dependency check',
      status: 'active',
      permission: 'read-only',
      schedule: { kind: 'weekly', at: '08:30', days: [1, 4] },
      prompt: "Read-only check of the manifests: direct dependencies on outdated majors, packages with known advisories, conflicting version constraints. One sentence per finding.",
      lastRun: runView(liveTask({ id: 'a_2' }), 20, 'failed', {
        startedAt: now - 7200,
        endedAt: now - 5400,
        error: 'npm audit did not finish within 30 minutes and was stopped',
      }),
      nextDue: now + 172800,
    }),
    liveTask({
      id: 'a_3',
      title: 'Uncommitted changes',
      status: 'active',
      permission: 'auto',
      schedule: { kind: 'daily', at: '18:00' },
      prompt: 'Look at git status and diff --stat. If the worktree is clean, say so in one line. Otherwise list each file, its size and what it is.',
      nextDue: now + 7200,
      run_count: 14,
    }),
    liveTask({
      id: 'a_4',
      title: 'Monthly review',
      status: 'active',
      permission: 'read-only',
      schedule: { kind: 'monthly', at: '17:00' },
      prompt: 'Summarize the month: merged work, incidents, and the three decisions that shaped the next month.',
      nextDue: now + 172800,
      run_count: 3,
    }),
    liveTask({
      id: 'a_5',
      title: 'Standup digest',
      status: 'paused',
      permission: 'auto',
      schedule: { kind: 'daily', at: '09:00' },
      prompt: 'Review what changed since yesterday: git log/diff, new commits, open TODOs. Write a standup-ready report with at most three bullets.',
      nextDue: null,
      run_count: 41,
    }),
  ],
  runs: {},
  schedulerActive: true,
}

export const baseState = {
  running: false,
  pending: [],
  calls: [],
  starts: [],
  dialogSelection: null,
  title: 'Fix the reconnect listener',
  transcript: readReconnectTranscript,
  todos,
  sessionRows: sessions,
  statusSession: '/sessions/reconnect.jsonl',
  heldSession: '/sessions/reconnect.jsonl',
  activeRoot: '/work/zen-agent',
  gitChanges,
  gitDiff,
  worktrees,
  gitLog,
  fsEntries,
  fsFiles,
  automations,
}

const shots = [
  {
    name: 'desktop-chat',
    viewport: { width: 1440, height: 1140 },
    theme: 'light',
    // The compact overview card floats over the transcript on a fresh profile;
    // the hero is about the turn, so start it collapsed.
    storage: { 'zen.overview.open': false },
    state: baseState,
    async run(page) {
      await page.waitForTimeout(900)
      const m = await page.evaluate(() => {
        const flow = document.querySelector('[data-chat-flow]')
        const scroller = flow?.parentElement
        return {
          flowH: flow?.scrollHeight ?? 0,
          clientH: scroller?.clientHeight ?? 0,
          top: scroller?.scrollTop ?? 0,
        }
      })
      console.log('       transcript', JSON.stringify(m))
    },
  },
  {
    name: 'desktop-dark',
    viewport: { width: 1440, height: 1140 },
    theme: 'dark',
    // The compact overview card floats over the transcript on a fresh profile;
    // the hero is about the turn, so start it collapsed.
    storage: { 'zen.overview.open': false },
    state: baseState,
    async run(page) {
      await page.waitForTimeout(900)
    },
  },
  {
    name: 'desktop-review',
    viewport: { width: 1800, height: 1080 },
    theme: 'light',
    // The review rail and the diff share the panel; 360 keeps only the diff.
    storage: { 'zen.rightbar.width': 760 },
    state: baseState,
    async run(page) {
      await page.getByRole('button', { name: 'Open work panel' }).click()
      // The launcher is re-rendered as the panel slides in, so wait for the
      // panel to settle before asking it for a tab.
      await page.locator('[data-work-panel]').waitFor({ state: 'visible' })
      await page.waitForTimeout(600)
      await page.getByRole('button', { name: 'Open a work panel tab' }).click()
      await page.locator('[data-work-panel]').getByRole('menuitem', { name: 'Git' }).click()
      await page.waitForTimeout(400)
      await page.locator('[data-work-panel]').getByRole('button', { name: /client\.ts/ }).first().click()
      await page.waitForTimeout(800)
    },
  },
  {
    name: 'desktop-automations',
    viewport: { width: 1440, height: 1000 },
    theme: 'light',
    state: { ...baseState, title: 'zen-agent' },
    async run(page) {
      await page.locator('[data-rail-item="automations"]').click()
      // Off the rail key, so its hover tip is not in the shot: the panel
      // shows the task list, the center the day's rail.
      await page.mouse.move(900, 860)
      await page.waitForTimeout(900)
    },
  },
]

const reviewShots = ['dark', 'light'].flatMap((theme) => [
  {
    name: `review-running-${theme}`,
    viewport: { width: 1440, height: 1140 },
    theme,
    storage: { 'zen.overview.open': false },
    state: { ...baseState, running: true },
    async run(page) {
      await page.waitForTimeout(900)
    },
  },
  {
    // A returning user with an empty session: the conversation opener.
    name: `review-hero-${theme}`,
    viewport: { width: 1440, height: 1140 },
    theme,
    storage: { 'zen.last.cwd': '/work', 'zen.overview.open': false },
    state: { ...baseState, title: 'zen-agent', transcript: [], running: false },
    async run(page) {
      await page.waitForSelector('[data-home-hero]')
      await page.mouse.move(1200, 900)
      await page.waitForTimeout(900)
    },
  },
  {
    // What floats over the opener: the model menu, the one menu every
    // session opens, on the knob it opens from.
    name: `review-float-${theme}`,
    viewport: { width: 1440, height: 1140 },
    theme,
    storage: { 'zen.last.cwd': '/work', 'zen.overview.open': false },
    state: { ...baseState, title: 'zen-agent', transcript: [], running: false },
    async run(page) {
      await page.waitForSelector('[data-home-hero]')
      await page.getByRole('button', { name: /deepseek-flash/ }).click()
      await page.locator('[role="menu"]').first().waitFor({ state: 'visible' })
      await page.waitForTimeout(700)
    },
  },
  {
    name: `review-palette-${theme}`,
    viewport: { width: 1440, height: 1140 },
    theme,
    storage: { 'zen.overview.open': false },
    state: { ...baseState, title: 'zen-agent', transcript: [], running: false },
    async run(page) {
      await page.keyboard.press(process.platform === 'darwin' ? 'Meta+k' : 'Control+k')
      await page.locator('[data-palette]').waitFor({ state: 'visible' })
      await page.waitForTimeout(700)
    },
  },
  {
    // A waiting release, so the popover has a card to show.
    name: `review-notify-${theme}`,
    viewport: { width: 1440, height: 1140 },
    theme,
    storage: {
      'zen.overview.open': false,
      'zen.update.cache': { checkedAt: Date.now(), latest: '99.0.0', notified: null },
    },
    state: { ...baseState, title: 'zen-agent', transcript: [], running: false },
    async run(page) {
      await page.getByRole('button', { name: 'Notifications' }).click()
      await page.locator('[data-notifications-popover]').waitFor({ state: 'visible' })
      await page.waitForTimeout(700)
    },
  },
])

// Shooting is the script's own job; importing it for its fixtures must not
// open a browser (a review probe imports it for the session state).
const invokedDirectly =
  process.argv[1] !== undefined &&
  pathToFileURL(resolve(process.argv[1])).href === pathToFileURL(join(HERE, 'screenshots.mjs')).href

async function shoot() {
  const browser = await chromium.launch()
  try {
    await mkdir(OUT, { recursive: true })
    for (const shot of review ? [...shots, ...reviewShots] : shots) {
      if (!wanted(shot.name)) continue
      const context = await browser.newContext({
        viewport: shot.viewport,
        deviceScaleFactor: 2,
      })
      const page = await context.newPage()
      page.on('pageerror', (error) => {
        console.error(`  page error in ${shot.name}: ${String((error && error.stack) || error).slice(0, 900)}`)
      })
      await page.addInitScript(
        ({ state, theme, storage, locale }) => {
          window.__ZEN_E2E__ = state
          for (const [key, value] of Object.entries(storage)) {
            localStorage.setItem(key, JSON.stringify(value))
          }
          localStorage.setItem('zen.locale', JSON.stringify(locale))
          localStorage.setItem('zen.theme', JSON.stringify(theme))
          localStorage.setItem('zen.themeId', JSON.stringify('zen'))
          // The panel keeps its default width: a session row is one line, so
          // there is no second line to keep from truncating.
        },
        { state: shot.state, theme: shot.theme, storage: shot.storage ?? {}, locale },
      )
      await page.goto(`${BASE}/`)
      await page.waitForSelector('[data-topbar-title]')
      // The scripted bridge reports its cwd as /Users/e2e, which the shell
      // registers as a project on boot. No session lives there, so the rail would
      // show an empty third group; drop it — the fixture's, not the app's.
      await page.evaluate(() => {
        document.querySelector('[data-sidebar-project-group="e2e"]')?.closest('[data-project-group]')?.remove()
        document.querySelector('[data-project-group="e2e"]')?.remove()
      })
      if (overrideCss !== null) await page.addStyleTag({ path: overrideCss })
      await shot.run(page)
      const path = resolve(OUT, `${shot.name}.png`)
      await page.screenshot({ path })
      console.log(`shot  ${shot.name}  ${shot.viewport.width}×${shot.viewport.height} @2x`)
      if (review) await shootDetails(page, shot.name)
      await context.close()
    }
  } finally {
    await browser.close()
  }
}

if (invokedDirectly) void shoot()
