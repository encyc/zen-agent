# 自动化任务重做（桌面端） Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 按 ZCode 的形态做出自动化的任务页、详情页（设置 / 历史），运行中的任务可以点进会话实时查看，并且每个按钮点下去当场有看得见的反馈。

**Architecture:** 桌面端只通过 `automations` 这一域的 rpc 操作读写任务，通过 `automation_changed` 推送事件得知变化（不轮询）。看一轮运行走已有的 `openProject(root, session)`：有槽持有这个会话时它被原样激活、逐字流式。页面的所有判断逻辑（状态推导、筛选、文案、调度控件的校验）做成不碰 DOM 的纯函数，用 `node --test` 覆盖；界面行为用 Playwright 走 scripted bridge 覆盖。

**Tech Stack:** React 18 + zustand 5 + CSS Modules；Tauri 2；TypeScript（`tsc --noEmit` 严格）；Playwright（`desktop/e2e/harness.ts`）；中英双语文案（`desktop/src/i18n/`）。

**Spec:** `docs/superpowers/specs/2026-11-28-automations-redo-design.md`

**前置条件:** `docs/superpowers/plans/2026-11-28-automations-redo-backend.md` 已全部完成（`automations` 的新 op、`AutomationTaskView` 等 wire 形状、推送事件、`SessionSummary.origin` 都已在 `wire.gen.ts` 里）。右栏的 v1 面板在后端计划的 Task 9 已经删除。

**与 spec 的一处出入:** 详情页里未保存的时间表要预览"下次运行"，校验和计算必须只有一份实现（Python 的 `Schedule.next_slot`）。所以后端多了一个只读操作 `automations preview {schedule} → {valid, problem, next}`（已写入后端计划 Task 9），前端不重复实现 cron。

## Global Constraints

- 新增的界面文字一律走 `t('…')`，中英两个 key 都要有（`python3 scripts/check_i18n.py` 是门禁）。新文案放 `desktop/src/i18n/messages-automations.ts`，在 `messages.ts` 里像 `messages-panes.ts` 那样展开进去。
- 颜色、圆角、间距、动效只用现有的设计 token（`pnpm lint:tokens`、`pnpm lint:motion` 是门禁）。
- 贴线的文件不许再加：`desktop/src/ui/SidebarCoding.tsx`（784/800 行）一行不动；`desktop/src/state/appStore.ts`（1104/1195 行）只允许 Task 2 里加的那几行；`desktop/src/dev/bridge.ts`（1018/1040 行）只允许加一个 `import`、类型扩展和一个 `case`，mock 的实现放进新文件。
- 每个会让人等待的按钮，点下去**同步**就要有看得见的状态（乐观更新，或禁用加加载态）；失败就地显示在点击发生的那一页。不允许"点了什么都没发生"。
- 不新增 npm 依赖，不改 Rust。
- 每个任务结束时以下三条全绿：`cd desktop && pnpm exec tsc --noEmit && pnpm test`、`python3 scripts/check_architecture.py`。最后一个任务另跑 Playwright 与两条样式检查。

## Review Focus

1. 推送事件到达时用户正停在详情页 → 进行中的那一行和历史自动更新，不需要手动刷新。→ Task 1。
2. 调度器不归这个窗口管（同时开着两个 Zen）→ 列表照常显示，「立即运行」和「停止」禁用并说明原因，而不是点了报错。→ Task 3。
3. 用户正看着运行会话时这一轮跑完 → 状态条换回输入框，设置回放恰好一次，来源标签还在。→ Task 2、Task 7。
4. 点「查看」时 `project switch` 被拒（项目目录已被删）→ 错误就地显示，视图不被切到一个空白的对话。→ Task 2。
5. 任务的 `nextDue` 是 `null`（一次性任务已经跑完）→ 卡片显示「已完成」，不显示「下次：Invalid date」。→ Task 3。

---

### Task 1: 接线基础——启动参数、事件类型、自动化 store

**Files:**
- Modify: `desktop/src/state/appStore.ts:198`（`bootChild` 传给 `rpc.start` 的 `args` 末尾加 `'--automations'`）、`desktop/src/rpc/types-events.ts`、`desktop/src/rpc/types.ts`（按现有做法把 `wire.gen.ts` 里的 `AutomationTaskView` / `AutomationRunView` / `AutomationCurrent` 再导出）
- Create: `desktop/src/state/automationsStore.ts`
- Test: `desktop/tests/automationsStore.test.ts`

**Interfaces:**
- Consumes: wire 形状（camelCase）`AutomationTaskView`、`AutomationRunView`、`AutomationCurrent`；op 见后端计划 Task 9（请求字段 snake_case：`task_id`、`title`、`prompt`、`project`、`schedule`、`permission`、`model`、`thinking`、`timeout_minutes`、`max_runs`、`keep_runs`、`enabled`）
- Produces:
  - `types-events.ts`: `export interface AutomationChangedEvent { type: 'automation_changed'; reason: 'run_started' | 'run_finished' | 'tasks_changed'; task_id: string; run_id: string; status: string }`
  - `automationsStore.ts`:
    - `export interface AutomationInput { title; prompt; project; schedule: Record<string, unknown>; permission: 'auto' | 'read-only'; model: string | null; thinking: string | null; timeout_minutes: number; max_runs: number | null; keep_runs: number }`
    - `export type TaskStatus = 'running' | 'queued' | 'failed' | 'paused' | 'completed' | 'expired' | 'ok'`
    - `export function taskStatus(task: AutomationTaskView, requestedAt: number | undefined): TaskStatus`（服务端的 `current` 优先：有运行 → `running`，排队 → `queued`；其次本地刚点过「立即运行」→ `queued`；再按 `status` 与 `lastRun.status`：`paused`、`completed`、`expired`，上次是 `failed | timeout | stopped | interrupted` → `failed`，其余 `ok`）
    - `export function inFlightSessions(state): Record<string, { taskId; title; runNumber; runId; startedAt }>`（`session` 路径 → 正在跑的那一轮）
    - `export function watchAutomationEvents(rpc, onEvents: (events: AutomationChangedEvent[]) => void, quietMs = 250): () => void`（用 `rpc.onFrame` 订阅；静默 250ms 后把这一串事件**全部**交给回调，一个都不丢）
    - `export const useAutomationsStore`，state：`tasks`、`runs`（只存打开过历史的任务）、`warnings`、`schedulerActive`、`loading: 'idle' | 'loading' | 'failed'`、`error: string | null`、`notice: { taskId; title; runId; status; session } | null`、`requested: Record<string, number>`；动作：`refresh()`、`loadRuns(taskId)`、`create(input)`、`update(id, patch)`、`remove(id)`、`setEnabled(id, enabled)`、`runNow(id)`、`stop(id)`、`clearError()`、`dismissNotice()`
    - 测试用的注入口：`setAutomationsTransport(send)`（默认取 `useAppStore.getState().client().send`）
  - `appStore.ts`: 启动 host 时始终带 `--automations`

乐观更新的约定：`setEnabled` 当场改本地的 `status`，失败时改回去并把原因写进 `error`；`remove` 当场移走这一行，失败时放回；`runNow` 当场在 `requested` 里记下时间。`refresh()` 失败时保留上一次的任务列表并把 `loading` 置为 `failed`。

- [ ] **Step 1: 写失败的测试** `desktop/tests/automationsStore.test.ts`

```ts
test('setEnabled flips the row at once and restores it with an inline error when the host refuses')
test('remove drops the row at once and puts it back on failure')
test('taskStatus prefers the live run, then a requested run, then the last result', () => {
  // current.run → 'running'；current.queued → 'queued'；requestedAt + 无 current → 'queued'
  // status 'paused' → 'paused'；lastRun.status 'timeout' → 'failed'；nextDue null + status 'completed' → 'completed'
})
test('watchAutomationEvents merges a burst into one callback and keeps every run_finished')
test('a failed refresh keeps the last tasks and marks loading failed', () => { /* Review Focus 1：先成功一次，再让 transport 抛错 */ })
test('a run_finished event reloads the open task history', () => { /* Review Focus 1 */ })
test('inFlightSessions maps the live run session to its task')
```

- [ ] **Step 2: 跑测试确认失败** — Run: `cd desktop && node --test tests/automationsStore.test.ts` — Expected: FAIL（模块不存在）
- [ ] **Step 3: 实现 `types-events.ts` 的类型、`types.ts` 的再导出、`automationsStore.ts`、`appStore.ts` 的启动参数**
- [ ] **Step 4: 跑测试确认通过** — Run: `cd desktop && pnpm exec tsc --noEmit && pnpm test` — Expected: 全绿
- [ ] **Step 5: Commit** — `git commit -m "feat(desktop): automations store over the new ops and push events"`

---

### Task 2: 导航——进入自动化、看一轮运行、会话归属

**Files:**
- Modify: `desktop/src/state/stores.ts:522`（`AppView` 加 `'automations'`）、`desktop/src/App.tsx:261`（`view === 'automations'` 分支，与 `settings` 分支同构：`AppFrame` 保留侧栏，中栏是页面）、`desktop/src/ui/Sidebar.tsx`（上区加「自动化」一行，`data-sidebar-nav="automations"`，当前视图是它时 `aria-current="page"`）、`desktop/src/state/sessionGroups.ts`（`sessionSections` 不列 `origin === 'automation'` 的会话）、`desktop/src/state/appStore.ts:526`（`openProject(path, target, opts?: { replayPrefs?: boolean })`，默认回放；为 `false` 时跳过第 606 行的 `restorePrefs`）、`desktop/src/i18n/messages.ts`（侧栏那一行的 key）
- Create: `desktop/src/state/automationNav.ts`、`desktop/src/ui/automations/AutomationsPage.tsx`（此任务只是一个带标题的空壳，Task 3 填满）
- Test: `desktop/tests/automationNav.test.ts`、`desktop/tests/sessionGroups.test.ts`（加一个用例）

**Interfaces:**
- Consumes: Task 1 的 `inFlightSessions`、`watchAutomationEvents`
- Produces（`automationNav.ts`）:
  - `export async function openAutomationRun(project: string, session: string): Promise<void>`：永远调用 `openProject(project, session, opts)`；`session` 上有运行在跑时 `opts = { replayPrefs: false }`，否则默认。发出去的是 `project switch {root, resume}`；只有返回的会话不是目标时才由 `openProject` 自己补 `session resume`。**不按文件名查列表，不走 `openSession`。**
  - `export async function replaySettingsOnceIdle(session: string): Promise<void>`：`session` 上没有运行在跑时调一次 `restorePrefs(get)`。在 `run_finished` 事件之后对当前打开的会话调用
  - `export function goAutomations(): void`：`setView('automations')`
  - 启动时（`ensureFrameWiring` 被调用的地方）安装 `watchAutomationEvents`：事件到了 → `refresh()`；有 `run_finished` → 设 `notice`，并且若这一轮的会话正开着 → `replaySettingsOnceIdle`
- `openProject` 被拒时：`showFrameError` 照旧，**并且**把同一句原因写进 `useAutomationsStore` 的 `error`，视图留在原处（Review Focus 4）

- [ ] **Step 1: 写失败的测试**（给 `useAppStore` 注入一个记录每次 `send` 的假客户端）

```ts
test('openAutomationRun always sends project switch with root and resume', () => {
  // 假客户端对 project switch 返回 { session: <目标> }；断言没有发出 session resume
})
test('an in-flight run opens without replaying mode, model or thinking, and replays once it finishes', () => {
  // Review Focus 3：运行中打开 → 没有 mode / model / thinking 帧；run_finished 之后恰好一次
})
test('a refused switch keeps the view and shows the reason inline', () => { /* Review Focus 4 */ })
test('automation run sessions are not listed in the sidebar sections')
```

- [ ] **Step 2: 跑测试确认失败** — Run: `cd desktop && node --test tests/automationNav.test.ts tests/sessionGroups.test.ts` — Expected: FAIL
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试确认通过** — Run: `cd desktop && pnpm exec tsc --noEmit && pnpm test` — Expected: 全绿
- [ ] **Step 5: Commit** — `git commit -m "feat(desktop): automations view and the one way into a run's session"`

---

### Task 3: 任务页

**Files:**
- Create: `desktop/src/ui/automations/AutomationsPage.tsx`（填满）、`AutomationsPage.module.css`、`desktop/src/ui/automations/TaskCard.tsx`、`desktop/src/state/automationsView.ts`、`desktop/src/i18n/messages-automations.ts`
- Modify: `desktop/src/i18n/messages.ts`（展开 `automationsZh` / `automationsEn`）
- Test: `desktop/tests/automationsView.test.ts`

**Interfaces:**
- Consumes: Task 1 的 store 与 `taskStatus`；Task 2 的 `openAutomationRun`；已有的 `prefs` / `set_pref` op（开关 `keep_awake`，读法照 `desktop/src/state/prefs.ts`）
- Produces（`automationsView.ts`，全部是纯函数）:
  - `export type Filter = 'all' | 'running' | 'done' | 'failed'`
  - `export function filterTasks(tasks, filter: Filter, query: string, now: number): AutomationTaskView[]`（进行中 = `running` 或 `queued`；已完成 = `completed` 或上次 `done`；失败 = `failed`；搜索匹配标题与指令，不分大小写）
  - `export function scheduleText(schedule: Record<string, unknown>, locale: 'zh' | 'en'): string`（只是把结构排成人话，措辞与后端 `describe` 一致；`cron` 显示表达式）
  - `export function cardLine(task, status: TaskStatus, now: number, locale): { mark: 'clock' | 'running' | 'failed'; text: string; view: boolean }`
  - `export function schedulerActionsEnabled(schedulerActive: boolean): boolean`
  - `export function tzLabel(offsetMinutes: number): string`（`GMT+8` / `GMT-5`）

界面上每个可点的东西都有稳定的测试锚点：页面 `data-automations-page`、卡片 `data-task-card="<id>"`、筛选 `data-automation-filter`、唤醒开关 `data-keep-awake`、卡片里的按钮 `data-card-run` / `data-card-toggle` / `data-card-delete` / `data-card-view`、刷新 `data-automations-refresh`、新建 `data-automations-create`。卡片网格、筛选条、唤醒横幅、空态、模板区、就地错误条的版式照 spec §7.8 的草图；模板区在这个任务里先渲染标题和四张卡片的占位（Task 4 接上）。

- [ ] **Step 1: 写失败的测试** `desktop/tests/automationsView.test.ts`

```ts
test('filters: running, done, failed and the search box')
test('cardLine: a live run shows the elapsed time and a view action')
test('cardLine: a null nextDue on a completed task reads 已完成, never an invalid date', () => { /* Review Focus 5 */ })
test('cardLine: a failed run shows the reason on the card')
test('schedulerActionsEnabled is false when another instance schedules', () => { /* Review Focus 2 */ })
test('scheduleText in both locales')
test('tzLabel')
```

- [ ] **Step 2: 跑测试确认失败** — Run: `cd desktop && node --test tests/automationsView.test.ts` — Expected: FAIL
- [ ] **Step 3: 实现 `automationsView.ts`、文案、`TaskCard`、`AutomationsPage`**
- [ ] **Step 4: 跑测试确认通过** — Run: `cd desktop && pnpm exec tsc --noEmit && pnpm test && pnpm lint:tokens && pnpm lint:motion && python3 ../scripts/check_i18n.py` — Expected: 全绿
- [ ] **Step 5: Commit** — `git commit -m "feat(desktop): the automations page"`

---

### Task 4: 模板与新建

**Files:**
- Create: `desktop/src/ui/automations/templates.ts`、`desktop/src/ui/automations/TaskDetailPage.tsx`（新建与编辑共用）、`TaskDetailPage.module.css`
- Modify: `desktop/src/ui/automations/AutomationsPage.tsx`（模板卡片与「创建任务」接到详情页；页面内用一个本地路由 `detail: string | 'new' | null`，不引入路由库）、`desktop/src/i18n/messages-automations.ts`
- Test: `desktop/tests/automationTemplates.test.ts`

**Interfaces:**
- Produces（`templates.ts`）: `export interface AutomationTemplate { id: string; title: { zh: string; en: string }; prompt: { zh: string; en: string }; schedule: Record<string, unknown>; permission: 'auto' | 'read-only' }`；`export const AUTOMATION_TEMPLATES: AutomationTemplate[]`，顺序与默认权限：`standup`（晨会动态，完全访问，`daily 09:00`）、`risk-scan`（风险扫描，**只读**，`weekly mon-fri@09:00`）、`deps`（依赖体检，**只读**，`weekly mon@09:00`）、`uncommitted`（未提交变更提醒，完全访问，`daily 18:00`）。提示词是给 agent 的完整指令，说明要做什么、结论怎么写；语言跟随界面语言
- Produces（`TaskDetailPage.tsx`）: `export function TaskDetailPage(props: { taskId: string | null; templateId?: string; onBack(): void })`。此任务里的表单只有任务标题、指令、项目三项加上只读的时间表文本；Task 5 补全。保存 → `create` / `update` → 成功回到列表并滚动到那张卡片；失败留在页面并把原因写在表单上方

- [ ] **Step 1: 写失败的测试** `desktop/tests/automationTemplates.test.ts`

```ts
test('there are four templates with both locales and prompts')
test('the two analysis templates are read-only and the others are auto')
test('fromTemplate(template, locale, project) prefills a complete AutomationInput')
```

- [ ] **Step 2: 跑测试确认失败** — Run: `cd desktop && node --test tests/automationTemplates.test.ts` — Expected: FAIL
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试确认通过** — Run: `cd desktop && pnpm exec tsc --noEmit && pnpm test && pnpm lint:tokens` — Expected: 全绿
- [ ] **Step 5: Commit** — `git commit -m "feat(desktop): automation templates and the create flow"`

---

### Task 5: 详情页的设置

**Files:**
- Modify: `desktop/src/ui/automations/TaskDetailPage.tsx`
- Create: `desktop/src/ui/automations/ScheduleField.tsx`、`desktop/src/state/scheduleControl.ts`
- Modify: `desktop/src/i18n/messages-automations.ts`
- Test: `desktop/tests/scheduleControl.test.ts`

**Interfaces:**
- Consumes: `automations preview {schedule}` → `{ valid: boolean; problem: string | null; next: number[] }`（从现在起接下来的三个时间点）
- Produces（`scheduleControl.ts`，纯函数）:
  - `export type ControlKind = 'interval' | 'daily' | 'weekly' | 'monthly' | 'once' | 'cron'`
  - `export interface ScheduleControl { kind: ControlKind; every: string; unit: 'minute' | 'hour'; atMinute: string; at: string; days: number[]; day: string; on: string; expr: string }`（输入框里都是字符串，便于受控输入）
  - `export function emptyControl(): ScheduleControl`（`daily`，`09:00`）
  - `export function controlFromSchedule(schedule: Record<string, unknown>): ScheduleControl`
  - `export function scheduleFromControl(c: ScheduleControl): Record<string, unknown> | null`（`null` = 还没填完；不做语义校验，那在后端）
  - `export function weekdayLabel(day: number, locale): string`

设置页签的其余部分：状态行（「按计划运行」开关 + `taskStatus` 的状态词）、调度控件（跟着 `kind` 变，下方一行 `tzLabel` + `scheduleText` + 下次运行时间，预览结果 `valid === false` 时红字显示 `problem`）、指令、一行选择器（项目 = 已注册项目的 `basename`；权限 = 只读 / 完全访问，下方一句话说明这一档的边界；模型 = 「默认」+ 目录；思考强度 = 「跟随默认」+ `off / low / medium / high / max`）、可展开的「高级」（超时分钟、最多运行次数、保留次数）、页头的 `保存` / `立即运行` / `⋯`（暂停或恢复、复制任务、删除）。预览在输入停顿 300ms 后发一次。锚点：`data-field="schedule-kind"`、`data-field="permission"`、`data-detail-save`、`data-detail-run`、`data-detail-menu`。

- [ ] **Step 1: 写失败的测试** `desktop/tests/scheduleControl.test.ts`

```ts
test('controlFromSchedule and scheduleFromControl round-trip all six kinds')
test('scheduleFromControl returns null until the required fields are filled')
test('weekdayLabel')
```

- [ ] **Step 2: 跑测试确认失败** — Run: `cd desktop && node --test tests/scheduleControl.test.ts` — Expected: FAIL
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试确认通过** — Run: `cd desktop && pnpm exec tsc --noEmit && pnpm test && pnpm lint:tokens` — Expected: 全绿
- [ ] **Step 5: Commit** — `git commit -m "feat(desktop): the task settings form"`

---

### Task 6: 详情页的历史

**Files:**
- Create: `desktop/src/ui/automations/RunHistory.tsx`
- Modify: `desktop/src/ui/automations/TaskDetailPage.tsx`
- Modify: `desktop/src/i18n/messages-automations.ts`
- Test: `desktop/tests/automationHistory.test.ts`

**Interfaces:**
- Consumes: `loadRuns(taskId)`、`openAutomationRun(project, session)`、`stop(id)`
- Produces: `export function historyRows(runs: AutomationRunView[], live: AutomationRunView | null, locale, now): HistoryRow[]`（第一行固定是进行中的那一轮；其余按 `startedAt` 从新到旧；`trigger` 显示为 计划 / 补跑 / 手动，`status` 显示为 完成 / 失败 / 已停止 / 超时 / 已中断）；每一行有 `查看`，进行中的那一行另有 `停止`。锚点：`data-history-row="<runId>"`、`data-run-view`、`data-run-stop`

- [ ] **Step 1: 写失败的测试** `desktop/tests/automationHistory.test.ts`

```ts
test('the live run is always first and the rest are newest first')
test('trigger and status words in both locales')
```

- [ ] **Step 2: 跑测试确认失败** — Run: `cd desktop && node --test tests/automationHistory.test.ts` — Expected: FAIL
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试确认通过** — Run: `cd desktop && pnpm exec tsc --noEmit && pnpm test` — Expected: 全绿
- [ ] **Step 5: Commit** — `git commit -m "feat(desktop): the task run history"`

---

### Task 7: 运行状态条、来源标签、完成提示

**Files:**
- Create: `desktop/src/ui/automations/AutomationRunBar.tsx`
- Modify: `desktop/src/ui/composer/InputBar.tsx`（当前会话上有运行在跑时，用 `AutomationRunBar` 代替发送按钮，输入框禁用）、`desktop/src/ui/ConversationTopbar.tsx`（当前会话的 `origin === 'automation'` 时显示来源标签）、`desktop/src/ui/automations/AutomationsPage.tsx` 与 `TaskDetailPage.tsx`（渲染 `notice`）
- Test: `desktop/tests/automationRunBar.test.ts`

**Interfaces:**
- Consumes: `inFlightSessions`、`stop(id)`、`goAutomations`
- Produces: `export function runBarState(tasks, currentPath: string, now: number): { title: string; runNumber: number; elapsedS: number } | null`。状态条文案：「自动化任务运行中 · 第 N 次 · 已运行 X」+ `停止`（锚点 `data-automation-run-bar`、`data-automation-stop`）。来源标签：「来自自动化任务「…」· 第 N 次」，点击进入该任务的详情页。`run_finished` 的提示在两个自动化页面上渲染成一条可关的条：「<标题> 已完成 · 查看」或「运行失败 · 查看」

- [ ] **Step 1: 写失败的测试** `desktop/tests/automationRunBar.test.ts`

```ts
test('runBarState is null unless the open session has a live run')
test('runBarState reports the elapsed seconds from startedAt')
```

- [ ] **Step 2: 跑测试确认失败** — Run: `cd desktop && node --test tests/automationRunBar.test.ts` — Expected: FAIL
- [ ] **Step 3: 实现**
- [ ] **Step 4: 跑测试确认通过** — Run: `cd desktop && pnpm exec tsc --noEmit && pnpm test && pnpm lint:tokens && pnpm lint:motion` — Expected: 全绿
- [ ] **Step 5: Commit** — `git commit -m "feat(desktop): the live run bar and the session's origin chip"`

---

### Task 8: 开发桥的 mock、e2e、门禁

**Files:**
- Create: `desktop/src/dev/bridge-automations.ts`、`desktop/e2e/automations.spec.ts`
- Modify: `desktop/src/dev/bridge.ts`（`BridgeState extends AutomationMockState`、一个 `import`、`switch` 里一个 `case 'automations': return handleAutomations(state, payload)`）
- Modify: `desktop/e2e/harness.ts`（若需要，导出 mock 的类型）

**Interfaces:**
- Produces（`bridge-automations.ts`）:
  - `export interface AutomationMockState { automations?: { tasks: AutomationTaskView[]; runs: Record<string, AutomationRunView[]>; schedulerActive?: boolean; refuse?: string } }`
  - `export function handleAutomations(state: AutomationMockState, payload: Record<string, unknown>): unknown`：按后端的语义实现每个 op（`refuse` 非空时每个写操作返回那个错误；`run_now` 把任务的 `current` 置为一个运行中的行；`stop` 置为 `stopped`；`preview` 对合法的时间表返回三个假的时间点）

`e2e/automations.spec.ts` 覆盖的场景（都用 `boot(page, initialState({ automations: {...} }))`，用 `page.evaluate` 读 `state.calls` 断言发出去的帧，用 `emitEvent` 模拟推送）：

```ts
test('the sidebar row opens the page and lists the cards')
test('every button answers at once')            // 逐个：筛选、搜索、刷新、暂停/恢复、立即运行、删除的两次点击、唤醒开关 —— 点下去界面同步就变
test('a refused action shows its reason on the page')
test('a template prefills the create form and saving adds the card')
test('the settings form saves and an invalid schedule is shown in red')
test('viewing a live run opens its session through project switch')
test('the run bar replaces the composer until the run finishes')   // Review Focus 3；结束后输入框回来
test('a finished run leaves a notice and a history row')
test('automation sessions are absent from the sidebar')
test('pause, resume and delete keep working after a push event')   // Review Focus 1
test('an inactive scheduler disables run and stop and says why')   // Review Focus 2
```

- [ ] **Step 1: 写 `bridge-automations.ts` 并接进 `bridge.ts`** — Run: `cd desktop && pnpm exec tsc --noEmit` — Expected: 无类型错误；`python3 ../scripts/check_architecture.py` 显示 `bridge.ts` 不超过 1040 行
- [ ] **Step 2: 写 `e2e/automations.spec.ts`，跑起来确认能失败** — Run: `cd desktop && pnpm e2e automations.spec.ts` — Expected: 在 mock 还不完整时至少有用例失败
- [ ] **Step 3: 把 mock 补完整，直到 e2e 全绿** — Run: `cd desktop && pnpm e2e` — Expected: 全部通过（包括已有的 spec，没有回归）
- [ ] **Step 4: 全量门禁** — Run: `cd desktop && pnpm exec tsc --noEmit && pnpm test && pnpm lint:tokens && pnpm lint:motion && python3 ../scripts/check_i18n.py && python3 ../scripts/check_architecture.py` — Expected: 全绿
- [ ] **Step 5: Commit** — `git commit -m "test(desktop): automations through the scripted bridge"`

---

## Self-Review 记录

- **规格覆盖**：§7.6 的导航与"运行中不回放设置" Task 2、7；会话归属（侧栏不列）Task 2；§7.7 的推送帧 Task 1、2；§7.8 的侧栏入口、任务页、卡片、筛选、唤醒横幅、空态 Task 3，模板与新建 Task 4，详情页设置 Task 5，历史 Task 6，运行会话的状态条与来源标签 Task 7；§7.9 的开关 Task 3。
- **验收项**（spec §11）：20 → Task 2；21 → Task 2、7；22 → Task 1、3、8；23 → Task 1、2；24 → Task 2；25 → Task 8；26 → Task 8。
- **手工验收**（自动化测试覆盖不到，交给人做）：三档宽度下卡片网格无横向滚动；在真实桌面端里建一个每 5 分钟的任务，看一轮运行的逐字流式；退出再打开 Zen，确认错过的那一轮补跑。
