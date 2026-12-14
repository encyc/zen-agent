# Subagent 一等子系统重构与运行时增强设计

日期：2026-12-14
状态：已批准（2026-12-14）
范围：将 subagent 提升为顶层一等子系统包 `zenagent/subagent/`，彻底去 `task` 化改名（零向后兼容包袱），建立独立的 `subagent` / `subagent_control` 工具面，修复子代理上下文防溢出失效问题，引入活跃度看门狗与软收尾机制，新增 `resume` / `steer` 生命周期能力，并收口配置继承、唤醒配额与多 Slot 回收保护。

---

## 1. 意图与动机

现有 subagent 实现是从早期「极简 `task` 工具」演化而来，在当前真实使用中暴露出六类架构问题：

1. **900s 误杀与看门狗模型缺陷**：旧默认 `timeout_s = 900` 加上 `_build_task_tool` 在启动时按值捕获 `timeout_s`（设置页改完对当前会话不生效），且看门狗是纯挂钟 `asyncio.sleep(timeout_s)` 后直接 `child.abort()`，分不清「真卡死」与「稳步推进的长任务」，也没有收尾预警，大量有效工作被中途腰斩。
2. **上下文防溢出实际上完全失效**：`construct_child` 没有接入 mid-run compaction，仅挂了 `ContextGuard`（`naive_overflow_prune`）。但 `naive_overflow_prune` 按 `UserMessage` 切分 turn 且要求 `len(turns) > 1`；子代理全程只有 1 条初始 `UserMessage`，导致 prune 永远不会裁掉任何消息，长任务上下文只涨不降直至撞窗或拖慢触发超时。
3. **一次性不可恢复、不可纠偏**：`SubagentStore` 已完整持久化 JSONL transcript，`Agent` 也原生支持 `steer()`，但工具层未暴露 `resume` 和 `steer`——超时、遗漏或跑偏时只能丢弃全部上下文重来。
4. **表里命名分裂与职责混杂**：对外工具叫 `task`、配置段叫 `[task]`、后台 ID 叫 `task_N`、控制借壳在 `wait` 里（与 bash `bg_N` 混在一起），而内部模块、设置页和 UI 全叫 `Subagent`；且仓库自动化定时任务内部也叫 `task`，概念严重撞车。
5. **父子能力断层**：子代理 `retries` 硬编码为 0（偶发 429/502 整趟报废）、不继承 `loop_guard_threshold` / `max_result_bytes`、同步调用被 `execution_mode="sequential"` 强行串行化、`worktree=true` 在非 `auto` 模式静默忽略。
6. **异步唤醒与 Slot 回收边界漏洞**：`MAX_AUTO_WAKES = 3` 会把 4 个以上错峰完成的并发子代理静默晾死；`slot_pool.py` 的 `WARM_S = 900s` 回收只看 `slot.busy`，不看在途后台子代理，可能切断其 observer 和唤醒链路。

---

## 2. 目标、非目标与反目标

### 目标
- **一等独立子系统**：抽立顶层包 `zenagent/subagent/`，与 `tools/`、`mcp/`、`plugins/` 平级，内部高内聚、零循环依赖，严格受分层门禁保护。
- **彻底统一命名**：工具、配置段、持久化目录、ID 前缀、信封标签、UI/RPC、Slash 命令全部统一为 `subagent` 体系，不保留任何历史 `task` 兼容代码（封测阶段明确接受破坏性清理）。
- **独立工具面与命令面**：`subagent`（派发与续跑）+ `subagent_control`（等待、纠偏、终止、列举）+ `/subagents` 命令；`wait` 与 `/jobs` 回归纯粹的 bash 后台作业管理。
- **长任务高可靠**：双保险上下文防溢出（内存级 mid-run compaction + 修复后的 step 级 `naive_overflow_prune`）、活跃度看门狗 + 挂钟软收尾、默认开启子代理重试、完整继承父级 limits。
- **可控可续的生命周期**：支持对运行中子代理 `steer` 纠偏、对已结束/中断/超时子代理 `resume` 续跑（含跨进程从磁盘恢复及尾部未闭合工具调用修复）。
- **并发与唤醒健壮性**：支持同步 `subagent` 并行执行；大并发批次错峰完成不再被 `MAX_AUTO_WAKES = 3` 晾死；有在途子代理的 slot 不被 900s 误回收。

### 非目标
- **不包含 `swarm`**：`swarm` 是其他分支上的 beta 功能，且当前目标基线 `main`（`v0.21.1`）中已不存在 `zenagent/app/swarm/`，本次改造直接基于当前 `main` 实施。
- **不做历史会话或旧 `[task]` 配置的向后兼容**：老会话里的 `task` 工具卡片、`tasks/` 目录、`[task]` 配置段不留兼容分支。
- **不引入跨进程分布式子代理或子代理递归派发**：子代理仍为同进程协程，禁止子代理自己再调用 `subagent` / `subagent_control`（沿用防递归 denylist）。
- **不做新的桌面端大改版 UI**：保持现有侧边栏 Subagent 列表和详情流式面板结构，仅适配新工具名、新配置表名、以及 `steer` / `resumed` 信息的自然展示。

### 反目标
- **不能让 `subagent/` 反向依赖 `app/` 或 `cli/`**：任何需要应用层能力（如 compaction summarizer、run ledger）的地方必须通过回调/协议依赖注入。
- **不能出现新的巨型单函数或上帝类**：严守 `scripts/check_shape.py` 结构预算，将策略装配、看门狗、存储、注册表、工具面拆分到职责单一的小模块。
- **不能把 `agent/loop.py` 耦合进 subagent 逻辑**：遵循「扩展面在 `agent/` 之上接线，不改 loop」的架构铁律。

---

## 3. 约束与门禁

- **分层依赖**（`tests/test_layering.py`）：`cli → app → (subagent | tools | mcp | plugins) → agent → providers → types/events`。新增 `test_subagent_never_imports_app_or_cli()` 永久钉死 `zenagent/subagent/` 只能向下依赖。
- **循环依赖**：`scripts/import_graph.py --runtime` 必须保持 0 新增环。特别注意：`agent/agent.py` 里的 `inject_background_results` 若需要拉取已完成后台子代理，不能让 `agent/` 顶层静态 import `subagent/` 形成 `subagent → agent → subagent` 环——应通过 `agent/` 定义极轻量的后台结果源协议/注册钩子（由 `subagent` 注册自己）或 `app` 注入来保持严格单向依赖！
- **结构预算**：`bash scripts/check.sh` 必须全绿（ruff / mypy 零新增 override / `check_shape.py` / `gen_rpc_ts.py --check` / `check_worktrees.py` / `pytest -q`）。
- **Prompt 预算**：`zenagent/prompts/spec.py` 的单工具上限 `TOOL_BUDGET_CHARS = 900`，新增 `tools/subagent_control` 块后同步更新 `PROMPT_VERSION`、`TOOL_TOTAL_BUDGET_CHARS`（如需）及 prompt goldens。
- **文档契约测试**：新增 `/subagents` 命令必须同步更新 `docs/guide/commands.md` 和 `README.md` 中的命令计数。
- **平台可移植**：`zenagent/subagent/` 内不得在模块顶层 import 任何 POSIX-only 模块。

---

## 4. 已考虑的方案与决策

| 方案 | 简述 | 权衡 | 结论 |
|---|---|---|---|
| 方案 1 | 内核重构 + `task` 改名 `subagent`，但控制面继续复用 `wait`（新增 `action="steer"`） | 省一个工具位，但 `wait` 仍混管 bash 作业与子代理，语义割裂 | 否决 |
| **方案 2（选定）** | **顶层一等子系统 `zenagent/subagent/` + 彻底改名（零兼容包袱）+ 独立工具面 `subagent` & `subagent_control` + `/subagents` 命令；`wait` 与 `/jobs` 回归纯 bash 作业** | 概念边界最清晰、级别最高、无历史包袱、代码拆解自然契合 `check_shape.py`；代价是全仓改名触达面较广（但在封测期完全可接受） | **选定（用户裁决）** |
| 方案 3 | 保留 `task` 命名，仅做内核增强与参数增量 | 改动最小，但命名分裂与职责混淆永久残留 | 否决 |

---

## 5. 架构设计：顶层包 `zenagent/subagent/`

### 5.1 包结构与职责划分

原有分散在 `zenagent/agent/subagents.py`、`zenagent/agent/subagents_runtime.py`、`zenagent/agent/task_registry.py`、`zenagent/agent/worktree_iso.py`、`zenagent/tools/task.py` 的代码全部收敛并重构到顶层包 `zenagent/subagent/`（上述旧文件删除）：

```
zenagent/subagent/
├── __init__.py      # 公开门面导出
├── config.py        # SubagentConfig / SubagentLimits（实时配置快照数据结构）
├── store.py         # SubagentStore / SubagentMeta / carry_subagent_dir / trash_subagent_dir
├── policy.py        # child_allowed / child_tool_names / wrap_worktree_gate / 子代理装配辅助
├── worktree.py      # WorktreeLease / create_isolated_worktree / finalize_isolated_worktree
├── watchdog.py      # SubagentWatchdog（活跃度时钟 + 挂钟软收尾两阶段状态机）
├── runtime.py       # construct_child / run_child / _SubagentRecorder / sanitize_resumed_messages
├── registry.py      # SubagentManager / SubagentRun / envelope_text / get_subagent_manager
└── tools.py         # SubagentTool / build_subagent_tools（构造 subagent 与 subagent_control）
```

### 5.2 解除 `agent ↔ subagent` 双向依赖（关键架构解耦）

原本 `agent/agent.py` 直接 import 了 `agent/task_registry.py` 和 `tools/jobs.py` 来拉取未投递的后台结果。`subagent/` 提升到 `agent/` 之上后，如果 `agent/agent.py` 再 import `subagent/registry.py`，就会造成分层违规。

**解法**：在 `zenagent/agent/background_result.py`（已在 `agent/` 层）中定义极轻量的协议与进程级源注册表：

```python
class BackgroundResultSource(Protocol):
    def drain_undelivered(self, owner_id: str) -> list[str]: ...
    def add_finish_hook(self, hook: Callable[[object], None]) -> Callable[[], None]: ...
```

- `SubagentManager` 和 `JobManager` 实现一个只读的 `drain_undelivered(owner_id)` 适配器并在初始化时注册到 `background_result`（或由 `Agent` 通过 `background_result.drain_all_undelivered(owner_id)` 统一拉取）。
- 好处：`agent/` **彻底不再 import `tools/` 或 `subagent/`**，同时顺手清掉了 `agent/agent.py` 里原本函数内延迟 import `zenagent.tools.jobs` 的历史妥协，单向分层达到 100% 纯净。

### 5.3 统一登记模型（同步与异步一致）

*（设计决定）* 同步（`async=false`）与异步（`async=true`）子代理**统一登记进 `SubagentManager`** 并获得一致的 `sub_N` 标识：
- 异步子代理（`is_async=True`）：完成后 `delivered=False`，可由 `subagent_control(action="wait")` 收割或触发 `finish_hook` 自动唤醒父 Agent。
- 同步子代理（`is_async=False`）：派发时即标记 `delivered=True` 且**不触发后台自动唤醒 `finish_hook`**（结果直接作为工具返回值交付父 Agent）；但仍在 `SubagentManager` 中保留至 retention 上限，从而在运行期间可被 `/subagents` 观测、结束后可直接凭 `sub_N` 执行 `resume`。
- `<subagent-result>` 信封头统一输出 `id="sub_N"` 与 `call_id="..."`（例：`<subagent-result id="sub_3" call_id="..." name="..." status="..." ...>`），确保父模型在同步超时或截断后能直接拿到 `sub_N` 发起 `resume`，无需猜测 provider 生成的 `tool_call_id`。
- `SubagentStore` 在无 session 文件的 memory-only 模式下同时在 `_memory[call_id]["messages"]` 缓存完整消息列表，保证无盘/headless 场景下的 `load()` 与 `resume` 同样可用。

---

## 6. 对外工具面、命令面与 Prompt 设计

### 6.1 工具 1：`subagent`（派发与续跑）

- **工具名**：`subagent`
- **权限层级**：`approval="read"`（实际写权限仍由父会话 `mode` 与 `child_allowed` / `before_tool_call` 决定）
- **并发模式**：`execution_mode="parallel"` —— 父模型在同一轮发出多个 `subagent(...)` 调用时**天然并发执行**（不再强制串行）。
  - 对于 `async=true`：瞬间返回 `sub_N`，并发派发。
  - 对于同步调用：多个只读调研子代理或 `worktree=true` 写子代理并行跑完后按调用顺序返回结果，大幅缩短端到端等待时间。
- **参数 Schema**：
  | 参数 | 类型 | 必填 | 说明 |
  |---|---|---|---|
  | `prompt` | `string` | 是 | 自包含的任务指令；`resume` 模式下为给该子代理的新一轮续跑指令 |
  | `name` | `string` | 否 | 短标签（最多 32 字符；`resume` 时省略则沿用原名） |
  | `async` | `boolean` | 否 | 默认 `false`（同步等结果）；`true` 立即返回 `sub_N` 后台运行 |
  | `model` | `string` | 否 | `provider/model-id` 覆盖；`resume` 时省略则沿用上次模型 |
  | `worktree` | `boolean` | 否 | 在隔离 Git worktree 中运行。**非 `auto` 模式下传 `true` 立即返回 `is_error=True, error_kind="policy"` 明确拒绝**，不再静默忽略 |
  | `profile` | `string` | 否 | 可选命名 `SubagentProfile`（当 `app.subagent_profiles` 非空时注入 enum） |
  | `resume` | `string` | 否 | 已结束/超时/中断子代理的 `sub_N` 或 `call_id`，从其历史上下文继续执行 |

### 6.2 工具 2：`subagent_control`（后台子代理控制面）

- **工具名**：`subagent_control`
- **权限层级**：`approval="read"`，`execution_mode="sequential"`（保证排在同轮 `subagent` 派发之后执行）
- **参数 Schema**：
  | 参数 | 类型 | 必填 | 说明 |
  |---|---|---|---|
  | `action` | `"wait" \| "steer" \| "kill" \| "list"` | 否（默认 `"wait"`） | 控制动作 |
  | `id` | `string` | `steer` / `kill` 必填；`wait` 可选；`list` 忽略 | 目标子代理 ID（`sub_N` 或 `call_id`）。`wait` 省略 `id` 时等待当前会话任意一个运行中子代理最先结束 |
  | `message` | `string` | `steer` 必填 | 注入给运行中子代理的纠偏指令 |
  | `timeout_s` | `number` | 否（默认 `120`，范围 `1..600`） | `wait` 最多阻塞等待秒数；超时返回最新 progress snapshot，不杀子代理 |
- **各动作语义**：
  - `wait`：阻塞等待目标（或任意在途）子代理完成；完成后返回完整 `<subagent-result>` 信封并标记 `delivered=True`（首次收集携带 `subagent_cost`/`subagent_tokens`）；等待超时返回包含耗时、turn 数、token 数、last tool、last text、transcript 路径、当前 watchdog 状态（如是否正在 `winding_down`）的快照。
  - `steer`：向运行中的子代理调用 `child.steer(message)`，重置活跃度时钟，向 observer 发出 `steer` 通知事件（使实时面板可见），立即返回确认 + 当前 progress snapshot。若目标已结束，返回 `is_error=True` 并明确提示改用 `subagent(resume="<id>", prompt=...)`。
  - `kill`：先 `child.abort()` 优雅中止并给 `KILL_GRACE_S = 5.0s` 宽限，超时未退再硬 `cancel()`；返回 `<subagent-result status="aborted" reason="killed">` 信封（已结束时幂等返回原信封）。
  - `list`：列出当前 `run_id` 归属的所有运行中与近期已完成子代理（ID、名称、状态、耗时、turns、tokens、last tool）。

### 6.3 `wait` 工具与 Slash 命令瘦身分离

- **`wait` 工具**（[zenagent/tools/wait.py](file:///Users/mac/zen-agent/zenagent/tools/wait.py)）：移除所有 `task_N` / `action="kill"` / `get_task_manager` 逻辑，回归纯 `bash async: true`（`bg_N`）等待工具。
- **`/subagents` 命令**：新增一等斜杠命令（独立模块 `zenagent/app/subagent_commands.py`）：
  - `/subagents` — 列出当前运行中及近期子代理（含 `sub_N`、`call_id`、状态、耗时、turns、last tool）
  - `/subagents steer <id> <message>` — 用户手动给后台子代理发纠偏消息
  - `/subagents kill <id>` — 停止指定后台子代理
- **`/jobs` 命令**（[zenagent/app/background_commands.py](file:///Users/mac/zen-agent/zenagent/app/background_commands.py)）：回归纯 bash 后台作业列表与 kill，不再耦合 subagent。
- **文档与 Prompt**：
  - `zenagent/prompts/blocks/subagent_child_system.md`（替代 `task_child_system.md`）
  - `zenagent/prompts/blocks/tools/subagent.md`（替代 `tools/task.md`）
  - `zenagent/prompts/blocks/tools/subagent_control.md`（新增，≤ 900 chars）
  - 更新 `tools/wait.md`、`system/tool_policy.md`、`docs/guide/commands.md`、`README.md` 及 `spec.py` 中的 `PROMPT_VERSION` 和预算。

---

## 7. 核心运行时机制设计

### 7.1 活跃度看门狗与两阶段软收尾（`zenagent/subagent/watchdog.py`）

彻底取代原来裸 `await asyncio.sleep(timeout_s); child.abort()`。

#### 配置项（全部位于 `[subagent]`，且通过 live getter 在每次派发时读取，`apply="immediate"`）

| 配置键 | 默认值 | 合法范围 | 含义 |
|---|---|---|---|
| `idle_timeout_s` | `300` | `0..86400` | 活跃度超时（秒）。连续无任何进展超过该时长判定卡死；`0` 关闭 |
| `timeout_s` | `0` | `0..86400` | 总挂钟硬预算（秒）。默认关闭，供无人值守场景做总时长兜底 |
| `wind_down_grace_s` | `60` | `0..600` | 总挂钟预算触发后的软收尾宽限秒数；`0` 表示跳过软收尾直接 `abort` |
| `retries` | `2` | `0..10` | 子代理 LLM 瞬时故障重试次数（实际取 `max(config.subagent_retries, parent_retries)`） |
| `keep_transcripts` | `64` | `1..10000` | 每会话保留的 transcript 数 |
| `max_transcript_bytes` | `33554432` | `1MB..2GB` | 每会话 transcript 总字节上限 |
| `max_transcript_file_bytes` | `8388608` | `1MB..2GB` | 单 transcript 字节上限 |

#### 喂狗（Activity Heartbeat）定义
以下任意事件到达 `_SubagentRecorder` 或控制面操作时，调用 `watchdog.touch()` 重置 idle 计时器：
- `message_start`、`message_update`（流式 delta 输出）
- `tool_execution_start`、`tool_execution_update`、`tool_execution_end`
- `retry_attempt`、`context_compacted`
- 外部 `steer()` 注入

> **注意**：`turn_start` 之后如果 HTTP 流卡死 300s 无任何首字/delta，或某阻塞工具 300s 无任何 `tool_execution_update` 产出，idle 计时器不会被重置，会在 300s 精确触发。

#### 两阶段状态机

```mermaid
stateDiagram-v2
    [*] --> ACTIVE
    ACTIVE --> WINDING_DOWN: wall_clock 到达 (且 wind_down_grace_s > 0)
    ACTIVE --> ABORTED_IDLE: idle_timeout_s 连续无进展
    ACTIVE --> ABORTED_WALL: wall_clock 到达 (且 wind_down_grace_s == 0)
    WINDING_DOWN --> SETTLED_WIND_DOWN: 子代理在 grace 内正常停止
    WINDING_DOWN --> ABORTED_WALL: grace 超时仍未停止 → child.abort()
    ACTIVE --> [*]: 正常结束 / 外部 abort / kill
```

- **总挂钟预算到达（活跃中）→ 软收尾**：
  1. 状态切到 `WINDING_DOWN`，调用 `child.steer(...)` 注入系统收尾指令：要求停止发起新工具调用，立即输出当前已验证的发现、修改文件与未完成项。
  2. 同步向 observer 发送状态通知，并在 `snapshot()` 中暴露 `winding_down: True`。
  3. 等待 `wind_down_grace_s`（默认 60s）：
     - 若子代理在此期间正常结束：最终 `status = "truncated"`, `reason = "timeout_wind_down"`，父代理收到的是完整收尾报告而非半截废话。
     - 若宽限期结束仍未停：调用 `child.abort()`，最终 `status = "truncated"`, `reason = "timeout"`。
- **活跃度超时触发（连续 `idle_timeout_s` 无任何事件）**：
  - 子代理大概率阻塞在挂死流或无响应工具里，无法响应下一个 step boundary 的 `steer`。直接调用 `child.abort()`，最终 `status = "truncated"`, `reason = "idle_timeout"`。
- **信封（`<subagent-result>`）说明**：`_STOP_NOTES` 为 `idle_timeout`、`timeout_wind_down`、`timeout`、`killed` 分别给出精确、可操作的说明（包括告知父代理可以用 `subagent(resume="<id>", ...)` 续跑！）。

### 7.2 子代理上下文防溢出双保险

#### 第一道保险：内存级 Mid-Run Compaction（主动压缩）
1. 在 [zenagent/app/compact.py](file:///Users/mac/zen-agent/zenagent/app/compact.py) 抽出纯内存压缩函数 `compact_messages_in_memory(...) -> list[Message] | None`：
   - 复用现有 `should_auto_compact`、`_choose_cut`、`_render_transcript`、`compose_compact`、`safe_stream`。
   - **子代理保护锚点**：若第 0 条消息不是上一轮 compaction 摘要（即原始任务 `UserMessage`），压缩 prompt 显式要求保留原始任务目标、文件范围约束和已修改文件清单。
   - 不碰主 session 文件；使用 `usage_scope(source="subagent")` 准确归属费用（当由子代理调用时）。
   - 主 Agent 的 `compact_in_run` 复用同一个核心函数，再追加写主 session 文件的逻辑，零重复。
2. 在 [zenagent/app/runtime_assembly.py](file:///Users/mac/zen-agent/zenagent/app/runtime_assembly.py) 构造 `subagent_compactor` 回调工厂并依赖注入给 `build_subagent_tools`（尊重 `runtime.auto_compact` 与 `runtime.limits.compact_threshold`）。
3. 子代理 `construct_child()` 将该回调挂到 `child.compact_context`，并在压缩完成后重置该子代理的 `ContextGuard.last_usage = None` 且触发 `watchdog.touch()`。
4. **`SubagentStore` 兼容压缩后的消息列表重写（防止下标错乱）**：
   - 现行 `SubagentStore.append(call_id, messages)` 依赖 `self._written[call_id]` 下标切片。一旦 `loop.py` 执行 `state.messages[:] = compacted`，列表长度变短，`messages[written:]` 会漏写新消息！
   - 改为在 `_SubagentRecorder.on_event` 监听 `context_compacted` 事件：向 JSONL 追加一行 `{"type": "compaction", "dropped": ..., "before": ..., "after": ...}` + 压缩后的摘要消息，并将 `SubagentStore` 的内部游标重置为 `len(compacted)`；`SubagentStore.load(call_id)` 重放时从最后一个 `compaction` 边界开始加载（与主 `Session` 的边界重放语义一致！），既保留磁盘完整审计轨迹，又让 `resume` 载入的是干净的当前有效上下文！

#### 第二道保险：修复 `naive_overflow_prune` 单 `UserMessage` 失效（硬兜底）
在 [zenagent/config.py](file:///Users/mac/zen-agent/zenagent/config.py#L786-L829)：
- 当 `_split_turns` 切出 `len(turns) > 1` 时，保持原有按整 turn 向前裁剪的行为。
- **新增单 turn 步级裁剪回退**：当经过 turn 裁剪后仍 `remaining > target`（例如子代理全程只有 1 个 `UserMessage`，或主 Agent 单轮触发了几十次工具调用），对该唯一 turn 进行 **atomic step 切分**：
  - 第 0 条 `UserMessage` 作为**锚点永久保留**；
  - 后续消息切分为 atomic steps：每条 `AssistantMessage` 及其紧随的所有对应 `ToolResultMessage` 绑定为一个不可分割的 step（任何单独的 non-assistant 消息自成一步）；
  - 当 `len(steps) > 1` 且 `remaining > target` 时，从最旧的 step 开始丢弃，始终保留锚点 `UserMessage` + 最新至少 1 个 step，绝不产生孤立 `tool_call` 或 `tool_result`。

### 7.3 `resume` 与 `steer` 的精确语义

#### `steer` 流程
1. 父代理调用 `subagent_control(action="steer", id="sub_2", message="...")`（或用户执行 `/subagents steer sub_2 ...`）。
2. `SubagentManager.steer(id, message)` 解析 `SubagentRun`（同时支持 `sub_N` 与 `call_id` 匹配）：
   - 找不到 → 返回 `UnknownSubagentError`（附已知列表）。
   - `status != "running"` → 返回明确错误，告知当前状态并提示使用 `subagent(resume="<id>", prompt="...")`。
   - `status == "running"` → 调用 `run._steer(message)`（对应 `child.steer(message)`），调用 `watchdog.touch()`，并通过 observer 发射一个自定义事件或进度更新，返回确认与最新 `progress()` 快照。

#### `resume` 流程
1. 父代理调用 `subagent(prompt="...", resume="<sub_N 或 call_id>", async=..., model=...)`。
2. **定位目标**：
   - 先查 `SubagentManager`（匹配 `sub_N` 或 `call_id`）：若找到且 `status == "running"`，返回错误引导用 `subagent_control(action="steer", ...)`；若已结束，取出 `prev_call_id`、`name`、`model_id`、`worktree_path`、`profile_id`、`delegation_depth`。
   - 若 `SubagentManager` 中未找到（例如重启过进程或已被 LRU 淘汰），则在当前 session 的 `SubagentStore` 中按 `call_id` 查磁盘 JSONL 元信息（`SubagentMeta` 新增记录 `profile` 和 `worktree_path` 字段，使跨进程恢复同样完整！）。
   - 仍找不到 → 返回 `is_error=True, error_kind="invalid_arguments"`。
3. **加载与清洗历史消息（`sanitize_resumed_messages`）**：
   - 从 `SubagentStore.load(prev_call_id)` 载入有效历史（已自动从最后一条 `compaction` 边界加载；无盘模式从 `_memory` 读取）。
   - **尾部完整性修复**：检查末尾是否存在未闭合的 `AssistantMessage`（包含 `ToolCall` 但缺少对应的 `ToolResultMessage`——常见于硬 `abort` / `idle_timeout` / 进程崩溃）。对每一个缺失结果的 `tool_call_id`，自动补齐一条合成的 `ToolResultMessage(is_error=True, content="[interrupted before tool result was recorded]")`，确保传给 Provider 的消息序列 100% 合法不报 400。
4. **继承状态、Worktree 组合语义与执行** *（设计决定）*：
   - 保留原 `delegation_depth`（不重复 +1）。
   - **持久化元信息**：`SubagentStore.finish()` 在 `end` 行落盘 `worktree_used`、`worktree_path`、`worktree_branch`、`worktree_base_sha`、`profile`，使跨进程重启后同样能完整恢复。
   - **Worktree 续接与二次 `finalize` 矩阵**：
     - **已有保留 worktree 且目录存在**：
       - 父会话处于 `auto` 模式：包装为 `WorktreeLease(..., reused=True)` 继续在该 worktree 内写运行；二次 `finalize_isolated_worktree()` 见到 `reused=True` 时**只刷新 diff_stat / changed_files 并永久保留分支与目录，绝不自动删除**。
       - 父会话处于非 `auto` 模式：若调用方未显式传 `worktree=true`，则在原 worktree 路径下以**只读工具集**续跑（不写、不删）；若显式传 `worktree=true`，按 §6.1 返回 `is_error=True, error_kind="policy"`。
     - **原运行用过 worktree 但目录已不存在**（例如上次未改文件被自动清理，或 `/tmp` 已清空）：
       - `auto` 模式下且未显式 `worktree=false`：自动新建一个新的隔离 worktree，并在续跑首条提示中明确告知新的 worktree 路径（避免子代理沿用历史上下文里的旧路径误改主工作树）。
       - 非 `auto` 模式：返回 `is_error=True, error_kind="policy"` 明确报错，绝不静默回退到主工作树。
     - **原运行未用 worktree，但 `resume` 时显式传 `worktree=true`**：`auto` 模式下允许新建隔离 worktree 并告知新路径；非 `auto` 模式返回 `policy` 错误。
   - **新 Transcript 隔离**：本次续跑作为一次新的父工具调用，拥有独立的 `new_call_id` 和新 `sub_M`，在其 JSONL `meta` 头写入 `"resumedFrom": prev_call_id`，初始把清洗后的 `messages` 传给 `construct_child(..., messages=resumed_messages)` 并同步写入新 transcript（使新卡片独立可回看，旧卡片记录不变）。
   - 支持同步与 `async=true` 两种方式续跑，并走完全相同的看门狗、压缩、唤醒与计费链路。

### 7.4 父子装配一致性、唤醒配额与 Slot 保护

1. **配置继承与实时生效**：
   - `construct_child()` 新增接收 `retries`、`loop_guard_threshold`、`max_result_bytes`、`compact_context`、`messages`（用于 `resume`）。
   - `build_subagent_tools()` 接收 live getter：`get_config: Callable[[], SubagentConfig]`（每次派发实时读 `runtime.user_config` 与 `runtime.limits`，彻底解决设置页修改后当前会话不生效的问题）。
2. **后台唤醒防晾死（[zenagent/agent/agent.py](file:///Users/mac/zen-agent/zenagent/agent/agent.py)）** *（设计决定）*：
   - 区分普通并发回收唤醒与链式派生唤醒，采用简洁的会话级双计数（不在全链路透传 `chain_depth`）：
     - `_wake_spent` 上限提升至 `MAX_AUTO_WAKES = 16`（覆盖用户原始 turn 一次派发十几个并发子代理错峰回传）。
     - `_chained_wakes` 上限为 `MAX_CHAINED_WAKES = 3`：在一次自动唤醒 turn 期间，通过 `BackgroundResultSource` 观测是否新派发了任意后台任务（同时包含 `subagent(async=true)` 与 `bash(async=true)`）；若有新派发，该轮唤醒计入 `_chained_wakes += 1`。
     - 当 `_wake_spent >= MAX_AUTO_WAKES` 或 `_chained_wakes >= MAX_CHAINED_WAKES` 时，停止继续触发后续自动唤醒；尚未投递的结果保留在注册表中，等待用户下一条消息或显式调用 `subagent_control(action="wait")` / `wait` 收集。
   - `reset_wake_budget()` 在用户每次新 `submit` 时同时重置两个计数器。
3. **Slot 回收与自动化回合生命周期协调（[zenagent/cli/rpc/slot_pool.py](file:///Users/mac/zen-agent/zenagent/cli/rpc/slot_pool.py) & [zenagent/cli/rpc/automation_exec.py](file:///Users/mac/zen-agent/zenagent/cli/rpc/automation_exec.py)）** *（设计决定）*：
   - `SubagentManager` 暴露 `has_running(run_id: str) -> bool` 与 `cancel_for_owner(run_id: str) -> None`。
   - **驻留/切换走的用户 Slot（`slot_pool.py::sweep_idle_slots`）**：在 900s idle 回收前检查 `has_running(owner_id)`，只要该 slot 仍有在途后台子代理，就重置其 `_idle_since` 并跳过回收，绝不误杀。
   - **无人值守 Automation 私有 Slot（`automation_exec.py::settle`）**：后台子代理隶属于当前自动化回合的生命周期——`settle()` 在标记结束、调用 `reset_settings` / `set_unattended(False)` / `release_private_slot` **之前**，等待该 slot 的在途子代理及其自动唤醒在回合 `timeout_s` 内自然结束；若回合超时或中止，则调用 `cancel_for_owner(owner_id)` 一并收敛清理，彻底避免自动化 slot 复位为交互 `ask` 模式后被后台子代理唤醒卡死在无人审批弹窗。

---

## 8. 全链路彻底改名与清理清单（零向后兼容）

| 维度 | 旧实现（删除） | 新实现 |
|---|---|---|
| 顶层模块 | `agent/subagents.py`, `agent/subagents_runtime.py`, `agent/task_registry.py`, `agent/worktree_iso.py`, `tools/task.py` | `zenagent/subagent/{store,policy,worktree,watchdog,runtime,registry,tools,config}.py` |
| 模型工具名 | `task`, `wait` (混管) | `subagent`, `subagent_control`, `wait` (纯 bash) |
| 运行时 ID | `task_N` | `sub_N` |
| 信封标签 | `<task-result ...>` | `<subagent-result ...>` |
| 配置段 | `[task]` (`UserConfig.task_*`, `TASK_KNOBS`) | `[subagent]` (`UserConfig.subagent_*`, `SUBAGENT_KNOBS`) |
| 持久化目录 | `<sessions>/tasks/<stem>/` | `<sessions>/subagents/<stem>/` |
| Prompt 块 | `task_child_system.md`, `tools/task.md` | `subagent_child_system.md`, `tools/subagent.md`, `tools/subagent_control.md` |
| Slash 命令 | `/jobs` (混管) | `/subagents` (列表/steer/kill), `/jobs` (纯 bash) |
| TUI / Desktop / RPC | 匹配 `name == "task"` / `table == "task"` | 匹配 `name == "subagent"` / `table == "subagent"`，并重新生成 `desktop/src/rpc/wire.gen.ts` |
| `Runtime` 属性 | `runtime.task_tool` | `runtime.subagent_tools`（或 `runtime.subagent_tool` + `runtime.subagent_control_tool`） |

---

## 9. 留给实现者（Builder）决定的细节

以下细节可在实施规划时直接拍板，无需回问：
- `SubagentStore` 写入 `compaction` 边界后，前端 `SubagentTracker.transcript()` 是否展示一条折叠的 compaction 分隔提示（推荐展示一条轻量 `TranscriptNotice` 或系统分隔行）。
- `subagent_control(action="steer")` 触发的 observer payload 具体字段名及桌面端详情面板的渲染样式（只需确保能通过 `subagentLive.ts` 正常显示而不破坏现有 patch 协议）。
- `zenagent/subagent/tools.py` 内部辅助函数的拆分粒度（以轻松通过 `scripts/check_shape.py` 复杂度预算为准）。
- `zenagent/i18n/{en,zh}.py` 和 `desktop/src/i18n/messages*.ts` 的文案键命名（如 `cmdmsg.subagents_*`、设置页新字段 `idle_timeout_s` / `wind_down_grace_s` / `retries` 的中英文标签）。

---

## 10. 风险与验证策略

| 风险 | 缓解措施 |
|---|---|
| `agent/agent.py` 与 `subagent/registry.py` 出现循环依赖 | 通过 `agent/background_result.py` 的协议注册表反转依赖，由 `tests/test_layering.py` 与 `scripts/import_graph.py --runtime` 强制验证 |
| 并发同步 `subagent` 同时写主树引发文件冲突 | 保持 prompt 契约强调并行写必须指定不重叠文件或开启 `worktree=true`；只读与 worktree 并发天然安全 |
| `SubagentStore` compaction 后 transcript 损坏 | 专门编写单测覆盖「运行中触发 compaction → 继续多轮工具调用 → 结束 → `load()` → `resume`」全链路 |
| `resume` 时原 transcript 尾部有未闭合 `ToolCall` 导致 Provider 400 | `sanitize_resumed_messages()` 单元测试覆盖截断/崩溃/超时三种尾巴形状 |
| `automation_exec` 私有 slot 复位后被后台子代理唤醒卡死审批 | `settle()` 在复位/释放 slot 前等待或按回合超时取消 `cancel_for_owner()`，单测覆盖无人值守回合带异步子代理场景 |
| `docs/guide/commands.md`、`README.md`、`wire.gen.ts`、prompt goldens 失步 | 在计划的最后验证阶段跑完整 `bash scripts/check.sh` 与 `python3 scripts/gen_rpc_ts.py --check` |
