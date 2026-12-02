# 项目删除：一个动作，真正生效

日期：2026-12-02
状态：待批准
规模：小特性——桌面端两处 UI（侧栏项目菜单、设置项目行）+ 一个 host 投影 op + 一个 app 层
文件工具；协议新增一个 sub-op。**不动工作目录，不删 transcript 以外的东西。**

## 意图与为什么

用户报告：侧栏对 project 的操作不明确，想删一个 project 都做不到；设置 → 项目页删除也"失败"；
一个测试遗留的 `tmpa98r7vc6` 项目两处都删不掉，一直留在列表里。

目标：

- **任何出现在侧栏或设置里的项目都能被删除**，不管它来自登记还是会话。
- 删除后从两处彻底消失，不再靠"下次重启/等 LRU 淘汰"。
- 删除只清机器本地状态（`~/.zenagent/projects/<key>` 里的会话），**工作目录里的文件一个都不动**。
- 两个入口同一个动作、同一个名字、同一套确认文案。

非目标：不提供回收站浏览 UI（`.trash` 仍是磁盘上的恢复手段）；不删除工作目录；不做重命名/批量
操作；不修复"同名项目按名字分组合并"的既有缺陷（见风险）。

## 现状与根因（已在运行的 0.16.8 与当前 main 上核实）

"项目"不是一份实体数据，而是两个来源拼出来的视图：

1. `zen.projects`（localStorage 里的项目栏；`openProject` 成功时会自动 `addProject`）；
2. 会话行——**包括常驻运行槽里"未落盘新会话"的合成占位行**。

`tmpa98r7vc6` 的 `sessions/` 只剩 `.trash`（会话已删干净），但它仍出现在两处，原因是一个常驻槽位
还持有该项目的一个未保存 "New session"：

- `HostSessionOps._session_list` 会把**所有** resident slot 的 live session 合并进 `scope="all"`
  列表（`MAX_RESIDENT_SLOTS = 4`），这类行由 `SessionsStore._placeholder` 合成，`messages=0`、
  `updated_at=now`——就是截图里的 `New session · 0 messages · now`。
- 侧栏项目头只在 `registeredProjects.has(group.path)` 时渲染 `X`；设置行只在 `registered` 时渲染
  "移除"。登记一旦不存在，删除入口就消失——正好是最需要它的时候。
- `removeProject` 只删 localStorage 登记，**不关运行槽、不碰会话**。所以"移除"后行还在（改标
  "来自会话"），按钮却没了。

结论：删除必须成为一个服务端操作（关槽 + 移会话），而不是一次 localStorage 过滤。

## 对话里已经定下的事

| 决定 | 谁定的 |
| --- | --- |
| "删除项目" = 关闭该项目运行槽 + 会话移到 `sessions/.trash` + 从项目列表移除；目录文件不动 | 用户选 A |
| 侧栏与设置两处都要能删，且要有明确的操作入口 | 用户要求 |

## 设计

### 1. 服务端：`project delete`

新 sub-op，`root` 必填：

```json
{"type": "project", "op": "delete", "root": "/abs/project/root", "id": "…"}
```

行为：

1. `root` 非空，否则 `project_invalid`。
2. 该项目有 `pinned`（正在跑）的槽位 → 拒绝，新错误码 `project_running`：
   中文"项目里还有正在进行的任务，先停止再删除"，英文对应。
3. 关掉该项目全部槽位（复用 `_drop`；`_drop` 会把 active 移交给剩余 LRU 槽位）。
4. `trash_project_sessions(root)`：把 `sessions/*.jsonl`（含归档的）逐个移到 `sessions/.trash/`，
   重名加时间戳后缀；子代理任务目录用既有 `trash_task_dir` 一起移；返回移动数量。移不动的文件
   保留并计入失败之外——与 `SessionsStore.delete` 同一策略：永不 unlink。
5. 应答：`{root（canonical）, sessions, closed, active, resident}`。`root` 回传 canonical 路径，
   让客户端能一并清掉以 `/var` 形式登记的条目。

实现位置：

- `zenagent/cli/rpc/ops_project.py`（新 mixin `ProjectOps`）：`_project_delete`。放进新文件是因为
  `host.py` 在 800 行预算上只剩 24 行；`host.py` 只加继承、dispatch 和 import。
- `zenagent/app/projects.py`（新文件）：`trash_project_sessions(root) -> int`。app 层可以同时
  依赖 `zenagent.project` 和 `zenagent.agent.subagents`；`zenagent/project.py` 保持纯标准库。

协议：`protocol/_host.py` 增加 `delete` sub-op 与 `HostProjectDeleteRequest`（`root`）；顺带修正
`close` 的既有错误形状（protocol 写的是 `project` 字段，handler 读的是 `root`）并补齐应答字段。
`wire.gen.ts` 由 `scripts/gen_rpc_ts.py` 重新生成。

### 2. 客户端：`deleteProject(path, root)`

新 slice `desktop/src/state/projectOpsSlice.ts`（appStore 组装；不再往 `catalogSlice` 里塞项目操作）：

1. 若 `root` 是当前打开的项目：先切走。目标 = `zen.projects` 里第一个不等于本项目的登记；没有就
   `defaultProjectCwd()`（用户主目录）。切走失败 → 中止，显示错误，不删。
2. 发 `{type:'project', op:'delete', root}`；失败 → `showFrameError`，不改本地状态。
3. 成功：从 `zen.projects` 移除 `path`、应答里的 canonical `root`，以及所有 `root` 下的子路径登记；
   刷新会话与归档列表。
4. 若切走没有成功发生（极端：没有可用目标），删除后 `connect(undefined, home)` 重新落位。

### 3. 侧栏（`SidebarCoding.tsx`）

- 项目头 `+` 旁边加 `⋯` 菜单（hover 出现，portals 到 `css.menu`，与会话行菜单同一套交互与键盘
  导航）：**新建会话** / **删除项目**。
- "删除项目"两步确认：第一次点击变成"确认删除项目"，下方一行说明"该项目的会话将移到回收站"；
  第二次点击执行。菜单保持打开直到执行或点别处。
- 移除原来只在登记时出现的 `X`；`+` 保留。
- `mergeProjects` 给 `SidebarProjectGroup` 增加 `root`（来自组内会话的 `project_path`；无会话时
  等于登记路径）。删除传 `root`，显示名仍用 `project`。
- 删除完成后 `noteRunAborted` 不适用（项目不是会话）；运行槽关闭后活动灯自然消失。

### 4. 设置 → 项目（`ProjectSettings.tsx`）

- 每一行都渲染"删除项目"（不再要求 `registered`），替换现有"移除/确认移除"（正是它只删登记、
  造成"删除失败"的观感）。
- 两步确认块（`data-project-delete-confirm`）文案：
  "删除 {name}？把 {count} 个会话移到回收站；{path} 里的文件不受影响。" 其中
  `count = stat.sessions + archived`。
- 保留"来自会话"标记：它解释这一行为什么没有手工登记。
- 归档面板的恢复按钮不动。

### 5. 假后端与测试

- `desktop/src/dev/bridgeProject.ts`：处理 `delete`——记录 `projectOps`、从 `ctx.slotSessions`
  移除该 root、从 `state.sessionProjects` 去掉该 root、返回 `{root, sessions, closed, active,
  resident}`。
- Python：`tests/test_rpc_host.py` 新增——删除会关掉 resident 槽位并移动会话文件；无会话的
  登记项目也能删；正在跑的槽位被拒绝（`project_running`）；缺 `root` 被拒。
- 桌面单测：`sessionGroups.test.ts` 增加 `root` 断言；`projectRows` 不动。
- e2e：
  - 改写 `settings.spec.ts` 两个既有用例（"移除后行还在/无删除按钮"的断言按新行为反转）；
  - 新增侧栏项目菜单删除用例（点 `⋯` → 删除 → 确认 → 组消失，且不误删会话行）；
  - 新增"删除当前项目后自动切到下一个项目"。

## 风险与边界

- **不杀进程**：有正在运行的任务时拒绝删除，由用户先停止。比静默丢弃运行中会话安全。
- 删除会话是破坏性的但可恢复：文件在 `sessions/.trash/` 里，和单条会话删除完全一致。
- `/var` 与 `/private/var`：服务端以 canonical root 为准并把 canonical root 回传，客户端按回传值
  清登记；这同时修掉"登记路径与会话路径形式不同 → 行误标来自会话"的一半问题。
- 同名不同路径的两个项目仍按名字合并成一组（`mergeProjects` 的既有缺陷）。本次删除会用组内
  第一条会话的 root，不会误删另一项目的历史，但显示仍会合并；留作后续单独修复。
- 删除后立刻重开同一目录会重新登记，这是预期行为（自动登记仍然保留）。

## 验证

- `uv run pytest -q`（新增 host 用例）、`uv run ruff check .`、`uv run mypy zenagent`
  （新模块必须零错误）、`python3 scripts/check_architecture.py`（host.py 不得超预算）。
- `uv run python scripts/gen_rpc_ts.py --check`。
- 桌面：`pnpm test`、`pnpm lint`、`pnpm build`、五个 style guard、`pnpm e2e`。
- 手工验收：用当前真实的 `tmpa98r7vc6` 复现——两处都能删掉；删后侧栏与设置都不再出现；
  `~/.zenagent/projects/tmpa98r7vc6-*/sessions/.trash/` 里能看到会话文件；工作目录仍在。
