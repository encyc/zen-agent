# Coding Space 原生 Swarm（`/swarm`）设计方案

> **状态**：待最终审批（已完成 Builder Check 审阅与修订）  
> **日期**：2026-12-20  
> **适用仓库**：`/Users/mac/zen-agent`（`zenagent/swarm/`、`zenagent/app/`、`zenagent/cli/rpc/`、`desktop/`）  
> **核心定位**：在项目 Coding 空间内，通过 Composer 输入 `/swarm` 按需激活多 Agent 协作编队——以**共享消息板（Board） + 零成本 `@mention` 休眠唤醒 + Git Worktree 隔离**为核心原语，对标 Antigravity 原生 Swarm 体验，最大程度复用现有 `subagent/`、审批路由与 Desktop `RightPanel` 基础设施。

---

## 1. 意图与目标（Intent & Why）

### 为什么做这件事
目前 `zen-agent` 已经具备两类清晰的能力：
1. **Coding + Subagent（[zenagent/subagent/](file:///Users/mac/zen-agent/zenagent/subagent)）**：主从树状委派，子代理之间彼此不可见，适合单主 Agent 派发独立子任务。
2. **Bot Workbench（[zenagent/bot/](file:///Users/mac/zen-agent/zenagent/bot)）**：常驻数字员工团队，带固定人设、定时任务与飞书/钉钉入口，适合日常运维与业务响应。

还缺最后一块拼图：**面向一次性复杂工程任务的临时多 Agent 协作编队（Swarm）**。当用户在一个代码仓库里要完成跨模块重构、多端并行实现 + 交叉 Code Review + 测试验证时，需要多个分工明确的角色在各自隔离的工作区里并行改代码、在一块公开消息板上横向 `@` 沟通与互审、完成后将分支合入主工作区并清理解散。

去年 11 月的旧版 Swarm 因另起独立模式与重型编排器在 `v0.15.0` 被移除。如今 `subagent/worktree.py`、`watchdog.py`、`ApprovalRouter` 与 Desktop `RightPanel` 均已成熟，我们可以用极薄的协议层把完整的 Swarm 能力原生种回 Coding 空间。

### 目标（Goals）
1. **按需激活，零平时开销**：在任意 Coding 会话 Composer 输入 `/swarm <目标>` 激活；未激活的普通 Coding 会话不加载 Swarm 工具、不增加系统提示词体积。
2. **完整对标 Antigravity 原生 Swarm 原语**：
   - **四件套工具**：`swarm`（`add` / `status` / `model` / `kill` / `title` / `models`）、`post_message`、`read_board`、`swarm_wait`。
   - **灵活派生**：支持单名派生、同质批量（`n`）、分片派生（`tasks` → `<name>-1..k`）、上下文克隆（`fork`）、多模型混编、以及 Worker 自己招募二级 helper（按 `owner` 约束管理权限）。
   - **工作区模式**：`inherit`（只读/评审共享当前目录）、`share`（独立 Git Worktree 副本，并行写代码不冲突）、`branch`（独立分支隔离 Worktree）。
   - **零成本休眠与原地复活**：`swarm_wait` 挂起不耗 token；按 `@name` / `@all` 精准唤醒；跨 Desktop 重启后历史成员落入 `stopped` 态，被 `@mention` 时从持久化 transcript 原地复活。
   - **运行中热切换模型**：`swarm(action="model")` 保留成员完整历史，切换模型并自动续跑未完工作。
3. **Coding 空间原生融合 UI**：
   - 主对话区保持「用户 ↔ Coordinator」的干净交互；
   - Desktop 右侧 [RightPanel.tsx](file:///Users/mac/zen-agent/desktop/src/ui/rightbar/RightPanel.tsx) 自动新增并打开 **Swarm** 一等 Tab（支持拉宽与一键全屏），包含 Swarm 标题与概览、花名册、公共消息板（支持用户直接 `@` 插话），点击花名册任意成员直接复用现有 `SubagentTranscript` 标签查看实时转录。
4. **严格继承权限与无默认模型契约**：
   - 继承当前 Coding Session 的模式（`plan` / `ask` / `auto`），`ask` 模式下 Worker 审批统一经 [ApprovalRouter](file:///Users/mac/zen-agent/zenagent/app/approval_router.py) 弹出并标注来源成员名；
   - 绝不引入或回退到「默认模型」：未显式传 `model` 时继承调用方当前会话模型；会话本身未选模型时拒绝启动 `/swarm` 并提示用户先选模型。

### 非目标（Non-Goals）
- **不做独立的顶层侧边栏模式**：Swarm 始终隶属于项目 Coding 会话，不在左侧导航 Rail 新增顶层页面。
- **不做跨机器分布式 Swarm**：所有成员为同进程 `asyncio` 协程，随 Desktop / `zen rpc` 启停（关闭后状态持久化落盘，重开可恢复）。
- **不做 TUI 多栏花名册 UI**：CLI/TUI 支持 `/swarm` 全套后端运行与 `/swarm status` / `/swarm stop` 文本命令，不另造复杂终端 TUI 布局。
- **不与 Bot Workbench 合并**：第一版不把 `~/.zenagent/bots/` 的常驻 Bot 直接拉入 Coding Swarm（未来可通过模板桥接，本次保持边界纯净）。

### 反目标（Anti-Goals）
- **绝不破坏现有分层与循环依赖门禁**：`zenagent/swarm/` 禁止导入 `zenagent/app/` 或 `zenagent/cli/`，严格通过 `tests/test_layering.py` 与 `scripts/import_graph.py --runtime`。
- **绝不污染普通 Coding 会话**：未触发 `/swarm` 的会话，其 prompt goldens、工具列表与性能保持零变化。
- **绝不轮询空烧 token**：等待消息必须由 `asyncio.Event` 事件驱动挂起，禁止用定时 prompt 轮询板面。
- **绝不静默丢弃未合入代码**：`kill` 成员前由协议与提示强制要求先合入或明确放弃其 worktree 变更；`kill` 后确保清理临时 worktree，不留僵尸目录。

---

## 2. 方案对比与选型（Approaches）

| 维度 | 方案 1：独立轻量子系统 `zenagent/swarm/` + 复用 `subagent/` 原语（**已选定**） | 方案 2：直接在 `zenagent/subagent/` 内部扩展 Swarm | 方案 3：复用 `zenagent/bot/` Gateway 承载 Coding Swarm |
|---|---|---|---|
| **核心抽象** | `swarm/` 专注消息板、花名册、状态机与 `@mention` 唤醒；复用 `subagent/worktree.py`、`watchdog.py` 与 `Agent` 装配 | 在 `SubagentRegistry` 上叠加消息板与递归派生 | 把临时 Coding Worker 包装成临时 `BotSpec` |
| **架构清晰度** | **最高**：`subagent/` 保持纯粹的主从单次委派，`swarm/` 保持纯粹的平级消息板协作 | 概念混杂（`subagent` 明确禁止递归派生与横向通信），容易让刚重构好的包重新膨胀 | 概念错位（`bot/` 面向常驻 IM/定时/全局工作台，且不绑定 Git Worktree 生命周期） |
| **依赖分层** | `cli → app → swarm → (subagent 原语 / agent)`，严格单向 | 内部耦合高 | 强绑定 `bot/` 的 SQLite 与渠道抽象 |
| **主要取舍** | 需维护一套轻量的 `SwarmSession` 与 `BoardStore`（预计 6–8 个小模块） | 短期少写少量胶水，长期维护成本高 | 强行适配代价大于收益（**已排除**） |

**选定方案 1**：由用户在讨论中明确拍板——保持 `subagent/` 与 `bot/` 边界纯净，以独立轻量包 `zenagent/swarm/` 实现完整 Antigravity 对标能力，同时最大限度复用底层执行原语和 Desktop UI 组件。

---

## 3. 领域模型与核心协议（`zenagent/swarm/`）

### 3.1 模块划分（严守单向依赖与单文件规模预算）

```text
zenagent/swarm/
├── __init__.py       # 公共导出
├── types.py          # MemberState, WorkspaceMode, BoardMessage, MemberRecord, SwarmSnapshot
├── board.py          # BoardStore：递增 seq 持久化（board.jsonl）+ @mention 解析 + 增量/按序号查询 + asyncio 唤醒总线
├── store.py          # SwarmStore：state.json + members/<name>.jsonl 持久化、fork 拷贝、重启恢复
├── workspace.py      # SwarmWorkspaceManager：封装 inherit / share / branch（复用 subagent/worktree.py）
├── runtime.py        # SwarmSession：成员花名册、生命周期状态机、Worker 协程调度、热切换模型、owner 权限校验
├── tools.py          # 4 个 AgentTool 封装：swarm / post_message / read_board / swarm_wait
└── prompts.py        # Coordinator 与 Worker 的紧凑行为协议提示词
```

**分层契约**：`zenagent/swarm/` 仅允许向下导入 `zenagent.agent`、`zenagent.subagent.worktree`、`zenagent.subagent.watchdog`、`zenagent.subagent.runtime`（如 `sanitize_resumed_messages`）、`zenagent.providers`、`zenagent.types`、`zenagent.events`、`zenagent.config`。凡需应用层能力（创建 `Agent` 实例、解析模型目录、组装权限与 `ApprovalRouter`、compactor 工厂、UI observer 推送）全部通过 `SwarmHostCallbacks` 协议由 `zenagent/app/` 注入。

### 3.2 成员命名、所有权、工具边界与状态机

- **Roster Name 规则**：小写字母或数字开头，仅含 `a-z`、`0-9`、`-`、`_`，最长 24 字符（含 `-<k>` 后缀）；保留名禁止使用：`all`、`coordinator`、`coordinator-*`、`user`。
- **所有权（`owner`）与规模护栏（Builder 建议决策）**：
  - Coordinator 招的成员 `owner = "coordinator"`；
  - Worker `alice` 招的 helper `owner = "alice"`（工作区默认继承或基于 `alice` 的工作区派生）；
  - 权限规则：Coordinator 可 `title`、`kill` 任意成员、`model` 任意成员或自己；Worker 只能 `kill` 或 `model` 自己招的成员（以及 `model` 自己）；`kill` 一个 Worker **不会**级联杀死它的 helper（保留 helper 独立生命周期，避免误杀在途工作）。
  - 规模护栏：默认单 Swarm 最多 **12 个存活成员**、helper 最大嵌套深度 **2 层**（`coordinator → worker → helper`），超出时工具返回明确错误，防止失控递归消耗。
- **Worker 工具集边界（Builder 建议决策）**：
  - 复用 `zenagent/subagent/policy.py` 的核心安全隔离：Worker 享有主会话的编码/命令/搜索/MCP/Skills/Browser 工具 + 4 个 Swarm 工具，但**禁用 `ask`（向用户提问，避免多 Worker 并发抢占主 UI 弹窗，需要问用户时在消息板 `@coordinator` 统一转达）、`rewind`、`checkpoint*`、`todo` 与 `subagent` / `subagent_control`**（Swarm 内统一用 `swarm` 派生 helper，避免两套并发派生体系混用）。
- **生命周期状态（`MemberState`）**：
  - `working`：正在执行当前 Turn（或正在处理新唤醒的消息）。
  - `waiting`：调用了 `swarm_wait(since, mentions_only)`，协程挂起在消息板事件上，零 token 消耗；任何匹配的板面新帖或外部取消信号立即将其唤醒。
  - `stopped`：未加载到内存（例如 Desktop 重启后从磁盘恢复，或因 `/swarm stop` / 优雅停机暂停）。当消息板上出现 `@<name>` 时，**按需自动从 `members/<name>.jsonl` 重建 `Agent` 并原地复活**，进入 `working`。
  - `killed`：已永久销毁，独立工作区（`share` / `branch`）已回收，不可再复活；消息板与 `members/<name>.jsonl` 日志只读保留供追溯。

### 3.3 工作区模式与安全守卫（`WorkspaceMode`）

| 模式 | 行为 | 适用角色 | `kill` 时的清理 |
|---|---|---|---|
| `inherit`（默认） | 直接使用创建者的工作目录（Coordinator 为项目根目录；Worker 招 helper 时为该 Worker 的工作目录） | 代码阅读、调研、Review、测试校验 | 不删除目录 |
| `share` | 调用 `subagent/worktree.py` 的 `create_isolated_worktree`，在隔离目录创建 detached linked worktree（共享主仓 `.git` 对象库，创建毫秒级） | 并行修改代码、跑构建/测试的作者 | 检查脏状态后移除 worktree 并清理临时目录 |
| `branch` | 在隔离目录创建带独立命名分支 `swarm/<swarm_short_id>/<name>` 的 linked worktree，便于直接 `git merge` 或保留分支审阅 | 需要清晰分支提交历史的并行开发 | 检查脏状态后移除 worktree（分支名保留在返回摘要中） |

- **脏 Worktree 防误丢守卫（Builder 建议决策）**：`kill` 目标成员（含 UI 的 `kill_member`）时，若其 `share` / `branch` worktree 存在未提交改动或相对 `base_sha` 未合入的提交，默认**拒绝销毁**并返回 `diff_stat` + `changed_files` 摘要，要求先合入/清理，或显式传入 `force=true`（Desktop UI 上弹出二次确认框后再传 `force=true`）。
- **非 Git 目录与 `plan` 模式边界（Builder 建议决策）**：
  - 非 Git 仓库目录请求 `workspace="share" | "branch"` 时，直接返回清晰错误提示改用 `inherit`（绝不静默降级，防止多个作者误以为隔离而互相覆盖文件）。
  - 当前 Coding Session 处于 `plan`（只读）模式时，Worker 继承只读权限，且禁止创建 `share` / `branch` 写隔离工作区（仅允许 `inherit`）。

### 3.4 四件套工具契约

1. **`swarm`**（参数：`action`, `name`, `brief`, `model`, `workspace`, `fork`, `n`, `tasks`, `title`, `all`, `force`）
   - `add`：
     - 支持单成员（`name="backend"`）、同质多副本（`name="worker", n=3` → `worker-1..3`）、或分片派发（`name="shard", tasks=[...]` → `shard-1..k`，每个分片目标拼接到共享 `brief`）。
     - `model` 省略时继承调用方当前显式模型；若调用方无模型则报错返回。
     - `fork` 指定已有成员名或 `"coordinator"` 时，先将该成员当前的对话消息快照（经 `sanitize_resumed_messages` 清理未闭合 tool call）写入新成员的 `members/<name>.jsonl`，再启动。
     - 自动以调用方身份在消息板上发一条 `@<name>`（或依次 `@<name>-k`）的公开 brief 帖，记录其 `seq` 并以此唤醒新成员。
   - `status`：返回全员列表（`name`, `owner`, `model`, `workspace`, `worktree_path`, `branch`, `state`, `parked_since`, `last_post_seq`）。
   - `models`：调用注入的模型目录回调返回已配置可用模型列表（默认返回推荐/已启用模型，`all=true` 返回全量可用模型）。
   - `model`：
     - 目标可为单个成员名、`<base>-*` 分片组基名、`"all"`（调用方有权管理的全部存活成员），或省略/`self`（切换调用方自身）。
     - 仅允许对 `waiting` / `stopped` 成员（或调用方自身）热切换；对 `working` 成员返回明确提示（待其进入 `waiting` 再切）。
     - 切换后持久化新 `model_id`，向该成员注入一条系统通知说明模型已切换并立即唤醒续跑。
   - `kill`：检查目标成员 worktree 脏状态（未提交/未合入且未传 `force=true` 时拒绝并返回 diff 摘要）；通过后终止成员协程、置为 `killed`、清理 `share`/`branch` 工作区，并向消息板发布一条系统记录。
   - `title`（Coordinator 专属）：更新 Swarm 标题并广播给 UI。

2. **`post_message`**（参数：`text`）
   - 原子分配下一个递增 `seq`（从 1 开始），落盘 `board.jsonl`。
   - 正则解析 `@([a-z0-9][a-z0-9_-]{0,23})` 与 `@all`（忽略代码块内的 `@`）。
   - 触发唤醒总线：
     - 对所有 `waiting` 成员：若 `seq > parked_since` 且（`not mentions_only` 或被 `@name`/`@all` 命中），唤醒其 `asyncio.Event`。
     - 对所有 `stopped` 成员：若被显式 `@name` 命中（**注**：`@all` 默认不自动复活全部已停止历史成员，防止误爆 token；显式 `@name` 才原地复活），触发按需复活并投递消息。
     - 若发帖目标是 `@coordinator` 且 Coordinator 当前处于 `swarm_wait`，立即唤醒 Coordinator；若 Coordinator 正在等用户发言，则作为后台通知唤醒 Coordinator 响应（复用现有异步唤醒通道）。

3. **`read_board`**（参数：`since`, `limit=20`, `seqs`, `status=false`）
   - `status=true`：返回结构化花名册（成员状态、停靠点、最后发帖序号）。
   - `seqs=[...]`：精准返回指定序号的消息列表，忽略 `since`/`limit`。
   - `since=N`：返回 `seq > N` 的最旧 `limit` 条消息（保证顺序阅读不漏帖）。
   - 未传 `since`：返回最新的 `limit` 条消息。

4. **`swarm_wait`**（参数：`since`, `mentions_only=true`）
   - 先检查 `board.jsonl` 中是否已存在 `seq > since` 且匹配条件的消息——若已有，**不挂起、立即返回这些新消息**（消除工作期间漏帖的竞态）。
   - 否则将成员状态置为 `waiting`（记录 `parked_since = since`、`mentions_only`），挂起等待唤醒事件；被唤醒后状态切回 `working`，返回自 `since` 之后的所有新消息（含非 `@` 的上下文消息，确保信息完整）。
   - **安全退出**：若收到用户/Coordinator 的 abort 或 `kill` 信号，干净退出等待并结束 Turn。

---

## 4. 存储布局与会话集成

### 4.1 会话旁路存储布局与生命周期钩子
现有 Coding Session 为平铺文件 `<sessions_root>/<stem>.jsonl`（与 `zenagent/subagent/store.py` 旁路目录设计一致）。Swarm 数据作为该 Session 的同级旁路目录存储：

```text
<sessions_root>/<stem>.swarm/
├── state.json            # Swarm 元数据：swarm_id, title, status("active"|"closed"), created_at, members dict
├── board.jsonl           # 公共消息板追加日志：每行 {seq, ts, author, text, mentions, kind}
├── archives/             # 同会话重新开启新 Swarm 时归档的旧 board/state（如有）
└── members/
    └── <name>.jsonl      # 每个成员独立的标准对话转录（复用现有 JSONL 帧格式）
```

- **写入安全**：`board.jsonl` 与 `state.json` 写操作受单个 `asyncio.Lock` 保护，`state.json` 采用临时文件 + 原子 `os.replace` 写入，杜绝半截 JSON。
- **Session 生命周期钩子（`sessions/manager.py` 对齐 `subagent/store.py`）**：
  - **删除 Session**：停止活跃成员、清理已关联的临时 worktree、将 `<stem>.swarm/` 随 Session 一并移入回收站。
  - **Fork / `/rewind` Session**：不继承在途 Worker 协程与未合入 worktree；新分叉会话默认以干净无活跃 Swarm 状态起步（避免两个会话同时操作同一份 worktree）。
- **跨重启恢复**：打开历史 Coding Session 时，若检测到 `<stem>.swarm/state.json` 且 `status == "active"`，自动恢复 `SwarmSession` 实例并将历史 `working`/`waiting` 成员状态归一为 `stopped`，同时恢复工具挂载与 Desktop 右侧 Swarm Tab 展示；若 `status == "closed"`，不挂载 Swarm 工具，仅保留历史消息板供只读回看。

### 4.2 `/swarm` 命令、唤醒语义与多会话后台运行（`zenagent/app/`）
- 新增 [zenagent/app/commands/swarm.py](file:///Users/mac/zen-agent/zenagent/app/commands/swarm.py)（并在 `registry.py` 与 `tests/test_layering.py` 登记）：
  - `/swarm <任务描述>`：校验当前会话已选择模型 → 若当前会话已有 `active` Swarm，则作为新指令追加到现有编队；若上次已 `closed`，则将旧状态归档到 `archives/` 并开启新编队 → 动态给 Coordinator 挂载 4 个 Swarm 工具并附加 Coordinator 协议段 → 把 `<任务描述>` 交给 Coordinator 开始拆解与拉人。
  - `/swarm status`：输出当前花名册与消息板概览（CLI/TUI/Desktop 通用）。
  - `/swarm stop`：协作式停止所有 `working`/`waiting` 成员（转为 `stopped`），保留消息板与代码现场，不删除未合入 worktree。
  - `/swarm close`：彻底结束本次 Swarm（校验无未合入脏 worktree 或带 `--force` 后清理剩余成员，将 `state.json` 置为 `closed`，卸载 Coordinator 的 4 个 Swarm 工具与提示词块，会话回归普通 Coding 状态，历史消息板保留只读）。
- **Coordinator 交互与唤醒语义（已与用户确认）**：
  1. **主聊天框打断 `swarm_wait`**：当 Coordinator 正挂起在 `swarm_wait` 时，用户在主聊天框发送新消息，**立即唤醒/打断 `swarm_wait`**（返回「用户发来新消息」状态并携带当时已到达的板面新帖），让 Coordinator 优先响应用户；后台 Worker 不受影响继续执行。
  2. **主聊天框「停止（Abort）」范围**：点击主聊天区停止按钮**仅中断 Coordinator 当前这一轮**，不级联停止后台正在工作的 Worker；要停止全部成员通过 Swarm 面板的「停止全部」或 `/swarm stop`。
  3. **独立的 `@coordinator` 唤醒通道（Builder 建议决策）**：Coordinator 处于空闲（等待用户发言）时，若板面出现 `@coordinator` 或 `@all`，通过 Swarm 专用的可信协议事件信封（`<swarm-board-event>`）触发 Coordinator 唤醒，**不复用**带 `MAX_CHAINED_WAKES=3` 与「不可信外部数据」包裹的通用 `background_user_message`，避免多轮协作被误截断或拒读。
- **多会话切换与后台续跑（已与用户确认）**：
  - 依托现有 `SlotPool`（热 Slot 机制），在 Desktop 切换到其他 Coding Session 时，原 Session 的 Swarm **继续在后台运行**（Slot 回收保护逻辑与现有在途后台 Subagent 对齐：存在 `working` 成员的 Slot 不被 `WARM_S` 空闲回收）。
  - `ask` 模式下，后台 Session 的 Worker 触发审批仍通过 [ApprovalRouter](file:///Users/mac/zen-agent/zenagent/app/approval_router.py) 正常路由到前端，并标注来源 Session 与 `[swarm:<name>]` 徽章。
- **优雅停机**：在 `RpcHost.close()` 时，遍历所有活跃 Slot 调用 `swarm_session.shutdown()`（取消在途协程、将存活成员落盘为 `stopped`、保留 worktree 供下次恢复，防止数据丢失）。

---

## 5. RPC 协议与 Desktop UI 设计

### 5.1 RPC 协议扩展（`zenagent/cli/rpc/protocol/`）
在 RPC 协议注册表中新增 Swarm 族（并执行 `scripts/gen_rpc_ts.py` 同步 `desktop/src/rpc/wire.gen.ts`）：

- **请求（Client → Host）**：
  - `swarm_snapshot(session_path?)`：获取当前 Session 的 Swarm 状态、花名册与消息板历史（用于重连/切换 Session 恢复）。
  - `swarm_post(text, session_path?)`：用户直接从 Desktop 消息板输入框发帖（`author="user"`），可 `@成员` 或 `@all`。
  - `swarm_member_transcript(name, session_path?)`：拉取指定成员的历史转录帧，供 `SubagentTranscript` 视图渲染。
  - `swarm_action(action: "stop_all" | "kill_member" | "close", name?, force?, session_path?)`：用户在 UI 上手动停止全员、销毁单个成员（遇到脏 worktree 时先返回确认详情，二次确认传 `force=true`），或彻底关闭 Swarm。
- **推送事件（Host → Client）**：
  - `swarm_state`：Swarm 激活/标题变更/全员快照更新。
  - `swarm_member_update`：单个成员新增、状态变更（`working`/`waiting`/`stopped`/`killed`）、模型切换。
  - `swarm_board_message`：消息板新增一条消息（含 `seq`, `author`, `text`, `mentions`, `ts`）。
  - `swarm_member_stream`：某成员的实时流式片段/工具调用进度（桥接到现有 `subagentLive` / `SubagentTranscript` 通道，实现零重复渲染组件）。

### 5.2 Desktop UI 结构（`desktop/src/ui/rightbar/` + `desktop/src/state/swarmStore.ts`）

- **入口与布局**：
  - 在 [RightPanel.tsx](file:///Users/mac/zen-agent/desktop/src/ui/rightbar/RightPanel.tsx) 中新增 `kind: 'swarm'` 一等 Tab（仅在当前 Session 有 Swarm 状态时显示，首次 `/swarm` 激活时自动打开并聚焦该 Tab；支持现有右侧栏拖拽调宽与一键全屏）。
  - 新建 `desktop/src/ui/rightbar/SwarmPanel.tsx` 与 `SwarmPanel.module.css`（严格遵守所有 7 项 Desktop CSS 门禁：`lint:tokens/motion/elevation/radius/mix/refs/scales`）：
    1. **顶栏**：Swarm 标题、活跃计数徽章（如 `4 成员 · 2 工作中`）、`停止全部` 按钮。
    2. **花名册（Roster Strip / Collapsible List）**：列出每个成员的状态灯（绿脉动 `working` / 灰空心 `waiting` / 虚线 `stopped` / 删除线 `killed`）、角色名、当前模型标签、工作区徽章（`worktree` / `branch` / `inherit`）；点击任意成员在 `RightPanel` 打开/切换到该成员的实时 Transcript 标签（直接复用 `SubagentTranscript`）。
    3. **公共消息板（Board Stream）**：按 `seq` 顺序展示每条消息（`#seq`、`author` 徽章、高亮 `@mention`、Markdown 正文、折叠长 Brief），支持自动滚底与手动回翻。
    4. **板面输入框**：轻量输入框支持 `@` 自动补全花名册成员，让用户随时可以直接给某个 Worker 纠偏或补充上下文，无需绕道 Coordinator。
- **审批徽章**：复用现有审批卡片组件，当 `agentId` 以 `swarm:` 开头时渲染成员名徽章（如 `backend`），让用户一眼分清是谁申请写文件或执行命令。
- **国际化**：新增独立 `desktop/src/i18n/messages-swarm.ts`（中英对称），不修改 `messages.ts` 现有条目数。

---

## 6. 留给实施者的自主决策（Left to the Builder）

以下实现细节不影响产品边界，由实施计划与编码阶段按代码库惯例自行决定：
- `SwarmSession` 内部唤醒总线使用每个成员独立 `asyncio.Event` 还是统一 `asyncio.Condition`；
- `SubagentTranscript` 复用时的具体 adapter 写法（是直接把 `swarm_member_stream` 映射进现有 `subagentLive` store，还是抽出共享 transcript 渲染 props）；
- 消息板长文本的默认折叠行数与 `@mention` 补全弹窗的键盘导航细节；
- Worker 默认活跃度看门狗超时参数（建议直接沿用 `subagent` 默认配置）。

---

## 7. 验证与质量门禁

1. **后端单元测试（`tests/swarm/`）**：
   - `BoardStore` 递增 `seq`、并发写入、代码块内 `@` 忽略、`since` / `seqs` 查询；
   - `SwarmSession` 状态机全路径（`add` 单人/批量/分片、`fork`、Worker 招 helper 与 `owner` 权限边界、`swarm_wait` 无竞态唤醒、`stopped` 成员被 `@name` 原地复活、`@all` 不误复活 `stopped`、`model` 热切换保留历史、`kill` 回收 worktree 且不级联杀 helper）；
   - 无默认模型守卫（未选模型拒绝 `/swarm`、未指定 `model` 继承调用方模型）；
   - 持久化跨重启恢复测试。
2. **架构与静态检查**：
   - `tests/test_layering.py`（含新增 `test_swarm_never_imports_app_or_cli`）；
   - `bash scripts/check.sh`（`ruff`、`mypy`、`check_shape.py`、`gen_rpc_ts.py --check`、`import_graph.py --runtime`、`pytest`）。
3. **Desktop 检查**：
   - `pnpm build`、`pnpm test`、`pnpm exec eslint --max-warnings=0`；
   - 7 项样式门禁全绿（`lint:tokens` / `lint:motion` / `lint:elevation` / `lint:radius` / `lint:mix` / `lint:refs` / `lint:scales`）。
