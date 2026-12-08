# Core Usage 监控与桌面端 Usage 页面设计

- **日期**: 2026-12-08
- **状态**: 待审批（Draft）
- **相关模块**: `zenagent/usage.py`, `zenagent/providers/registry.py`, `zenagent/cli/rpc/`, `desktop/src/ui/pages/`, `desktop/src/ui/charts/`

---

## 1. 背景与目标（Intent & Why）

Zen Agent 当前在每条落盘的 `AssistantMessage` 中已经记录了 `provider`、`model`、`timestamp` 及 `usage`（`input`、`output`、`cache_read`、`cache_write`、`reasoning`、`cost`），并通过 `zenagent/usage.py`（CLI `zenagent usage`）提供了基于会话 `.jsonl` 的总量汇总，但存在两个核心缺口：

1. **上游缺少面向下游计费的统一 LLM 用量监控机制**：下游项目（如 `novel-vibe-v2`、`zen-bot`）需要准确采集每一次 LLM 调用（包括主对话、子代理以及 `compact / title / btw / goal_verifier` 等辅助调用）的 token 消耗，用于 credit 计费。如果依赖扫描会话文件，既无法实时记账，也会遗漏非主对话调用，且在多用户并发异步场景下缺少归属维度透传。
2. **桌面端缺少历史使用统计页面**：用户希望在桌面端 Settings 中有一个「使用统计 / Usage」页面，直观查看自己的历史 Token 使用情况（总量、单日峰值、连续活跃天数、全年活动热力图、近 7/30 日分模型趋势图以及各模型明细）。同时，桌面端计划引入 `echarts` 以供后续 Agent 图表 tool 复用，需要一个与现有 Lumen 主题体系融合的通用 ECharts 封装。

### Goals
- 在 `zenagent` core 建立**统一、低侵入、可插拔的 LLM Usage 监控机制**，覆盖所有经由 `safe_stream` 的 LLM 调用。
- 支持**协程级上下文归属透传（`usage_scope`）**和**可插拔的同步/异步 Sink（`register_usage_sink`）**，供下游项目（`novel-vibe-v2`、`zen-bot` 等）做精确的 credit 事后记账。
- 提供 Zen Agent 内置的**按月分片 JSONL 本地账本**，并在首次启用时自动回填现有历史会话 `.jsonl`（幂等去重），保证删除旧会话后历史统计不丢失。
- 通过新增 `usage` RPC 暴露聚合统计数据给桌面端（同时保持 `zenagent usage` CLI 兼容或增强）。
- 在桌面端按需引入 `echarts`，沉淀通用的主题感知 `<EChart />` 组件，并在 Settings 中新增「使用统计（Usage）」页面，视觉与信息结构对齐参考设计（去掉时长与套餐相关项）。

### Non-Goals（本次不做）
- **不做 LLM 调用时长统计**：不补写或展示 `duration_ms`、TTFT、“最长聊天时长”等耗时类指标（留给 Trace 视图和后续迭代）。
- **不做调用前预算拦截 / 配额强管控**：本次 core hook 仅负责调用结束后的事后记账（post-call accounting），不实现 pre-call budget gate。
- **不做云端「个人套餐」模块**：只展示本地应用用量。
- **不做效率/性能诊断分析**：不展示缓存命中率优化建议、工具耗时归因等（属于 Trace 职责）。
- **不将桌面端 Usage 限制在单一项目**：统计口径为全局所有历史使用记录（账本层保留 `project` tag 字段，便于未来扩展筛选，但本期 UI 不做项目筛选器）。

### Anti-Goals（避免什么）
- **监控/记账绝不能影响主对话稳定性**：任何 Sink 异常、磁盘 IO 失败或账本行损坏都必须被隔离吞掉（可记录日志），绝不能导致 LLM 调用报错或阻塞流式输出。
- **不能破坏现有会话格式与既有 CLI 兼容**：`AssistantMessage` 的 `.jsonl` 序列化契约不变，`zenagent usage` 现有参数与输出兼容。
- **不能引入全量 ECharts 导致桌面端包体膨胀，也不能破坏 Lumen 主题一致性**：必须按需导入 `echarts/core`，且样式遵循桌面端 `tokens.css` 规范并通过所有 `lint:*` 样式检查。

---

## 2. 方案选型（Approaches）

| 方案 | 做法 | 取舍 |
| --- | --- | --- |
| 方案 A：扫描会话 `.jsonl` + 文件级增量缓存 | 扩展 `usage.py` 扫所有项目 `.jsonl`，用 `(path, mtime, size)` 缓存聚合结果 | 零侵入主链路、改动小；但删除会话即丢历史、漏掉非会话辅助调用、无法服务下游实时计费 |
| **方案 B：Core Usage Hook + 独立本地账本（已选）** | 在 `safe_stream` 统一采集每次 LLM 调用并派发给注册的 Sink；内置按月 JSONL 账本 + 历史会话一次性回填 | 改动覆盖 core + 存储 + RPC + UI；但一举解决下游 credit 计费底座和本地持久历史账本两个问题 |
| 方案 C：每次打开页面实时全盘扫描 `.jsonl` | 无缓存直接扫全部会话文件 | 实现最简单；但会话增多后页面卡顿，且同样无法支撑下游计费 |

**决策**：采用 **方案 B**。核心原因是 `novel-vibe-v2` 与 `zen-bot` 等下游项目均需要上游 core 提供统一、不漏报、支持并发归属的 token 监控底座；而 `zenagent/providers/registry.py` 的 `safe_stream` 天然是所有 LLM 调用（主对话、子代理、`compact`、`title`、`btw`、`goal_verifier`、`llm_hints`、`probes`）的唯一汇聚点，在此层埋点成本最低、覆盖最全。

---

## 3. 详细设计

### 3.1 Core 层 Usage 监控机制

新建或集中到 `zenagent/usage_hook.py`（并从 `zenagent/__init__.py` 导出核心公共 API，保持 `zenagent/usage.py` 聚焦聚合与账本读写，避免单文件过长）：

#### 数据模型：`UsageRecord`（不可变 dataclass）
```python
@dataclass(frozen=True)
class UsageRecord:
    timestamp_ms: int           # 终态事件时间戳（毫秒）
    provider: str               # 如 "openai", "anthropic", "zai", "deepseek"
    model: str                  # 模型 ID，如 "glm-5.3-flash"
    input: int                  # 非缓存输入 token
    output: int                 # 输出 token
    cache_read: int             # 缓存读取 token
    cache_write: int            # 缓存写入 token
    reasoning: int | None       # 推理 token（如有）
    cost_input: float           # 分项费用（来自 Usage.cost）
    cost_output: float
    cost_cache_read: float
    cost_cache_write: float
    cost_total: float
    stop_reason: str            # "stop" | "length" | "tool_use" | "error" | "aborted"
    session_id: str | None      # 来自 StreamOptions.session_id 或 usage_scope
    source: str                 # 调用来源，默认 "unknown"，内置标注 "agent" | "subagent" | "compact" | "title" | "btw" | "goal_verifier" | "llm_hints" | "probe"
    tags: dict[str, str]        # 归属扩展标签，如 {"user_id": "...", "project": "...", "run_id": "..."}
```

#### 协程级上下文：`usage_scope`
- 基于 `contextvars.ContextVar` 实现上下文管理器（支持 `with usage_scope(source=..., session_id=..., **tags):`）：
  - 嵌套调用时，`tags` 做浅合并（内层覆盖同名 key），`source` / `session_id` 若内层显式传入非空值则覆盖外层。
  - 在 `asyncio.create_task` 派生子代理协程时，Python 的 `contextvars` 自动继承父协程的 `tags`（如 `user_id`、`project`），子代理只需覆写 `source="subagent"` 即可自动继承外层计费归属。
- 内置调用点标注：在 `agent_loop`（`source="agent"`）、`subagents_runtime`（`source="subagent"`）、`compact.py`（`source="compact"`）、`title.py`（`source="title"`）、`btw.py`（`source="btw"`）、`goal_verifier.py`（`source="goal_verifier"`）、`llm_hints.py`（`source="llm_hints"`）、`probes.py`（`source="probe"`）进入 `safe_stream` 前包裹 `usage_scope`。

#### Sink 注册与派发
- `UsageSink = Callable[[UsageRecord], Awaitable[None] | None]`
- `register_usage_sink(sink: UsageSink) -> Callable[[], None]`：注册全局 sink，返回用于注销的 `unregister` 函数（幂等）。支持多 sink 共存（例如同时挂本地账本和下游计费 sink）。
- `emit_usage(record: UsageRecord)`：在 `zenagent/providers/registry.py` 的 `safe_stream` 中触发：
  - **触发时机**：当 `safe_stream` 即将 `yield` 终态事件（`event.type in ("done", "error")`）或异常兜底产生 `_terminal_error` 时，构造 `UsageRecord` 并派发。
  - **过滤规则**：若某次失败调用所有 token 均为 0 且 `cost_total == 0` 且 `stop_reason in ("error", "aborted")`，**不记入**账本（避免网络超时重试产生大量全 0 噪音行）；只要有非零 token 消耗（例如中途断流或 `aborted` 前已产生部分 usage）或 `stop_reason` 为正常结束，均派发记录。
  - **异常隔离与异步执行**：遍历已注册 sink；同步 sink 在 `try/except Exception` 中执行，异步 sink `await` 也在 `try/except Exception` 中执行（失败仅 `logger.warning`，绝不抛出中断 `safe_stream`）。

### 3.2 内置本地账本与历史回填

#### 存储位置与格式
- 默认目录：`~/.zenagent/usage/`（遵循 `zenagent.project` / 配置根目录约定，支持通过环境变量或参数覆盖，方便测试隔离）。
- 文件按本地自然月分片：`~/.zenagent/usage/YYYY-MM.jsonl`，每行一条 `UsageRecord` 的紧凑 JSON。
- 写入方式：append-only（`open(..., "a", encoding="utf-8")`），单行 `< 1KB`，配合线程锁（进程内）保证换行完整。
- 挂载时机：Zen Agent 桌面端 RPC server、CLI/TUI runtime 启动时（如 `runtime_assembly.py`）自动注册全局默认的 `JsonlUsageLedger` sink（去重防重复注册）。纯 SDK 嵌入（下游 `novel-vibe-v2` / `zen-bot` 仅导入 `Agent` 时）**不默认写本地账本**，由下游自行决定注册自己的计费 sink 或显式挂载 `JsonlUsageLedger`。

#### 历史会话一次性回填（Backfill）与去重（工程决策）
- 标记文件：`~/.zenagent/usage/.backfill.json`（记录已回填的版本号、完成时间、截断时间戳与导入计数）。
- 触发时机：首次通过全局账本查询接口读取数据时，若尚未存在 `.backfill.json`，则执行一次性回填，将所有 `all_session_dirs()` 下的历史 `.jsonl` 中的 `AssistantMessage` 转换为 `UsageRecord`（`source="session_backfill"`，按消息自身 `timestamp` 归入对应月份分片），完成后写入 `.backfill.json`。
- **防双倍统计策略**：由于 `JsonlUsageLedger` 在 runtime 启动后即开始实时写入，为避免“先实时对话几天、后首次打开 Usage 页”导致的重叠双算，回填截断时间 `cutoff_ms` 取**现有账本中最早一条非 backfill 实时记录的 `timestamp_ms`**（若账本尚无实时记录，则取当前时间戳）；回填仅导入 `message.timestamp < cutoff_ms` 的历史消息（并在同一毫秒边界按 `(session_id, timestamp_ms, model)` 去重）。回填完成后写入标记，后续不再重复扫描。

### 3.3 聚合口径与 RPC 协议

#### 聚合口径（全部基于本地时区自然日 `YYYY-MM-DD`）
- **Token 总量**：`total = input + output + cache_read + cache_write`（与现有 `zenagent/usage.py` 一致）。
- **顶部 4 项概览指标**（覆盖全部历史账本）：
  1. `total_tokens`：历史累计 Token 总数。
  2. `peak_day_tokens` + `peak_day_date`：单日最高 Token 数及对应日期。
  3. `current_streak_days`：截至今天（含今天；若今天尚无使用但昨天有使用，可按常见习惯决定：若今天 > 0 从今天往前连续计，否则若昨天 > 0 从昨天往前连续计，还是严格含今天——这里明确采用**严格连续定义：今天有使用则从今天起往前连续有 token 的天数，今天为 0 则当前连续天数为 0**，与截图中的“0 天 / 31 天”一致）。
  4. `longest_streak_days`：历史最长连续有使用（`daily_tokens > 0`）的天数。
- **Token 活动热力图（近 1 年，即截至今天的 52/53 周按日矩阵）**：
  - 后端返回近 365 天（或补齐到完整周起止的约 371 天）的每日数组 `daily_activity: [{ date, tokens, calls }]`。
  - 前端在热力图卡片右上角支持三种视图切换：
    - `每日`：格子深浅映射当日 Token 量（分 5 档：0 档灰底 + 4 档分位蓝/主题强调色）。
    - `每周`：同一周（7 天）共享该周总量的色阶，hover 提示该周汇总与当日数值。
    - `累计`：格子深浅映射截至当日的累计 Token 增长曲线（便于观察累计阶梯）。
- **时间范围切换（`近 7 日` / `近 30 日`）**：
  - 后端一次性返回足够覆盖 30 天（或按请求参数 `days: 7 | 30` 返回，推荐一次返回近 30 天按日×模型的明细 `daily_by_model`，前端切换 7/30 日瞬间响应零额外 RPC 请求）。
  - **每日 Token 趋势图**：按日期补零生成连续 7 天或 30 天横轴，每个出现过的模型一条平滑曲线（若模型过多，前 N 个 Top 模型单独成线，其余归为 `Other` 或按总量排序展示）。
  - **模型用量明细**：展示在当前选定时间范围（或增加「全部」选项，默认跟随 `近 7 日 / 近 30 日`）下，各模型的：模型名、调用次数（`calls`）、Input、Cache 读/写（`cache_read` / `cache_write`）、Output、总 Token（及占比进度条）。按总 Token 降序排列。

#### RPC 协议扩展（工程决策）
- **保留现有会话级 `usage` op 不动**：`_chat.py` 中已存在 `"usage": OpSpec("usage", NoFields, {"usage": Field(ref("Usage"))})`，且 `host.py` 将其归入 `SESSION_ADDRESSED_KINDS` 用于返回当前活跃会话用量。为避免破坏现有线协议契约，且保证桌面端在**未打开任何项目/会话时**也能正常查看全局历史统计，不在 `_chat.py` 改造 `usage`。
- **新增 Host 级 `usage_stats` op**：在 `zenagent/cli/rpc/protocol/_host.py` 新增宿主级 `usage_stats` op（支持可选参数 `days: int`，默认 `30`），在 `zenagent/cli/rpc/host.py` 的 host 级路由中通过 `asyncio.to_thread` 异步聚合账本并返回结构化结果（overview、daily_activity、daily_by_model、models）。
- **CLI / TUI 兼容边界（工程决策）**：本期保留现有 `zenagent/usage.py` 中的 `collect_usage(paths)`、`zenagent usage` CLI 及 TUI `/usage` 行为不变，不改变 `--since` 按文件 mtime 过滤的既有语义与单测；新账本读写与时间序列聚合独立封装在 `zenagent/usage_ledger.py`（或同级新模块）中，后续需要时再统一 CLI/TUI 数据源。
- 运行 `scripts/gen_rpc_ts.py` 同步更新 `desktop/src/rpc/wire.gen.ts`，并在 `desktop/src/dev/` 下补充 browser dev mode 的 mock 数据，确保 `pnpm dev` / Playwright E2E 可直接预览与测试。

### 3.4 桌面端 ECharts 封装与 Usage 设置页

#### 1. 通用 `<EChart />` 组件（`desktop/src/ui/charts/EChart.tsx`）
- 在 `desktop/package.json` 新增 `echarts` 依赖。
- 按需注册 `echarts/core` 模块（`LineChart`、`GridComponent`、`TooltipComponent`、`LegendComponent`、`CanvasRenderer`；后续 Agent 图表 tool 可按需扩展其他图表类型）。
- **主题感知**：通过读取 `document.documentElement` 计算后的 CSS 变量（文字色、次级文字色、网格分割线色、表面背景色、边框色、字体家族），自动适配 `zen / vscode / github / tokyonight` × `light / dark` 主题，并在 `theme` / `themeId` / `fontScale` 变化时实时更新图表样式。
- **自适应**：内置 `ResizeObserver` 监听容器尺寸变化自动 `chart.resize()`，组件卸载时安全 `dispose()`。

#### 2. Settings 导航与页面布局（`desktop/src/ui/pages/UsageSettings.tsx`）
- 在 `desktop/src/ui/pages/settingsNav.tsx` 新增 `usage` 标签页（归入 `system` 或 `preferences` 组，放在显眼位置，配置中英文 `i18n` 文案及搜索关键词），在 `SettingsPage.tsx` 中 `lazy` 加载 `UsageSettings`。
- 页面从上到下分为 4 个区域（完全遵循 Lumen CSS 变量体系，不写死颜色/圆角/间距字面量，确保通过 `lint:tokens / lint:radius / lint:scales`）：
  1. **顶部概览条（Summary Card）**：4 列等宽卡片，带竖向细分隔线：
     - `累计 Token 数`（智能格式化，如 `1.2 万` / `64.1 亿` / 英文 `1.2K` / `6.4B`，hover 显示精确数字）
     - `峰值 Token 数`（副标题或 tooltip 显示峰值日期）
     - `当前连续天数`
     - `最长连续天数`
  2. **Token 活动热力图卡片（Activity Card）**：
     - 标题「Token 活动」+ 右上角分段切换 `每日 | 每周 | 累计`。
     - 52~53 列 × 7 行圆角方格（轻量 CSS Grid，像素级还原截图质感），底部显示 1 月 ~ 12 月标签，hover 弹出轻提示（日期 + Token 数 + 调用次数）。
  3. **时间范围栏 + 每日 Token 趋势图卡片（Trend Card）**：
     - 独立行左侧「时间范围」，右侧分段切换 `近 7 日 | 近 30 日`。
     - 卡片内使用 `<EChart />` 渲染平滑多系列折线图，顶部自定义或 ECharts 图例（圆点 + 模型名，支持点击显隐某条曲线），底部日期刻度，hover 显示全模型当日数值 tooltip。
  4. **模型用量卡片（Model Breakdown Card）**：
     - 标题「模型用量」，表格/列表展示每个模型的：颜色圆点 + 模型名、调用次数、Input、Cache（读/写）、Output、总 Token（及占比条），默认按总 Token 降序。
- **空状态与加载态**：无历史数据时展示简洁空状态提示；首次回填加载时展示轻量骨架/loading 态，并提供手动刷新按钮（或每次切入 Usage 页自动请求最新数据）。

---

## 4. 留给实现阶段决定的细节（What's Left to the Builder）

以下细节无需提前锁定，由实现计划与编码阶段结合具体代码上下文决定：
- `UsageRecord` 序列化字段命名细节及 `.backfill.json` 的精确 schema。
- 月度账本读取的内存缓存策略（例如按 `(month_file, mtime, size)` 缓存已聚合的日统计，避免重复解析历史月份）。
- 热力图 4 档色阶的具体阈值算法（如按非零日子的四分位数或对数分桶）及趋势图 Top N 模型的上限值（如前 6~8 个模型）。
- 桌面端 i18n key 命名、图标挑选与响应式窄屏下的卡片折行细节。
- 单元测试、RPC 契约测试与前端组件/E2E 测试的具体用例划分。
