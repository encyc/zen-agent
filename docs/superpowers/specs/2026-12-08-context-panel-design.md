# Desktop 上下文洞察（Context Panel）设计

- **日期**：2026-12-08
- **状态**：待审批（Draft）
- **范围**：`zenagent`（prompt block 文本、`ContextGuard` 裁剪统计、上下文 journal 记录、RPC）+ `desktop`（右栏 Context tab）
- **前置依赖**：无

---

## 1. 背景与意图

[dsh-context](https://github.com/bowenliang123/dsh-context) 把「上下文窗口里有什么、它是怎么变成这样的」做成了可读界面：当前组成条、逐请求时间线、可展开的浏览器、压缩/注入/切换事件、跨会话洞察与多 Agent 编队。它是 DSH 的插件——host 半是 Cordis 插件、client 半是 34.7k 行 React，声明依赖 DSH 的 `sessionProjections`、V4 会话日志和 client slots。它接不进 zen-agent 的运行时（没有 Cordis、没有 DSH 会话格式、没有那套 client slot），这一点已在方案讨论中确认。

zen-agent 已经有的底座比想象中多：

- `zenagent/app/context.py::ContextReport` 已把 prompt 切成 system / AGENTS.md / skills / extensions / plan / mode / tools / session 切片，字符精确、token 估算、按模型窗口算占比；TUI 侧栏有堆叠条，桌面输入框有占用环。
- 每条 `AssistantMessage` 已落盘 `usage`（input/output/cache/cost）与 `provider`/`model`/`timestamp`；本地 usage 账本与桌面 Usage 页已覆盖跨会话用量。
- 会话 JSONL 只追加、带 `compaction` 边界与 `run_start/run_end/retry/mode/tool_start/tool_end` 旁路记录；`Session.load` 已经把这些记录当作 side-channel 收集、不参与消息回放；trace 视图已有运行骨架。

**真正的缺口只有一条：每次 provider 请求的上下文快照没有被持久化。** 现在的 `ContextReport` 只描述「此刻」；压缩把哪些内容换成了摘要、裁剪丢了哪几轮、技能是哪一步注入的，都没有可回看的数据。时间线和浏览器因此无从渲染。

本设计选择**内建**（方案 B）：在桌面右栏加一个 Context tab，数据来自新加的 per-request journal；不接 dsh-context 原包，也不做运行期插件宿主（方案 C 留给未来）。

### 为什么不能只改 desktop

纯前端可以从 transcript 反推「每一步之前有多少条消息、估算多少 token」，但有三件事它做不到：

1. **裁剪（`naive_overflow_prune`）只作用于请求副本**，`state.messages` 不动，前端看到的 transcript 与模型实际收到的 prompt 不是同一份；
2. **系统提示词的块级归因**（skills 8k / AGENTS.md 3k / extensions 1k）只在渲染时存在，事后无法从消息反推；
3. **实测值与估算值的对应关系**（provider 报的 `input` 与哪一次请求、哪一版 prompt 对应）需要请求级记录。

所以本设计包含一次很小的内核改动（旁路 record + 裁剪统计 + block 文本），其余全部在 RPC 与桌面。

---

## 2. 目标、非目标与反目标

### Goals

1. **逐请求可回看**：每次 provider 请求一条 step，含组成切片、消息数、实测 prompt token、pruned 标记、模型与窗口。
2. **当前请求可解释**：面板顶部展示当前组成条与切片明细；系统块、工具定义可展开到条目级（块文本按上限快照）。
3. **桌面内建、零配置**：右栏新 tab，跟随主题与宽度，中英文案齐全；旧会话优雅降级。
4. **不改变既有语义**：新记录被回放/导出/继续忽略；TUI、headless、ACP 的现有行为不变；headless 也会写 journal。
5. **体积可控**：frame 按 hash 去重，step 精简（约 300–500 B/步），大文本只存一次并设上限。

### Non-Goals（本次不做）

- 不接 dsh-context 原插件；不做运行期 UI 插件加载（方案 C）。
- 不做跨会话洞察页（KPI/热力图/技能与工具账本）——Usage 页已覆盖用量侧，context 侧后续再加。
- 不做多 Agent fleet / 协作时间线；子 Agent 各自写自己的 journal，父面板不聚合。
- 不做 File Activity / 命令执行卡片（需要从工具参数推导，v1.1）。
- 不改变压缩/裁剪算法、阈值或触发条件。
- 不引入真实分词器；切片仍是估算，只有总量用 provider 实测值。
- 不回填旧会话的 context 历史（没有真实请求明细，回填出来的时间线是编造的）。

### Anti-Goals

- **journal 绝不能影响主链路**：任何计算/写盘异常都被吞掉，不改变 run 的结果、时延与事件顺序。
- **不按请求重复落大文本**：系统提示词/工具定义只在 frame 变化时写一次；超出上限宁可省略文本，也不把 session 文件撑大。
- **不破坏回放**：新记录不带 `role` 字段，`Session.load` 只把它们收进 `records`，绝不进入消息流；`/export` 与 `read_session` 不受影响。
- **不拖慢首屏**：ContextPanel 与 ECharts 走现有懒加载；不新增轮询定时器。

---

## 3. 方案选型

### 3.1 接入方式（已讨论）

| 方案 | 做法 | 结论 |
| --- | --- | --- |
| A. 原样接 dsh-context | 在 zen-agent 内嵌 Node/Cordis 宿主、DSH 会话/投影契约与 Web 客户端，两套 agent 共享一份会话 | 成本高于重写，弃 |
| **B. 内建 Context tab + journal** | host 侧落 per-request 快照，client 侧右栏 tab | **采用** |
| C. 运行期插件层 | 扩展 API 增加 `register_ext_rpc`，桌面运行期加载 slot bundle，再把 B 封装成可安装插件 | 未来规划，不在本期 |

### 3.2 数据来源（B 内部）

| 方案 | 做法 | 取舍 |
| --- | --- | --- |
| B1. 纯前端重建 | 打开面板时从 transcript 反推每步组成 | 零内核改动；但裁剪、块级归因、实测对应全部失真，压缩后尤其假 |
| **B2. per-request journal（采用）** | 每次请求写一条精简 step；prompt/tools 按 hash 写 frame | 一次小内核改动；历史真实、可解释、体积可控 |
| B3. 独立 sidecar 文件 | 在会话旁写 `.context.jsonl` | 与 fork/undo/rename/清理生命周期脱钩，额外一致性问题；JSONL 已有 side-channel 机制，没必要 |

### 3.3 UI 入口

| 方案 | 取舍 |
| --- | --- |
| **右栏 tab（采用）** | 会话内、可全屏、与 Files/Memory 同构；窄宽度下需要紧凑布局 |
| 独立 Insights 页 | 更适合跨会话；对单会话洞察是绕路，且与 Usage 页职责重叠 |
| 扩展 trace 视图 | trace 已承载时序，塞入组成会互相干扰；且 trace 是只读回放，不适合实时刷新 |

结论：会话内右栏 tab；跨会话洞察另立页面，不在本期。

---

## 4. 详细设计

### 4.1 记录模型

两类新记录，均通过 `Session.append_meta` 写入（fsync、best-effort、`append_meta` 已吞 `OSError`）。都带 `"v": 1`，为未来格式演进留位。

#### `context_frame`：一次请求的「静态帧」

系统提示词与工具定义在多次请求间通常不变，按内容 hash 去重，每个会话每个版本只写一次。

```json
{
  "type": "context_frame",
  "v": 1,
  "at": 1765200000000,
  "hash": "9f2c1ab34d5e6f70",
  "prompt_version": "2026-12-08.1",
  "prompt_chars": 18422,
  "tools_tokens": 13120,
  "blocks": [
    {"id": "system.identity", "group": "system", "chars": 2100, "tokens": 512,
     "cache_class": "stable", "version": "2026-12-08.1", "text": "You are ..."},
    {"id": "skills", "group": "skills", "chars": 4210, "tokens": 1830,
     "cache_class": "session", "version": "2026-12-08.1", "text": "<skills>..."}
  ],
  "tools": [
    {"name": "bash", "tokens": 420},
    {"name": "read", "tokens": 260}
  ],
  "texts_omitted": false
}
```

- `group` 在写入时用 `app/context.py::_group_for` 的同一套规则固化进记录，未来改分组不会改写历史。
- `blocks[].text` 上限：单块 8 KB，整帧 96 KB；超限的块只留 `id/group/chars/tokens` 并置 `texts_omitted: true`（或该块 `truncated: true`），面板显示「块过大，未快照内容」。
- `tools` 每项是 `estimate_tool_tokens([tool])`；名称与 token 落盘，schema 文本不落（需要时按名称从当前工具目录回看，v1 不展示）。
- `hash = sha256(prompt_text + "\x00" + json(tools 的 name/description/parameters))` 取前 16 位十六进制。

#### `context_step`：一次 provider 请求

```json
{
  "type": "context_step",
  "v": 1,
  "step": 7,
  "at": 1765200000000,
  "model": "deepseek-chat",
  "window": 128000,
  "frame": "9f2c1ab34d5e6f70",
  "mode": "ask",
  "slices": {"system": 1200, "agents": 800, "skills": 4600, "extensions": 0,
             "plan": 0, "mode": 0, "tools": 13120, "session": 45000},
  "messages": {"count": 18, "tokens": 45000},
  "usage": {"input": 64000, "output": 900, "cache_read": 0, "cache_write": 0, "cost": 0.0123},
  "prompt_tokens": 64000,
  "measured": true,
  "pruned": {"turns": 2, "messages": 6, "tokens": 7800}
}
```

- `step`：会话内单调递增（1 开始），由 recorder 从存量记录数 + 1 得出；resume 后续写。
- `slices`：该请求的**自包含**切片估算（group → tokens），用来画时间线；frame 只负责详情文本，丢了也不影响时间线。空组可省略，读取端补 0。
- `messages.count` / `tokens`：**经 `transform_context`（含 rewind 与裁剪）之后实际携带的**消息数与估算——由 `ContextGuard` 在 transform 末尾记录（见 4.2），不靠 `state.messages` 反推，所以 rewind 与 prune 都不会失真。**不含** system。
- `prompt_tokens`：实测 prompt 大小——`usage.input`（Anthropic 另加 `cache_read + cache_write`），与 `context_occupancy(usage) - usage.output` 同源；`measured=false` 表示该次调用没有 usage（错误/中止），此数为 0。面板时间线用这个数，当前组成卡沿用 `status.context_used`（含上一条 output，代表下一次请求的占用），两者在 UI 上分别标注。
- `pruned`：`null` 表示本次请求没有触发第一层裁剪。
- 不写 `duration`/`output` 精度之外的派生值；时间线需要的 delta 由客户端算。

#### 体积

- frame：每版本 10–60 KB（上限 96 KB），一个会话通常 1–3 个版本。
- step：约 300–500 B；500 步 ≈ 250 KB。RPC 默认最多返回 500 步，超出置 `truncated`。

#### 回放与兼容

- `Session.load` 的判定是「`role` 不在记录里且 `type` 是字符串」→ side-channel，收进 `records`、不进消息流；新记录符合该形状，旧版本 zen-agent 读到也会自然忽略。
- `records.open_session`/`branch_window`/`compaction` 逻辑不识别新类型，行为不变。
- `/export` 与 `read_session` 只看消息，不受影响。

### 4.2 采集点与不变量

#### 新增 `zenagent/app/context_journal.py::ContextJournalRecorder`

在 `runtime_assembly._attach_agent_and_subscribers` 中订阅（紧跟 `SessionMetaRecorder`，此时 `guard.on_event` 已先订阅，`guard.last_usage` 是新鲜的）：

```python
class ContextJournalRecorder:
    def __init__(self, runtime): ...
    def __call__(self, event: AgentEvent) -> None: ...
```

事件处理：

| 事件 | 动作 |
| --- | --- |
| `turn_start` | `pending = {step: next_step(), at: event.started_at, mode: runtime.mode}` |
| `message_end`（assistant） | `pending.usage = message.usage`；`pending.model = message.model`（错误消息也可能有 usage） |
| `turn_end` | 读 `runtime.prompt_report` + `agent.tools` → 取/写 frame；读 `guard.last_request`（消息数/估算/裁剪）；写 step；清 pending |
| `context_compacted` | 不额外写；压缩记录已由 `compact.py` 落盘，下一步的 `messages.count` 自然下降 |
| `agent_end` | 清 pending（异常/中止时不留半条） |

- `step.slices` 的构造：`frame.blocks` 按 `group` 汇总 + `frame.tools` 合计 → `tools` + `guard.last_request.tokens` → `session`；frame 写失败时 step 仍有切片，时间线不空。
- 起始时从 `runtime.session.records` 扫出已有 frame hash 与最大 step，供 resume 去重与续号；`session` 被切换（new/fork/undo）时通过 `get_session` 在每次事件重新解析（与 `SessionMetaRecorder` 同构），并按 session path 重置「已见 frame / 下一步」两组内存状态。
- 整个 `__call__` 包 `try/except Exception`；记录构造/写盘失败只 `logger.warning`，绝不上抛。
- **不修改** `state.messages`、事件顺序、`agent_end` 载荷；recorder 是只读观察者。

#### `ContextGuard.last_request`

`_transform_context` 先做 rewind 投影、再调 `guard.transform`，所以 guard 的输入已经是 rewind 之后的请求；在 guard 里记录「结果请求」的规模与裁剪量，正好覆盖两种投影：

```python
@dataclass(frozen=True)
class PruneStats:
    turns: int
    messages: int
    tokens: int      # before_est - after_est（system 恒定，差值即被丢消息的估算）

@dataclass(frozen=True)
class RequestStats:
    messages: int            # 实际携带的消息数（不含 system）
    tokens: int              # 这些消息的估算
    pruned: PruneStats | None

class ContextGuard:
    last_request: RequestStats | None = None

    async def transform(self, messages):
        before = estimate_prompt_tokens(messages)
        result = await naive_overflow_prune(messages, self.context_window, self.last_usage)
        pruned = None
        if len(result) < len(messages):
            pruned = PruneStats(
                turns=_count_user_turns(messages) - _count_user_turns(result),
                messages=len(messages) - len(result),
                tokens=max(0, before - estimate_prompt_tokens(result)),
            )
        body = result[1:] if result and isinstance(result[0], SystemMessage) else result
        self.last_request = RequestStats(
            messages=len(body),
            tokens=estimate_prompt_tokens(body),
            pruned=pruned,
        )
        return result
```

- 每轮请求都会覆盖，recorder 在 `turn_end` 读到的就是这一次请求的统计。
- `turns` 用「user 消息数差」近似整轮数（`naive_overflow_prune` 本身就是按整轮丢的）。
- `estimate_prompt_tokens` 多跑一到两次（O(字符数)），相对一次 provider 调用可忽略；若在意，可让 `naive_overflow_prune` 顺带返回它已算过的估算值（实现者决定）。

#### `RenderedBlock.text`

`zenagent/prompts/__init__.py` 的 `RenderedBlock` 增加 `text: str = ""`；在 `_render_system`、`_block`、`compose_system` 的 override/app_base/context/skills/memory/extensions/extension.sections/mode 分支以及 `app/embedding.py` 的构造处填入已渲染文本。

- 这是唯一一处 prompt 层改动；`chars/tokens/version/cache_class` 与既有 golden 不受影响（golden 比较文本与块元数据，新增字段不参与比较）。
- 内存代价：每次 prompt 构建多持有约一份块文本，量级与已持有的 `RenderedPrompt.text` 同阶，可接受。

#### 修正：分组的三个盲区

`app/context.py::_GROUPS` 与 `_group_for` 目前会漏掉三类块，导致它们在侧栏/面板里只能落进 `other`：

- `auto_mode`（auto 模式的模式提示，块 id 不在 `mode_note` 前缀下）；
- `memory_index`（项目记忆索引，没有任何分组）；
- `extension.<name>`（命名扩展段；`extensions` 组只匹配匿名的 `extensions` 块，`extension.` 前缀不匹配）。

本设计把 `_GROUPS` 的第三列改为**前缀元组**，一次修正三处、且不产生重复 group 条目：

```python
_GROUPS = (
    ("system", "system prompt", ("system.",)),
    ("agents", "AGENTS.md", ("context_files",)),
    ("memory", "project memory", ("memory_index",)),
    ("skills", "skills", ("skills",)),
    ("extensions", "extensions", ("extensions", "extension.")),
    ("plan", "plan note", ("plan_mode",)),
    ("mode", "mode note", ("mode_note", "auto_mode")),
)
```

`_group_for` 对元组内任一前缀命中即可；`build_context_report` 的 entries 循环仍按 group id 走一次，不会重复。连带改动：

- `zenagent/cli/tui/labels.py` 增加 `"memory": "tui.context.memory"`；
- `zenagent/i18n/{zh,en}.py` 各加一条 `tui.context.memory`（「项目记忆」/“project memory”）；
- `tests/test_app_context.py` 若断言切片集合（目前只断言 system/agents 缺席与 tools/session 在场），需补 memory 分组用例；
- 这是对现有侧栏的**修正**：以前 auto 模式提示、项目记忆与命名扩展段不可见或混入 other；修正后它们各归其位。

### 4.3 口径：估算与实测

- **切片 token**：沿用 `estimate_text_tokens` 启发式（4 拉丁字符/token、CJK 约 1 字/token），与现状一致；UI 一律带 `≈`。
- **总量**：Now 卡用 `status.context_used`（`context_occupancy`：上一次 prompt + 其 output，代表下一次请求将要携带的量）；时间线每步用 `context_step.prompt_tokens`（该次请求的实测 prompt）。两处都明确标注「实测/估算」。
- **百分比**：一律以模型窗口为分母（与 `ContextReport` 文档一致），不是「已用中的占比」。
- **residual**：`prompt_tokens - Σ切片` 归入 `other (generation/overhead)`，与现有 `ContextReport` 的 `other` 同义；RPC 在返回前补这一项，客户端不各自算。

### 4.4 RPC

沿用 `transcript` 的会话寻址方式（连接绑定当前会话；无常驻会话时走磁盘读取），新增两个只读 op。

#### `context_steps`

请求：无字段（会话由连接决定）。

返回：

```text
available      BOOL                  # 是否存在 journal 记录
window         INT
model          STRING
steps          list<ContextStep>     # 最多 500
events         list<ContextEvent>    # 最多 500
truncated      BOOL (optional)
```

`ContextStep`（wire，字段沿用仓库的 snake_case 约定）：

```text
step           INT
at             INT
model          STRING
window         INT
mode           STRING
prompt_tokens  INT      # 实测 prompt（input + Anthropic 的两个 cache 桶）
measured       BOOL     # false = 该次调用没有 usage（错误/中止）
message_count  INT
message_tokens INT
slices         list<ContextSlice>    # 复用现有 shape：id/label/tokens/pct（chars 置 0）
pruned         PruneWire | null      # turns/messages/tokens
```

`ContextEvent`：

```text
kind           "compaction" | "prune" | "mode" | "model" | "skill"
at             INT
step           INT | null
tokens_before  INT | null            # compaction
tokens         INT | null            # prune 回收量
reason         STRING                # manual / auto / auto_mid_run
mode           STRING | null
model          STRING | null         # 新模型
name           STRING | null         # 技能名
```

事件推导（读取时聚合，不额外落盘）：

- `compaction` ← 现有 `{"type":"compaction","tokensBefore","reason","kept"}` 记录；
- `prune` ← 每步的 `pruned`；
- `mode` ← 现有 `{"type":"mode","mode"}` 记录；
- `model` ← 相邻 step 的 `model` 变化（首步不报）；
- `skill` ← 从 session 消息里 `ToolCall.name == "read_skill"` 的 `arguments["name"]`（工具记录只存了名字，没有参数；消息里有完整参数）。消息事件与 step 没有稳定的对应关系，`step` 置 `null`，面板按时间落点展示。

#### `context_step_detail`

请求：`step INT`。返回：

```text
step           INT
slices         list<ContextSliceDetail>
frame          FrameWire | null     # 引用 context_frame，含 blocks/tools
```

`ContextSliceDetail` = `ContextSlice` + `items: list<ContextItem>`：

```text
id             STRING      # "system" | "agents" | "skills" | "tools" | "session" | ...
label          STRING
tokens         INT
pct            FLOAT
items          list<ContextItem>
```

`ContextItem`：

```text
kind           "block" | "tool" | "messages"
id             STRING      # block id / 工具名 / "messages"
label          STRING
tokens         INT
chars          INT | null
text           STRING | null   # block 文本（受上限）；tool/messages 为 null
truncated      BOOL | null
```

- 旧会话（无 frame/step）返回 `available: false` + 现有 `status.context`，面板显示「历史从本版本开始记录」。
- 所有返回字段走现有 wire 生成器（`scripts/gen_rpc_ts.py`），不手写 TS 类型。

#### 协议接线点

- shapes：`zenagent/cli/rpc/protocol/_views.py`（`ContextStep`、`ContextEvent`、`ContextSliceDetail`、`ContextItem`、`FrameWire`）。
- OpSpec：`zenagent/cli/rpc/protocol/_chat.py`，跟 `transcript` 同组。
- handler：`zenagent/cli/rpc/ops_session.py`（常驻会话）+ `zenagent/cli/rpc/host.py::_session_unserved`（磁盘会话，参照 `_disk_transcript`）。
- 生成：`python3 scripts/gen_rpc_ts.py` → `desktop/src/rpc/wire.gen.ts`；协议快照测试同步更新。

### 4.5 桌面端

#### 入口

- `desktop/src/ui/rightbar/RightPanel.tsx` 的 `TOOL_TABS` 增加 `{ kind: 'context', label: 'panel.context', Icon: ActivityIcon }`，body 增加 `if (activeTab.kind === 'context' && allowedBuiltinSet.has('context')) return <ContextPanel width={effectiveWidth} />`。
- `ContextPanel` 懒加载（`lazy(() => import('./ContextPanel'))`），与 Files/Memory 一致。
- i18n：`desktop/src/i18n/messages.ts`（zh/en 同一 key）新增 `panel.context` 及卡片文案；跑 `desktop/tests/i18nKeys.test.ts` 与 `scripts/check_i18n.py`。

#### 面板布局（右栏 244–360px，可全屏）

```text
┌ Context ──────────────── 64.2k / 128k · 50%  [实测] ┐
│ ████████████░░░░░░░░░░░░  组成条（含 free 段）        │
│ system 1.2k · skills 4.6k · tools 13.1k · session 45k │
│                                         [展开全部]   │
├ 时间线 ──────────────────────────────────────────────┤
│  (ECharts 堆叠柱：system/tools/messages/other)        │
│  ── 实测 prompt 折线 ──   ✕ 压缩  ▲ 裁剪             │
│  [点选某一步]                                        │
├ 第 7 步 · deepseek-chat · 18 条消息 ─────────────────┤
│  system    1.2k  ▸                                   │
│  skills    4.6k  ▸   （展开 → 块列表，点块看文本）     │
│  tools    13.1k  ▸   （展开 → 工具名 + token）        │
│  session  45.0k  ▸   （展开 → “18 条消息 ≈ 45k”）     │
├ 事件 ────────────────────────────────────────────────┤
│  ✕ 12:31 自动压缩 80k → 12k，保留 12 条              │
│  ▲ 12:35 裁剪 2 轮 / 6 条 ≈ 7.8k                     │
│  ⇄ 12:40 模型 deepseek-chat → glm-5.3                │
│  ◆ 12:41 加载技能 brainstorming                       │
└──────────────────────────────────────────────────────┘
```

- **Now 卡**：复用 `status.context.slices`（实时），堆叠条 + 图例（top 4，可展开全部）；`≈` 标注估算值；free 段显示窗口余量。切片标签由客户端按 `id` 查一张**字面量**映射表（`Record<string, MessageKey>`，与 TUI 的 `_CONTEXT_KEYS` 同构；不要用模板字符串拼 key，否则 `MessageKey` 类型与 i18n 校验都会失配），服务端返回的 `label` 只作兜底。
- **时间线卡**：`EChart` 堆叠柱，x 为 step 序号，series 为 system/tools/messages/other（估算），叠加一条实测 `prompt_tokens` 折线；`markLine` 标压缩/裁剪；点击柱子选中 step。窄宽度隐藏轴标签，全屏展开。
- **Step 卡**：选中 step 的切片列表；展开切片调 `context_step_detail` 拉条目（懒加载、按 step 缓存）；block 条目点开显示文本预览（`max-height` + 滚动，截断标记）。
- **事件卡**：按时间倒序（或跟随选中 step 高亮）；kind 图标 + 时间 + 摘要；空态文案。
- **刷新**：挂载时拉 `context_steps`；订阅 `useStatusStore` 的 `context_used` 与 `turn_ms`（每个完成的 turn 都会更新）变化，500ms 防抖后重拉，不做定时轮询；`agent_end` 后立即重拉一次。
- **空态**：`available=false` 时只显示 Now 卡 + 一行说明；无 ECharts 数据时显示占位，不渲染空图。
- **样式**：只用现有 tokens/radius/motion 规范，新增 CSS module 过 `lint:tokens`/`lint:radius`/`lint:motion`/`lint:scales`。

#### 纯函数与测试

新增 `desktop/src/ui/rightbar/contextModel.ts`（无 React、无 RPC）：`buildTimelineOption(steps, events)`、`sliceRows(report)`、`eventLabel(event)`、`percentLabel`。node 测试直接覆盖这些变换。

### 4.6 生命周期与边界

- **新会话**：第一次请求写 frame + step 1；面板实时可见。
- **resume**：recorder 先从 `session.records` 恢复已见 frame 与已用 step 数，不重写 frame、不重号；新 step 从存量 `context_step` 条数 + 1 继续，保证同一文件内单调。
- **fork/undo/branch**：记录随文件走；branch 只标记 cut，旧 step 仍留在文件里，新 step 继续递增，时间线按文件顺序展示（分叉点可见）。v1 不合并历史分支。
- **重试**：一次逻辑 turn 只写一条 step（最终成功的请求）；被吞掉的失败尝试仍在 `retry` 记录里，不单独成 step。
- **压缩**：`compaction` 记录保留；后续 step 的 `messages.count` 下降，时间线出现断崖，事件卡可见原因与回收量。
- **裁剪**：只影响该次请求；step 的 `pruned` 记录丢掉的轮数/消息数/估算 token，state 不动。
- **记录顺序**：step/frame 是旁路记录，可能落在被描述的 assistant 消息之前（消息由异步 append 落盘）；读取端只按 `type` 聚合，不依赖行位置。
- **子 Agent**：子会话有自己的 runtime/session，各自写 journal；父面板只读父会话（Fleet 另做）。
- **headless**：在 `runtime_assembly` 同一订阅点接线，`zen -p` 也写 journal；纯 SDK（只 `Agent`）不挂 recorder，不写。
- **非主链路调用**：`compact`、`title`、`btw`、`goal_verifier` 等第二个 provider 调用点不进 journal（它们不携带主会话上下文窗口），仍由 usage 账本覆盖。
- **旧会话**：`available=false`，只显示 Now；无回填。
- **隐私**：frame 里的块文本与 transcript 同属会话文件的信任边界（会话文件本来就是明文），`/export` 与 RPC 只对本地客户端开放；上限是体积控制，不是脱敏。若未来会话文件要外发，需要在导出侧统一处理，而不是本面板。
- **失败**：任何异常只 warning；`append_meta` 已吞 IO 错误；`agent_end` 清理 pending，不留半条记录。
- **会话切换**：通过 `get_session` 每次解析，与 meta recorder 一致。

---

## 5. 测试与验收

### Python

- `tests/test_context_journal.py`：
  - frame 按 hash 去重（同 prompt 两次请求只写一条）；
  - step 字段（count/tokens/usage/pruned）、step 递增、resume 续号；
  - `ContextGuard.last_request`（消息数/估算/裁剪量；触发与未触发；每轮覆盖）；
  - `RenderedBlock.text` 填充与 golden 不回归；
  - 写盘失败/构造异常不影响 run（monkeypatch 抛 `OSError`）；
  - `Session.load` 忽略新记录、`/export` 不含新记录。
- `tests/test_app_context.py`：分组修正（`auto_mode`→mode、`memory_index`→memory、`extension.<name>`→extensions），以及 `_GROUPS` 前缀元组不产生重复条目。
- `tests/test_tui_context.py` / i18n：`tui.context.memory` 在 zh/en 两套目录与 labels 映射中存在。
- `tests/test_rpc_context.py`：op 形状、磁盘回落、500 步截断、`available=false`、事件推导（compaction/mode/model/skill/prune）。
- 协议测试：`gen_rpc_ts.py` 产物与快照一致；`tests/test_rpc_protocol.py` 更新。

### Desktop

- `desktop/tests/contextModel.test.ts`：时间线 series、事件映射、百分比/截断格式。
- 组件测试：Now/Step/Events 渲染 mock 帧；空态；防抖刷新（fake timers）。
- `desktop/tests/i18nKeys.test.ts` + `python3 scripts/check_i18n.py`；样式 lint。
- e2e（可选）：打开会话 → 点 Context tab → 看到组成条与时间线；压缩后出现事件。

### 验收口径

1. 一次带压缩的会话：时间线出现压缩断崖，事件卡显示 `tokens_before` 与原因；
2. 触发裁剪的会话：step 标 `pruned`，`messages.count` 小于同轮 state 消息数；
3. 旧会话：只显示 Now 与说明，不编造历史；
4. 全程 `zen -p` 产物、TUI 行为、`/export` 与改动前一致。

---

## 6. 分期与工作量

| 阶段 | 内容 | 估时（单人） |
| --- | --- | --- |
| M1 | `RenderedBlock.text`、分组修正（含 TUI label/i18n）、`ContextGuard.last_request`、`context_frame`/`context_step` 记录与 recorder、单测 | 2–3 天 |
| M2 | RPC 两个 op、磁盘回落、wire 生成、协议测试 | 1–2 天 |
| M3 | 桌面 Context tab：Now + 时间线 + 事件 + 空态 + i18n | 3–4 天 |
| M4 | Step 明细/条目展开、block 文本预览、缓存与防抖 | 2 天 |
| M5 | 组件测试、样式 lint、e2e 冒烟、文档 | 1–2 天 |

合计约 **9–13 个工程日**。后续（不在本期）：File Activity / 命令执行、跨会话洞察页、Fleet、TUI `/context` 增强。

---

## 7. 留给实现者的决定

- 时间线的 series 分组（`system/agents/skills/extensions/plan/mode` 是否合并成 `system`；建议合并，避免 8 色）与配色；
- step 上限 500、frame 上限 96 KB 的具体数值（用真实会话调）；
- 事件卡是否跟随选中 step 过滤（建议跟随 + 「全部」开关）；
- ECharts 在 360px 下的轴/图例取舍（建议隐藏图例、tooltip 全量）；
- 是否在 v1 就做「点消息跳到 transcript」（建议 v1.1，先做计数）。

---

## 8. 风险与缓解

| 风险 | 缓解 |
| --- | --- |
| 启发式 token 在中文上偏差大 | 切片只用于归因，总量用实测；UI 明确 `≈` |
| 会话文件增长 | frame 去重 + 文本上限；step 精简；压测 500 步 |
| prompt 块文本改动影响 golden | 新增字段有默认值，golden 只比文本与元数据；回归全量跑 |
| 分组修正改变侧栏切片集合 | 只新增 memory 组、把原本漏掉的块归位；同步更新 `test_app_context` 与 TUI label/i18n 测试 |
| 压缩后 history 断崖被误解为 bug | 事件卡显式标注「压缩回收」；tooltip 给出原因 |
| 桌面 360px 放不下 | 紧凑模式 + 全屏；图例可折叠 |
| 子 Agent 记录混淆 | recorder 绑定各自 runtime/session；面板不聚合 |
