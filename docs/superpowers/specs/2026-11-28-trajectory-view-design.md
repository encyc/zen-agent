# Trace 视图（对话栏 chat / trace 双 tab）设计

日期：2026-11-28
状态：待批准
规模：项目级（后端采集 2 处 + 时间戳精度 1 处 + wire 1 处 + 新前端视图 1 套 + tab 状态 1 个）

## 意图与为什么

对象是**本机多发的那类对话**：一次 run 跑歪了，用户要看它到底发生了什么；
以及几轮之间跑得贵不贵、慢在哪。今天 zen 的对话视图是「流」，回答不了这两个问题：
用户能看见工具卡片，但看不见**请求序号、逐请求 token、起止时刻、以及整段 run 的
时序形状**。

做成 dsh Trajectory 那个深度：会话视图环里的第二个 tab（chat / trace），
主体是**一张 turn-aware 事件账本** + 顶部**固定的三车道时序总览**。不是独立窗口。

为什么现在做：dsh 的这套视图已经把「看得出问题」的形态验证过了，而 zen 的数据
（视图快照 + side-channel 记录）已够投影出九成，缺口只有三个采集点。

## 调研：dsh 到底做了什么（读的是真源码，不是印象）

dsh 的 trace 页是 `@deepseek-ai/dsh-client-ui-trajectory`（从
`/Applications/DeepSeek Harness.app/Contents/Resources/app.asar` 抽出，含完整
TSX 源码）。它的形态：

- **不是独立页面**，是会话视图环里的一个 tab，和 Chat 并列，同一会话两种看法。
- **账本（ledger）**：一行一条记录，`#序号 + 类型标签（system/user/assistant/
  tool/subtool/compacted）+ 正文 + 耗时`；按 turn → step → call 三级分组，各级可独立
  折叠；工具栏提供「全部 turn / 全部 call / 全部 subtool」三个折叠开关 + 搜索。
- **时序总览（timeline）**：50px 高、三车道（input / model / tools）、Chrome
  Network 风格。Assistant 的 span 拆成 **TTFT 段 + decoding 段**；拖选区间按
  「任一时刻活跃」过滤账本，滚轮缩放时间域，右键拖拽平移，右键单击清除选区。
  四种投影模式：`sequence`（等宽，按操作序）/ `duration`（等宽，按记录时长）/
  `time`（真实时间，压缩空闲）/ `actual`（真实时间，含空闲）。
- **inspector**：点行开右侧面板，看 token usage、duration、Input / Output /
  Timing 分页，原始 JSON 参数与结果。
- **虚拟行**：长历史初始只取尾部 50 个节点，向上加载更早的页，只挂载可见行窗口。

被明确记为 dsh 已知限制的两条，本设计同样接受：**进行中的记录不编造耗时**
（live 行只显示开始标记，不显示一个正在增长的数字）；**时间轴选择是本地状态，
没有深链**。

## 现状（读代码得到的，不是猜的）

### 已具备的素材

| 账本需要的 | zen 现状 |
|---|---|
| 每条记录的起始时间 | `TranscriptView.timestamp`（**整秒**）、`ToolCallView.started_at`（`time.monotonic()`，仅 live） |
| 每条的耗时 | `MessageView.duration_ms`、`ToolCallView.duration_ms` |
| 逐条 token | `MessageView.usage`（`Usage` 完整四段 + cost） |
| 工具参数/结果/成败 | `ToolCallView` 全套（`args`/`result_text`/`status`/`is_error`/`diff`/`details`） |
| run 边界与终止原因 | 落盘 `run_start`/`run_end`（termination、turns、duration_ms），`transcript` 结果里**没有透出** |
| 重试 / 压缩 / 回退 | 落盘 `retry`/`compaction`/`branch` 记录 |
| 卡片状态机 | `running`/`ok`/`error`/`interrupted`/`timed_out`（`settle_tool_status`） |

### 三个缺口（决定后端改动的全部范围）

1. **时间戳精度**：`timestamp` 全部由 `int(time.time())` 产生（26 处调用点，
   `types.py:134/153/181/203` 的 `to_json` 只是原样透传）。整秒不足以画时序。
2. **没有 TTFT**：全仓 grep 无 first-token 采集。dsh 那个「span 拆两段」的招牌
   效果今天做不出来。现有 `duration_ms` 是**整段**消息时长，不是 TTFT。
3. **没有 per-request 记录**：dsh 以「第 N 次请求」编号、带累计 token；zen 以
   message 为行。这是**行粒度**决定的，不是数据缺失。

### 时间戳改毫秒的真实影响面（查过的）

- `to_json` / `from_json` / 视图 / 导出**全是透传**，没有算数逻辑。
- 前端 `chatStore.ts:279,298` 只把 `view.timestamp` 存进节点；全前端**没有一处
  渲染它**（`.timestamp` 的 grep 命中全是 git worktree / commit 的时间）。
- 侧栏会话列表的时间用**文件 mtime**，不是消息时间戳，不受影响。
- 故：改毫秒在后端是一处常数变更，前端零改动。

## 目标

1. 对话栏顶部出现 chat / trace 双 tab，**按会话记忆**当前 tab。
2. trace 页 = 固定时序总览 + 可虚拟化的账本 + 行内 inspector。
3. 时序图能真实反映：请求编号、TTFT/decoding 拆段、工具耗时、空闲间隙。
4. 拖选区间过滤账本；滚轮缩放；右键平移/清除。
5. 进行中的记录**不编造耗时**。
6. 老会话可用：精度退化为秒级，不报错、不空屏。

## 非目标

- 不做深链/分享链接（dsh 也没有）。
- 不做跨会话对比（那是另一个产品，账本是单会话的）。
- 不把 `--trace <path>` 那条 JSONL 路径接进来（它是显式开关的另一份数据，
  与本视图重复；本设计走会话视图投影）。
- 不做 subagent 的独立轨道（subagent 的行以普通 tool 出现；`SubagentTranscript`
  已有自己的面板）。
- 不改 TUI。

## 反目标（做到了也算失败）

- **trace 视图自己成为一份可 drift 的数据副本**。它必须是纯投影：同一个会话
  快照，两个视图读同一份数据。任何「trace 自己维护一份时间线状态、跨快照累积」
  的做法都是反目标。
- **为一个视图改动对话流的渲染路径**。chat 视图一行都不该因为本特性而变。
- **时序图在数据不足时编数**。缺 TTFT 就没有 TTFT 段，缺起点就不画 span。

## 约束

- **wire 是单一真源**：`zenagent/cli/rpc/protocol.py`；`desktop/src/rpc/wire.gen.ts`
  是生成物，绝不手改；`scripts/gen_rpc_ts.py --check` 在 `scripts/check.sh` 里把这条钉死。
- **LOC 门禁**：单文件 800 行封顶（`scripts/check_architecture.py`）。dsh 的
  `TrajectoryTable.tsx` 是 139KB / 单文件——**这个规模在本仓不可接受**，必须拆。
- **目录型文件按条目计**：i18n 目录有独立的条目预算。
- **不引入新依赖**：虚拟化、时间轴手势全部手写（desktop 现有依赖已够）。
- **桌面壳跨平台**：没有任何 macOS 专有假设。

## 方案

### 被考虑并否掉的两条

- **B｜独立 trace 文件（`--trace` 增强）**：需要自己定位文件、tail 跟随、与会话
  对齐时间轴，且与 transcript 管线重复一份数据。否。
- **C｜后端新建持久事件日志 + 回放分页**（dsh 原生形态）：等于为 trace 建一条与
  会话平行的数据管道（写入、回放、分页、一致性），量级是 A 的数倍且重复。
  否——它的收益只有「历史会话也能看原始事件」，而快照投影已经覆盖。

### 选中：A｜快照投影 + 三处采集补齐

核心判断：**zen 的 `views` 快照本身已经是比 dsh 原始事件日志更耐久的形态**——
它已经把事件组装成业务记录（工具卡带状态、消息带 usage）。dsh 需要事件日志是因为
它要投影的东西（TTFT、逐请求）不在它的投影快照里；zen 只缺三样，补齐即可。

改动分五块，彼此不共享文件：

#### 1. 时间戳改毫秒（后端，常数级）

- 所有 `timestamp=int(time.time())`（26 处）换成毫秒（`round(time.time() * 1000)`）。
  涉及 `types.py` 的四个消息类、五个 provider 的 `AssistantMessage(...)` 构造、
  `loop.py`/`agent.py` 的输入消息、`session.py` 的 header `createdAt` 与
  `append_meta` 的默认戳。
- **`RECORD_VERSION` 保持 1**。理由（reviewer 查出来的）：它守的是**信封形状**，
  且 `session.py:627` 对 `version > RECORD_VERSION` 会**告警**。把它升到 2 会让
  每个新会话在老版本客户端里弹一条「会话版本更新」警告，而这只是精度变化、
  形状没变。精度由**量级判定**表达，不需要版本号。
- **读侧按量级归一**：> 1e11 视为毫秒，否则视为秒并乘 1000。老会话读出来自动
  归一，不需要迁移、不需要逐处判版本。
- 精度损耗如实记录：老会话的记录归一到毫秒后**低位全 0**，时序图上表现为
  同秒内事件重叠——这是已知且接受的降级。
- **不受影响的三处**（reviewer 逐一确认过）：侧栏会话列表的 `created_at`/
  `updated_at` 来自 `SessionInfo`（文件 mtime，`_views.py:161` 注释写「unix
  seconds」），与消息时间戳无关；TUI 目录下**零处**引用 `timestamp`；
  `export.py` 不引用。

#### 2. TTFT 与工具 wall-clock 起点（后端，两处采集）

- `AgentEvent` 增加两个可选字段（`first_token_at: float | None`、
  `started_at: float | None`，毫秒 epoch）：
  - 在 `loop.py:244` 那条 `message_start` 处打点——那里是**首个** `message_update`
    之前，`saw_message_start` 由 false 翻 true 的分支。首个 delta 的时间即 TTFT 起点。
  - `tool_execution_start` 时补 `started_at` wall-clock（现在 `views.py:625` 存的是
    `time.monotonic()`，不可落盘）。
- **TTFT 精度口径**：TTFT = first_token_at − 该消息的 turn 起点。turn 起点用
  `turn_start` 事件的 wall-clock，需一并记录；老会话没有这个值，TTFT 段不画。
- 两者都落进会话（消息行 / `tool_start` 记录），使**历史回放也有**。
- **顺带对齐一处既有口径不一致**（reviewer 查出来的）：`session_meta.py:78`
  与 `:84` 的 `_started_at` 是 `time.monotonic()`，但算出的 `duration_ms` 是
  **时长**（不是时刻），本身可落盘、无需改。真正要改的是**起点时刻**——
  `run_start` 记录只有 `append_meta` 盖的 `timestamp`，它就是墙钟起点，够用。
- **新记录类型 `tool_start`**：现在只有 `tool_end`（`records.py:69`），起止两端
  各一条才能回放工具区间。它是**新增 kind**，须同时加进 `KINDS`
  （`records.py:94`）。注意 `keep_for_rewrite`（`records.py:325`）对
  `TOOL_END` 有专门放行，`tool_start` 要一并放行，否则 transcript 重写时
  起始记录会被静默丢掉、只剩结束端。
- **run 记录已经在会话文件里**（reviewer 确认）：`SessionMetaRecorder`
  （`session_meta.py:71-92`）在 `agent_start`/`agent_end` 落 `run_start`/`run_end`，
  retry 走 `make_retry_recorder` 落 `retry`。所以 trace 载荷不需要新写记录，
  只需把已有的透出。

#### 3. wire：`transcript` 增加 `trace` 侧载荷（后端 1 处 + 生成）

- `_chat.py:336` 的 `transcript` OpSpec 增加
  `trace: Field(ref("TracePayload"), optional=True)`，与现有 `compactions`
  同样的「透传落盘记录」姿态。
- `TracePayload` = `{ runs, retries, branches }`，形状在 `_views.py` 里声明，
  `gen_rpc_ts.py` 生成 TS。
- **为什么不塞进 `views`**：视图是渲染数据，run/retry 是账本的**分组骨架**；
  混进 `views` 会让 chat 视图也背上它，而 chat 一行都不该变。
- **分页的坑（reviewer 查出来的）**：`transcript` 支持 `limit`/`before` 分页，
  但 `trace` 载荷**不参与分页**——它是一次性全量透传。理由：run/retry 是骨架，
  分页切片会让骨架与账本行错位。代价是超长会话的载荷略大；当前 `records`
  总量在单会话里是有界的（run/retry/branch 都是低频记录），可接受。

#### 4. 前端：tab + 投影 + 视图（新代码，不改 chat）

- **tab 状态**：`sessionPath → 'chat' | 'trace'` 的小 store（多 session 分栏下每个
  pane 各记各的），默认 `chat`。放在 `desktop/src/state/viewMode.ts`。
- **投影层**（纯函数，可单测）：`desktop/src/trace/project.ts`
  输入 = `views` + `trace` 载荷，输出 = `TrajectoryTurn[]`（turn → group → cell）。
  **不持有状态、不跨快照累积**。这是反目标的直接落点：投影是纯函数，
  没有地方可以 drift。
- **时间轴投影**（纯函数）：`desktop/src/trace/timeline.ts`
  四种模式与 dsh 一致；`sequence` 是默认。每条 cell 产出 `{start, end, lane, kind, isError}`。
- **视图**：`desktop/src/ui/trace/` 下按 dsh 的解剖拆文件，**每个都远低于 800 行**：
  - `TraceView.tsx` — 组合（toolbar + timeline + ledger 的布局与选中状态）
  - `TraceToolbar.tsx` — 模式开关、三级折叠、搜索
  - `TraceTimeline.tsx` — 三车道总览 + 拖选/缩放/平移手势
  - `TraceLedger.tsx` — 虚拟化行列表
  - `TraceRow.tsx` / `TraceRowHeader.tsx` — 单行与分组头
  - `TraceInspector.tsx` — 右侧详情面板
- **虚拟化**：手写窗口化（现有 `transcriptWindow.ts` 已有同类原语，复用其思路），
  不引依赖。
- **不做 subtool 层级**：zen 没有 dsh 的嵌套 PTC 调用，cell kind 只到
  `tool`，保留 `subtool` 的位置但不产生。

#### 5. 时间戳精度的前端归一（只一处）

`desktop/src/rpc/` 里加一个 `normalizeTimestamp(value)`，在
`buildNodes` 入口统一调用。理由：老会话是秒、新会话是毫秒，**归一必须在一个
地方发生**，否则每个消费者各判一次，迟早不一致。

## 交互细节（照 dsh，逐条）

- 默认投影 `sequence`：等宽，按操作序，最能看清「一共发生了多少事」。
- 拖选区间：过滤账本到「任一时刻活跃的记录」，区间太窄时自动扩到最小可选宽度。
- 滚轮缩放时间域；右键拖拽平移；右键单击清除。已在最左时左边缘自动平移。
- 点击时间轴上的 span = 选中对应账本行并滚到它。
- 点击时间轴空白 = 聚焦最近的记录。
- 工具栏三个折叠开关互不干扰（turn / call / subtool 各自全折或全展）。
- 搜索：跨折叠命中，命中行高亮，时间轴上命中的 span 也标记。
- 向上滚出已加载窗口 = 暂停跟随尾部；回到底部自动恢复跟随。
- **live 行**：只显示开始标记，不显示正在增长的耗时（照 dsh 的已知限制）。

## 已知降级（写下来，验收时对着看）

- 老会话：秒级精度，同秒内事件在时序图上重叠；无 TTFT 段（画整段）。
- 老会话的工具卡：`started_at` 为 `None`，时序图上该工具**不画 span**，
  账本行仍显示 `duration_ms`。
- 进行中的工具/消息：无耗时（不编）。
- 跨会话对比：不做。
- **undo / retry / compact / fork 之后**：`keep_for_rewrite` 有意丢弃
  `run_start`/`run_end`/`retry`（`records.py:325` 的既有契约，理由见其
  docstring：被截掉的那段不该再声称自己的事件）。所以 trace 账本在重写过的
  会话里**看不到这些边界**，账本退化为「没有 turn 骨架的平铺列表」。
  这是既有的数据契约，不是本特性引入的 bug；若要保留，须另行决定（见「留给
  实现者」）。

## 留给实现者的判断

- 虚拟化的窗口大小与 overscan 的具体取值（照 `transcriptWindow.ts` 的既有惯例：
  初始 15 / 稳态 60 / 每步 40，可直接沿用）。
- 三种投影模式下「最小可选区间」的具体算式（dsh 用的是
  `min(域长, 全时长 / span 数)`，可直接沿用）。
- inspector 的 tab 顺序与默认页。
- 单元格正文的截断长度与 hover 展开策略。
- 折叠状态的默认值（全展开 / 只展开当前 turn）。
- 「重写过的会话是否保留 run 边界」：见已知降级的最后一条。倾向不改既有契约。

## 已定：tab 的落点

`App.tsx:302` 有两条渲染路径——单会话走 `ChatView`，多会话（≥2 pane）走
`SessionPanes`，每个 pane 里是 `PaneView`。

**决定：两条都加**，复用同一个 `ViewModeTabs` 组件。理由：只给单会话加会让
多分栏下没有 trace 入口，同一功能在两种布局下行为不一致，比多一条 tab 条的
视觉密度更糟。分栏里 tab 条随 pane 宽度自适应（窄 pane 只留图标）。

## 验收

- 新会话（毫秒落盘）：时序图能分辨同一秒内的多个工具调用。
- 老会话（秒级落盘）：不报错、不空屏，退化为上述已知降级。
- 对话流视图（chat tab）在本特性合并前后**行为零变化**。
- `scripts/check.sh` 全绿，含 wire 生成物无 drift、LOC 门禁、i18n 目录条目预算。
- 投影与时间轴两个纯函数有单测，覆盖：四种投影模式、缺失 TTFT、缺失起点、
  空会话、单记录、跨 turn 边界。
