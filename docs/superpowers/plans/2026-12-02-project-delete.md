# 项目删除 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让侧栏和设置里的每一个项目都能被真正删除：关闭它的运行槽位、把它的会话移到 `.trash`、从项目列表移除，且从不触碰工作目录。

**Architecture:** 服务端新增一个 host 级 `project delete` sub-op（新 mixin `ProjectOps` + app 层文件工具），客户端新增 `deleteProject` action 统一两个入口；侧栏项目头加 `⋯` 菜单，设置行把"移除"换成"删除项目"，两者共用同一套两步确认与 i18n 文案。协议与 `wire.gen.ts` 由注册表重新生成。

**Tech Stack:** Python 3.11+（asyncio / pytest）、Tauri v2 + React 18 + TypeScript + zustand、Playwright、node:test。

**Spec:** `docs/superpowers/specs/2026-12-02-project-delete-design.md`

## Global Constraints

- `zenagent/project.py` 只依赖标准库；任何 `zenagent.agent.*` 的导入放在 app 层。
- `zenagent/cli/rpc/host.py` 必须留在 800 行预算内（`scripts/check_architecture.py`，allowlist 只许减）。
- 新 Python 模块必须 mypy 零错误；**不得**把模块加进 `pyproject.toml` 的 mypy override 列表。
- `desktop/src/rpc/wire.gen.ts` 是生成物：先改 `zenagent/cli/rpc/protocol/`，再跑 `uv run python scripts/gen_rpc_ts.py`，绝不手改。
- 所有 UI 文案必须同时有中文和英文（`messages.ts` / `messages-settings.ts`）；`i18nKeys.test.ts` 会拦缺失项。
- 删除只动 `~/.zenagent/projects/<key>/sessions/` 下的 transcript：移到 `.trash/`，**永不 unlink**；工作目录里的任何文件都不动。
- 提交信息沿用仓库风格：`feat(rpc): …` / `feat(desktop): …`。

## Review Focus

1. **项目里有正在跑的任务**：删除必须被拒绝（`project_running`），不能杀运行中的会话或丢队列。
2. **删的是当前打开的项目**：必须先切到别的项目再删；切换失败就中止，绝不留下一个指向已关闭槽位的外壳。
3. **只有已归档会话的项目**：行仍存在；删除必须把归档的 transcript 也移走，行才消失。
4. **已登记但既无会话也无槽位的项目**：没有 resident slot 也要能删。
5. **路径写法不一致**（`/var` vs `/private/var`、仓库子目录登记）：以 canonical root 为准，回传给客户端清登记；同前缀的兄弟项目 `/w/p2` 不能被误删。

---

### Task 1: 把一个项目的会话移进 `.trash`

**Files:**
- Create: `zenagent/app/projects.py`
- Test: `tests/test_app_projects.py`

**Interfaces:**
- Produces: `trash_project_sessions(root: str | Path) -> int` — 移走 `sessions/*.jsonl`（含归档）与对应子代理任务目录，返回移走的 transcript 数。

- [ ] **Step 1: 写失败测试**

```python
"""Project-level state housekeeping: deleting a project moves its transcripts
to the project's own trash and never touches the folder on disk."""

from zenagent import project
from zenagent.app.projects import trash_project_sessions


def _seed(root):
    (root / ".git").mkdir(parents=True)
    sessions = project.project_sessions_dir(root=root)
    sessions.mkdir(parents=True)
    return sessions


def test_moves_transcripts_and_their_task_dirs_into_the_project_trash(tmp_path):
    root = tmp_path / "repo"
    sessions = _seed(root)
    first = sessions / "20260101-000000.jsonl"
    first.write_text('{"type": "meta"}\n')
    tasks = sessions / "tasks" / first.stem
    tasks.mkdir(parents=True)
    (tasks / "call-1.jsonl").write_text("{}\n")
    archived = sessions / "20260102-000000.jsonl"
    archived.write_text("{}\n")

    assert trash_project_sessions(root) == 2

    trash = sessions / ".trash"
    assert (trash / first.name).is_file()
    assert (trash / archived.name).is_file()
    assert (trash / f"{first.stem}.tasks" / "call-1.jsonl").is_file()
    assert not first.exists() and not archived.exists()


def test_a_missing_sessions_dir_is_a_no_op(tmp_path):
    root = tmp_path / "never-opened"
    (root).mkdir()
    assert trash_project_sessions(root) == 0


def test_an_existing_trash_name_is_kept_apart(tmp_path):
    root = tmp_path / "repo"
    sessions = _seed(root)
    (sessions / ".trash").mkdir()
    (sessions / ".trash" / "20260101-000000.jsonl").write_text("older\n")
    (sessions / "20260101-000000.jsonl").write_text("newer\n")

    assert trash_project_sessions(root) == 1

    assert (sessions / ".trash" / "20260101-000000.jsonl").read_text() == "older\n"
    assert len(list((sessions / ".trash").glob("20260101-000000*.jsonl"))) == 2
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest tests/test_app_projects.py -v`
Expected: FAIL — `ModuleNotFoundError: zenagent.app.projects`

- [ ] **Step 3: 实现 `zenagent/app/projects.py`**

导入 `time`、`Path`、`zenagent.agent.subagents.trash_task_dir`、`zenagent.project.project_sessions_dir`。
遍历 `sorted(directory.glob("*.jsonl"))`，逐个 `replace` 到 `.trash/<name>`；目标已存在时改用
`<stem>-<strftime('%H%M%S')>.jsonl`（与 `SessionsStore.delete` 同一策略）；随后调用
`trash_task_dir(path, trash)`。`OSError` 只跳过该文件、不中断。返回成功移动数。

- [ ] **Step 4: 跑测试确认通过**

Run: `uv run pytest tests/test_app_projects.py -v`
Expected: PASS（3 passed）

- [ ] **Step 5: 提交**

```bash
git add zenagent/app/projects.py tests/test_app_projects.py
git commit -m "feat(app): trash a project's sessions without touching its folder"
```

---

### Task 2: host `project delete`

**Files:**
- Create: `zenagent/cli/rpc/ops_project.py`
- Modify: `zenagent/cli/rpc/host.py`（import、基类、`_project` dispatch）
- Modify: `zenagent/cli/rpc/protocol/_host.py`
- Modify: `desktop/src/rpc/wire.gen.ts`（生成）
- Test: `tests/test_rpc_host.py`

**Interfaces:**
- Consumes: `trash_project_sessions(root)`（Task 1）
- Produces: `ProjectOps._project_delete(self, request, request_id) -> None`；请求 `{"type":"project","op":"delete","root":str}`；应答 `{root: str, sessions: int, closed: bool, active: str, resident: list}`；错误码 `project_running`。

- [ ] **Step 1: 写失败测试**

在 `tests/test_rpc_host.py` 末尾追加（复用文件现有的 `call` / `host_env`）：

```python
async def test_project_delete_closes_the_slot_and_trashes_its_sessions(host_env):
    host = host_env.build()
    await call(
        host,
        host_env.writes,
        {"type": "project", "op": "open", "root": str(host_env.beta), "id": "b"},
    )
    sessions = project.project_sessions_dir(root=host_env.beta)
    sessions.mkdir(parents=True)
    (sessions / "20260101-000000.jsonl").write_text("{}\n")

    frame = await call(
        host,
        host_env.writes,
        {"type": "project", "op": "delete", "root": str(host_env.beta), "id": "d"},
    )

    assert frame["ok"] is True
    assert frame["sessions"] == 1
    assert frame["root"] == str(host_env.beta.resolve())
    assert project_key(host_env.beta) not in host._slots
    assert (sessions / ".trash" / "20260101-000000.jsonl").is_file()


async def test_project_delete_refuses_a_project_that_is_running(host_env):
    host = host_env.build()
    await call(
        host,
        host_env.writes,
        {"type": "project", "op": "open", "root": str(host_env.beta), "id": "b"},
    )
    host._slots[project_key(host_env.beta)].chat.busy = True

    frame = await call(
        host,
        host_env.writes,
        {"type": "project", "op": "delete", "root": str(host_env.beta), "id": "d"},
    )

    assert frame["code"] == "project_running"
    assert project_key(host_env.beta) in host._slots


async def test_project_delete_works_for_a_project_with_no_slot(host_env):
    host = host_env.build()
    sessions = project.project_sessions_dir(root=host_env.gamma)
    sessions.mkdir(parents=True)
    (sessions / "20260101-000000.jsonl").write_text("{}\n")

    frame = await call(
        host,
        host_env.writes,
        {"type": "project", "op": "delete", "root": str(host_env.gamma), "id": "d"},
    )

    assert frame["ok"] is True
    assert frame["sessions"] == 1
    assert frame["closed"] is False


async def test_project_delete_needs_a_root(host_env):
    host = host_env.build()
    frame = await call(host, host_env.writes, {"type": "project", "op": "delete", "id": "d"})
    assert frame["code"] == "project_invalid"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest tests/test_rpc_host.py -k project_delete -v`
Expected: FAIL — 4 个用例都收到 `unknown project op: delete`

- [ ] **Step 3: 创建 `zenagent/cli/rpc/ops_project.py`**

```python
"""Project-level host ops: closing a project and deleting its local history."""

from __future__ import annotations

from typing import TYPE_CHECKING

from zenagent.app.projects import trash_project_sessions
from zenagent.cli.rpc.errors import Refusal
from zenagent.project import find_project_root, project_key

if TYPE_CHECKING:
    from zenagent.cli.rpc.host import RpcHost


class ProjectOps:
    """Mixin of :class:`RpcHost`; `self` is the host, never a slot."""

    async def _project_delete(self: RpcHost, request: dict, request_id) -> None:
        ...
```

`_project_delete` 的实现顺序：`root` 非空否则 `Refusal("delete needs root")`；
`canonical = find_project_root(root).resolve()`（子目录登记与 `/var` 符号链接都在这里归一）；
`key = project_key(canonical)`；`targets = [slot for slot in self._slots.values() if slot.project_key ==
key]`；任一 `slot.pinned` → `Refusal("project is running", code="project_running")`；逐个
`await self._drop(slot.key)`；`sessions = trash_project_sessions(canonical)`（**用 canonical，不能用
原始 root**，否则子目录登记会算出另一个 key、什么都删不到却关掉了父项目的槽位）；发送
`{"type":"result","id":request_id,"ok":True,"root":str(canonical),"sessions":sessions,
"closed":bool(targets),"active":self._active.server.project if self._active else "",
"resident":self.resident}`。

- [ ] **Step 4: 接进 `host.py`**

`from zenagent.cli.rpc.ops_project import ProjectOps`；`class RpcHost(ProjectOps, HostSessionOps, RunsOps,
AutomationsOps)`；`_project` 中 `if op == "open" or op == "switch"` 之前加：

```python
            if op == "delete":
                await self._project_delete(request, request_id)
                return
```

- [ ] **Step 5: 跑测试确认通过**

Run: `uv run pytest tests/test_rpc_host.py -k project_delete -v`
Expected: PASS（4 passed）

- [ ] **Step 6: 补协议并重新生成 wire**

`protocol/_host.py`：新增

```python
class HostProjectRootRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"root": Field(STRING, required=True)}
```

把 `"close"` 的请求从 `HostProjectField` 换成 `HostProjectRootRequest`，并把 close/delete 的应答补齐
`root`/`closed`/`active`；新增 `"delete"` sub-op，应答字段
`root: STRING, sessions: INT, closed: BOOL, active: STRING, resident: list_of(record(ANY))`。
`close` 的 handler 同步补上 `"root": str(find_project_root(root).resolve())`。

- [ ] **Step 7: 重新生成并校验**

Run: `uv run python scripts/gen_rpc_ts.py && uv run python scripts/gen_rpc_ts.py --check`
Expected: 写出 `wire.gen.ts`，随后 `wire.gen.ts is fresh`

- [ ] **Step 8: 跑整组 host 测试并提交**

Run: `uv run pytest tests/test_rpc_host.py tests/test_project_rpc.py -q`
Expected: PASS

```bash
git add zenagent/cli/rpc/ops_project.py zenagent/cli/rpc/host.py \
  zenagent/cli/rpc/protocol/_host.py desktop/src/rpc/wire.gen.ts tests/test_rpc_host.py
git commit -m "feat(rpc): a project delete op that closes slots and trashes history"
```

---

### Task 3: 客户端 `deleteProject` 与项目 root

**Files:**
- Create: `desktop/src/state/projectOpsSlice.ts`
- Create: `desktop/tests/projectOps.test.ts`
- Modify: `desktop/src/state/appTypes.ts`、`desktop/src/state/appStore.ts`
- Modify: `desktop/src/state/sessionGroups.ts`
- Modify: `desktop/tests/sessionGroups.test.ts`

**Interfaces:**
- Produces: `deleteProject(path: string, root: string): Promise<boolean>`（true = 已删除）
- Produces: `projectEntriesToForget(entries: {path: string}[], path: string, root: string): string[]`
- Produces: `nextProjectTarget(entries: {path: string}[], path: string, root: string): string | null`
- Produces: `SidebarProjectGroup.root: string`（组内第一条会话的 `project_path`；无会话时等于 `entry.path`）

- [ ] **Step 1: 加共享 i18n（两个入口都依赖）**

`desktop/src/i18n/messages.ts`（zh/en 各一条）：`project.delete`（删除项目 / Delete project）、
`project.deleteArmed`（确认删除项目 / Confirm delete）、`project.deleteHint`（该项目的会话将移到
回收站 / The project's sessions move to the trash）、`project.deleteBlocked`（无法删除：切换项目失败，
请先切到其他项目 / Cannot delete: switching projects failed — switch to another project first）、
`rpc.error.projectRunning`（项目里还有正在进行的任务，先停止再删除 / The project is still running
something: stop it before deleting）。`desktop/src/i18n/errors.ts` 加
`'project_running': 'rpc.error.projectRunning'` 到错误码表。

- [ ] **Step 2: 写失败测试**

`desktop/tests/projectOps.test.ts`：

```ts
import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  nextProjectTarget,
  projectEntriesToForget,
} from '../src/state/projectOpsSlice.ts'

test('forgetting a project drops its entry, the root and sub-registrations', () => {
  const entries = [{ path: '/w/p' }, { path: '/w/p/src' }, { path: '/w/q' }]
  assert.deepEqual(projectEntriesToForget(entries, '/w/p/src', '/w/p'), ['/w/p', '/w/p/src'])
})
test('a sibling sharing a prefix is kept', () => {
  assert.deepEqual(projectEntriesToForget([{ path: '/w/p2' }], '/w/p', '/w/p'), [])
})
test('the switch target is the first rail entry that is not this project', () => {
  const entries = [{ path: '/w/p' }, { path: '/w/p/src' }, { path: '/w/q' }]
  assert.equal(nextProjectTarget(entries, '/w/p/src', '/w/p'), '/w/q')
  assert.equal(nextProjectTarget([{ path: '/w/p' }], '/w/p', '/w/p'), null)
})
```

`desktop/tests/sessionGroups.test.ts`：给 5 处 `deepEqual` 的期望对象补 `root`——
`beta` 组（无 project_path）`root: ''`、`alpha` 空登记组 `root: '/w/alpha'`、有 project_path 的组
`root` 等于该 `project_path`、`'/w/old'` 那条 `root: '/w/old'` 且 `path: '/w/beta'`。再追加一条：

```ts
test('a registered parent path keeps the session-derived root for deletion', () => {
  const sessions = [make('/s/b.jsonl', 1, { project: 'beta', project_path: '/w/repo' })]
  const [group] = mergeProjects(sessionSections(sessions, '').projects, [
    { path: '/w/repo/pkg', name: 'beta', at: 1 },
  ], '')
  assert.equal(group?.path, '/w/repo/pkg')
  assert.equal(group?.root, '/w/repo')
})
```

- [ ] **Step 3: 跑测试确认失败**

Run（在 `desktop/`）: `node --test tests/projectOps.test.ts tests/sessionGroups.test.ts`
Expected: FAIL — `projectEntriesToForget` 不存在 / `root` 缺失

- [ ] **Step 4: 实现 slice 与 grouping**

`projectOpsSlice.ts`：

```ts
import type { StateCreator } from 'zustand'
import { translate } from '../i18n/messages.ts'
import type { AppState } from './appTypes.ts'
import { showFrameError } from './frameRouter.ts'
import { defaultProjectCwd } from './lastCwd.ts'
import {
  useNoticeStore, useProjectStore, useSettingsStore,
} from './stores.ts'

type ProjectOpsSlice = Pick<AppState, 'deleteProject'>

export function projectEntriesToForget(
  entries: { path: string }[], path: string, root: string,
): string[] { ... }

export const projectOpsSlice: StateCreator<AppState, [], [], ProjectOpsSlice> = (_set, get) => ({
  async deleteProject(path, root) { ... },
})
```

`nextProjectTarget` 就是"第一个 `path` 不等于 `path`/`root`、且不以 `${root}/` 开头的条目"，没有返回
`null`；`projectEntriesToForget` 返回同样的匹配集合（供逐条 `removeProject`）。

`deleteProject` 步骤：`current = get().project`；若 `current === root`，`next =
nextProjectTarget(useProjectStore.getState().projects, path, root)`，没有就
`await defaultProjectCwd()`；目标为空 → notice `project.deleteBlocked`、返回 false；
`await get().openProject(target, null)`；`get().project` 仍是 `current` → 同样报错返回 false；
`client().send({type:'project', op:'delete', root})`；非成功 → `showFrameError(frame)`、false；
成功 → 对 `projectEntriesToForget(...)` 逐个 `removeProject`，再
`await Promise.all([get().refreshSessions(), get().refreshArchivedSessions()])`，返回 true。

`sessionGroups.ts`：`SidebarProjectGroup` 加 `root: string`；`mergeProjects` 在 map 里取
`group.sessions.find((s) => (s.project_path ?? '') !== '')?.project_path ?? ''` 作为 root；登记条目
无会话时 `root: entry.path`；登记命中已有组时覆盖 `path`，且**仅当 `existing.root === ''` 时**才用
`entry.path` 补 root。

`appTypes.ts` 加 `deleteProject(path: string, root: string): Promise<boolean>`；
`appStore.ts` 组装 `...projectOpsSlice(...a)`。

- [ ] **Step 5: 跑测试与类型检查**

Run（在 `desktop/`）: `node --test tests/projectOps.test.ts tests/sessionGroups.test.ts && npx tsc --noEmit`
Expected: PASS，无类型错误（`i18nKeys.test.ts` 也必须在 `pnpm test` 里通过）

- [ ] **Step 6: 提交**

```bash
git add desktop/src/state/projectOpsSlice.ts desktop/src/state/appTypes.ts \
  desktop/src/state/appStore.ts desktop/src/state/sessionGroups.ts \
  desktop/src/i18n/messages.ts desktop/src/i18n/errors.ts \
  desktop/tests/projectOps.test.ts desktop/tests/sessionGroups.test.ts
git commit -m "feat(desktop): a deleteProject action both surfaces share"
```

---

### Task 4: 侧栏项目菜单（并让假后端支持删除）

**Files:**
- Modify: `desktop/src/ui/SidebarCoding.tsx`
- Modify: `desktop/src/ui/Sidebar.module.css`
- Modify: `desktop/src/dev/bridgeProject.ts`、`desktop/src/dev/bridgeSession.ts`、`desktop/src/dev/bridgeTypes.ts`
- Modify: `desktop/e2e/layout.spec.ts`

**Interfaces:**
- Consumes: `deleteProject(path, root)`（Task 3）、`SidebarProjectGroup.root`（Task 3）
- Produces: 项目头 `[data-project-menu]`；菜单项 `[data-project-delete]` / `[data-project-delete-confirm]`

- [ ] **Step 1: 写失败的 e2e**

`layout.spec.ts` 改写现有用例的删除段（`data-remove-project` 将消失）：

```ts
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
```

再追加：

```ts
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
    localStorage.setItem('zen.projects', JSON.stringify([
      { path: '/work/p', name: 'p', at: 1 }, { path: '/work/q', name: 'q', at: 1 },
    ]))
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
    localStorage.setItem('zen.projects', JSON.stringify([
      { path: '/work/p', name: 'p', at: 1 }, { path: '/work/q', name: 'q', at: 1 },
    ]))
  })
  await boot(page, initialState({ running: false, switchError: '切换失败' }))
  const group = page.locator('[data-sidebar-project-group="p"]')
  await group.locator('[data-project-menu]').click()
  await page.getByRole('menuitem', { name: '删除项目' }).click()
  await page.locator('[data-project-delete-confirm]').click()
  const ops = await page.evaluate(() => window.__ZEN_E2E__.projectOps ?? [])
  assert.equal(ops.some((entry) => entry.op === 'delete'), false)
  await expect(page.getByText('无法删除：切换项目失败，请先切到其他项目')).toBeVisible()
})
```

Run（在 `desktop/`）: `pnpm exec playwright test e2e/layout.spec.ts -g "rail|delete|switches away|failed switch"`  
Expected: FAIL — 找不到 `[data-project-menu]`

- [ ] **Step 2: 假后端支持 delete**

`bridgeTypes.ts` 加 `deletedProjects?: string[]` 与 `switchError?: string`；`bridgeProject.ts`：

- `open`/`switch` 分支开头：`state.switchError !== undefined` 时返回
  `{type:'error', id: payload.id, message: state.switchError, code:'project_failed'}`（在记录
  `projectOps` 之前）。
- `payload.op === 'delete'`：把 root 追加进 `state.deletedProjects`，`ctx.slotSessions.delete(root)`，
  `state.projectOps` 追加 `{op:'delete', root}`，返回 `{type:'result', id, ok:true, root, sessions:1,
  closed:true, active: state.activeRoot ?? '', resident:[...ctx.slotSessions.keys()]}`。

`bridgeSession.ts` 的 `mockSessions` 在返回前过滤掉 `project_path` 落在 `state.deletedProjects` 的行。

- [ ] **Step 3: 侧栏菜单**

`SidebarCoding.tsx`：

- 去掉只对已登记项目渲染的 `X` 与 `registeredProjects`。
- 项目头 `+` 旁加 `⋯` 按钮（`className={css.projectAction}`、`data-project-menu`、`MoreIcon size={12}`），
  仍以 `group.path !== null` 为门槛（没有 root 的 legacy 分组没有项目可删）。
- 删除用 `group.root !== '' ? group.root : group.path`；`newSessionIn` 仍用 `group.path`。
- 新状态 `projectMenu: { path, root, name, left, top } | null` 与 `armedProject: string | null`；
  `openProjectMenu` 先 `closeMenu()`（会话菜单）。菜单用 `createPortal` + `css.menu`，含
  "新建会话"（调 `newSessionIn(path)`）、"删除项目"；点击后第一态换成
  `[data-project-delete-confirm]` 并显示 `css.menuHint` 文案，再点才执行
  `void deleteProject(menu.path, menu.root)`。`useDismiss` 关掉菜单与 armed 状态。
- 删除入口始终可用（不再要求登记）。

`Sidebar.module.css` 加 `.menuHint`（12px、muted、`padding: 6px 10px`、`max-width: 220px`）。

- [ ] **Step 4: 跑 e2e 与样式守卫**

Run（在 `desktop/`）: `pnpm exec playwright test e2e/layout.spec.ts && pnpm lint && pnpm lint:tokens && pnpm lint:refs`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add desktop/src/ui/SidebarCoding.tsx desktop/src/ui/Sidebar.module.css \
  desktop/src/dev/bridgeProject.ts desktop/src/dev/bridgeSession.ts \
  desktop/src/dev/bridgeTypes.ts desktop/e2e/layout.spec.ts
git commit -m "feat(desktop): delete a project from the sidebar rail"
```

---

### Task 5: 设置 → 项目 的删除

**Files:**
- Modify: `desktop/src/ui/pages/ProjectSettings.tsx`
- Modify: `desktop/src/i18n/messages-settings.ts`
- Modify: `desktop/e2e/settings.spec.ts`

**Interfaces:**
- Consumes: `deleteProject(path, root)`（Task 3）
- Produces: 每行 `[data-project-delete]` 按钮与 `[data-project-delete-confirm]` 确认块

- [ ] **Step 1: 写失败的 e2e（两个旧用例按新行为反转）**

`settings.spec.ts`：

- `'project settings lists folders, opens one and forgets another'` 改名为
  `'project settings deletes a project and keeps the folder'`：把最后的"移除→确认移除→来自会话→无按钮"
  换成一行的 `删除项目` → 确认块含 `把 2 个会话移到回收站` → 点"删除" → `await
  expect(page.locator('[data-project="/work/p"]')).toHaveCount(0)`，并断言最后一次
  `projectOps` 是 `{op:'delete', root:'/work/p'}`。
- `'project settings lists projects seen in sessions'`：把 `getByRole('button', {name:'移除'})`
  的 `toHaveCount(0)` 改成 `toBeEnabled()`，并断言确认块出现。
- 追加 `'deleting the open project switches before deleting'`：初始化 `zen.last.cwd=/work/p`，
  在设置页删除 `/work/p`，断言 `projectOps` 末尾两条是 `switch /work/q` 和 `delete /work/p`。

Run（在 `desktop/`）: `pnpm exec playwright test e2e/settings.spec.ts -g "project"`  
Expected: FAIL — 没有"删除项目"按钮

- [ ] **Step 2: 加设置页专用 i18n**（共享的 `project.delete*` 与 `rpc.error.projectRunning` 已在 Task 3 加好）

`messages-settings.ts`（zh/en 各一条）：
`'settings.projectDeleteConfirm': '删除 {name}？把 {count} 个会话移到回收站；{path} 里的文件不受影响。' /
'Delete {name}? {count} sessions move to the trash; files in {path} are untouched.'`、
`'settings.projectDeleteFailed': '删除失败' / 'Delete failed'`（行内兜底，服务端原因由 notice 显示）；
删掉不再使用的 `settings.projectRemoveArmed`。

- [ ] **Step 3: 改 `ProjectSettings.tsx`**

- 取 `const deleteProject = useAppStore((state) => state.deleteProject)`。
- 删除按钮对**所有行**渲染（不再 `registered ?`），`data-project-delete`，
  点击 `setArmed(true)`。
- `armed` 时渲染确认块 `data-project-delete-confirm`：
  `t('settings.projectDeleteConfirm', { name, count: stat.sessions + archived.length, path })` +
  "取消"/"删除"两个按钮；"删除"执行
  `const ok = await deleteProject(path, root); if (!ok) setError(t('settings.projectDeleteFailed'))`。
- 删掉旧的 `removeProject` 引用与 `settings.projectRemoveArmed` 用法。

- [ ] **Step 4: 跑 e2e 与单测**

Run（在 `desktop/`）: `pnpm exec playwright test e2e/settings.spec.ts && pnpm test && pnpm lint`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add desktop/src/ui/pages/ProjectSettings.tsx desktop/src/i18n/messages-settings.ts \
  desktop/e2e/settings.spec.ts
git commit -m "feat(desktop): delete a project from project settings"
```

---

### Task 6: CHANGELOG 与全量门禁

**Files:**
- Modify: `CHANGELOG.md`（`## Unreleased` 下新增 `### Fixed`）

- [ ] **Step 1: CHANGELOG**

在 Unreleased 的 `### Added` 段之后加：

```markdown
### Fixed

- **Every project in the desktop rail can now be deleted, and deleting one
  means it.** The sidebar's project header gained a menu (new session / delete
  project) and Settings → Projects lists Delete on every row, not only rows
  with a manual registration. Delete closes the project's resident runtimes,
  moves its transcripts (archived ones included) to the project's
  `sessions/.trash/`, and drops it from the list; files in the project folder
  are never touched, and a project with a live run refuses with "still
  running". Deleting the open project switches to the next one first. This
  fixes the leftover test project that stayed visible because a resident slot
  still held its unsaved session while both UIs hid their remove button.
```

- [ ] **Step 2: 全量门禁**

Run: `bash scripts/check.sh`
Expected: ruff / mypy / architecture / wire freshness / worktree hygiene / pytest 全绿

Run（在 `desktop/`）: `pnpm test && pnpm lint && pnpm lint:tokens && pnpm lint:motion && pnpm lint:radius && pnpm lint:refs && pnpm lint:scales && pnpm build && pnpm e2e`
Expected: 全绿

- [ ] **Step 3: 提交**

```bash
git add CHANGELOG.md
git commit -m "docs: note project deletion in the changelog"
```
