# 累计三层 Harness：Coding → Bot → Swarm 的渐进设计

这份文档回答一个问题：**怎样一层一层长出一个"累计式"的 agent harness**——第一层 coding，第二层 bot，
第三层 swarm，每一层都把下面一层当作不变的契约来用，而不是去改它。ZenAgent 是贯穿全文的例子，
包括它在顶层走错的三段路。

> 基线：`main` @ `656948e4`（2026-12-21）。约定同其余内核导读：只写符号名、不贴行号；行为以测试为准
> （`tests/bot/`、`tests/swarm/`、`tests/test_layering.py`）。

## 0. 导读：什么叫"累计"

三层不是三个产品，也不是三种模式，而是**同一个内核被复用了三次**。每往上一层只新增一个维度：

| 层 | 回答的问题 | 新增的维度 | 在 ZenAgent 里 |
|---|---|---|---|
| Coding | 一个 agent 怎样可靠地行动 | ——（基础：循环、工具、上下文、会话） | `zenagent/agent/` · `zenagent/providers/` · `zenagent/tools/` · `zenagent/app/` · `zenagent/cli/` |
| Bot | 同一个 agent 离开终端、没人盯着时，怎样可靠地行动 | **入口与时钟**：渠道消息、定时触发 | `zenagent/bot/` |
| Swarm | 多个 agent 在同一个仓库里同时干活，怎样互不踩脚 | **人数与地盘**：N 个 worker，每人一块隔离的工作区 | `zenagent/swarm/` |

判断一层是不是"累计"的，只有两条检验：

1. **拿掉检验**：把这一层整段删掉，下一层的内核契约和既有行为一行不改（协议版本号可以 +1）。
2. **加层检验**：加上这一层，下一层的内核契约不改；下层最多新增**参数化接缝**（比如 `AgentProfile`），
   不新增"认识上层概念"的分支。

顺序也不是随意的：每往上一层，离"有人在屏幕前"就更远一步。coding 层的人就在终端前；bot 层的发起者
可能是一条群消息或一个定时器，没人在看；swarm 层有 N 个 agent 同时写同一个仓库。先把"没人看"的安全
做实，再做"很多人同时动手"的隔离，每一层只需要面对一种新的风险。ZenAgent 实际的路不是这样走的——
顶层先试了三次，都没站稳；它们留下了什么，见第 3 节。

### 三层在依赖图里的位置

七层主线见[架构总览](../architecture.md)。这里补上 `zenagent/bot/`、`zenagent/swarm/`、
`zenagent/subagent/` 三个包在图上的位置。箭头是 import 方向，只守一条规则：**上面只 import 下面，
绝不反向**。

```
cli/  → bot/  → app/ → tools/ → agent/ → providers/ → types/events
cli/  → app/                  五个前端直接装配 app，不经过 bot
app/  → swarm/ → subagent/    两者都在 agent/ 之上、与 tools/ 并列
```

第一行是七层主线，后两行是它没画出来的两条边。`bot/` 和 `swarm/` 因此落在 `app/` 的**两侧**，
但两者的差别不在"谁更高"，而在**谁装配谁**：

| | `zenagent/bot/` | `zenagent/swarm/` |
|---|---|---|
| import 方向 | `bot/` → `app/`：`zenagent/bot/gateway.py` 从 `zenagent.app` 取 `prepare`，从 `zenagent.app.runtime.slot_registry` 取 `SlotRegistry` | `app/` → `swarm/`：`zenagent/app/swarm_wiring.py`、`zenagent/app/chat.py` |
| 反向 import | 0 处；import `zenagent.bot` 的只有 `zenagent/cli/` 下 3 个文件 | 0 处 |
| 谁装配谁 | bot 装配 app：`_default_slot_factory` 调 `prepare()`，把 app 及以下装成一个栈 | app 装配 swarm：`ChatController.__init__` 构造 `AppSwarmBridge`，挂在 `runtime.swarm` |
| 角色 | 宿主——和 REPL、TUI、RPC 一样，是又一个前端 | 协议库——挂在会话上的一组能力 |
| 为什么在这一侧 | 渠道 SDK 与 YAML/Schema 依赖在可选组 `[bot]` 里，内核不能依赖可选件 | 不引入任何第三方依赖，可以放进内核 |
| 钉住它的测试 | `test_app_never_imports_bot`、`test_bot_never_imports_cli` | `test_swarm_never_imports_app_or_cli` |

运行时看，bot 的栈同样是从 `app/` 往下装起来的，和五个前端走的是同一条 `prepare()`。"累计"说的是
概念上的叠放；落到依赖图上要分清两件事：**谁 import 谁**是静态事实，由 `tests/test_layering.py` 钉死，
**谁调 `prepare()`** 是运行时事实。swarm 是被 app 装上去的零件，bot 是自己动手装配的宿主。

## 1. 先立不变量，再谈分层

每加一层，下面五条被打破的机会就多一层，所以它们先于任何一层存在。这不是先验设计出来的，而是
2026-12-18 一次全面架构评估（[评估报告](https://github.com/encyc/zen-agent/blob/main/docs/reviews/2026-12-18-architecture-assessment.md)）从缺陷里
归纳出来的：

| 不变量 | 在内核里的形态 | 为什么每加一层都要重申 |
|---|---|---|
| 失败不伪装成功 | `StreamFn` 永不抛异常；工具永远返回 `is_error` 结果；run 的 `termination` 与 provider 的 `stop_reason` 分开记 | 没人盯着时，"半截成功"没人看得见；多 agent 时，一个 worker 的失败会被当成完成 |
| 会话是所有权边界 | 会话文件单写者；作业、子代理、审批、取消按 session / run 归属 | 上层会造出许多"像会话的东西"（bot 会话、worker、委派子轮），每个都必须有且只有一个所有者 |
| 状态改写是原子的 | JSONL 只追加；压缩块带提交标记 | 上层各有自己的状态库，崩溃点更多 |
| 外部输入不能自行提权 | 内核没有权限概念，策略在 harness；后台结果按不可信数据投递 | 渠道消息、工具输出、别的 agent 的帖子，全是外部输入 |
| 架构事实源唯一，门禁检查新代码 | 分层测试、import 图、结构预算、协议契约测试 | 每加一个包，都要先回答"它在哪一层、谁能 import 它" |

第 6.3 节把这五条逐层对了一遍。

## 2. 第一层：Coding——让一个 agent 可靠地行动

### 2.1 从最小闭环开始，每个里程碑都真实使用

第一份设计（[2026-10-29](https://github.com/encyc/zen-agent/blob/main/docs/superpowers/specs/2026-10-29-zenagent-design.md)）把第一版拆成四个里程碑，
每个都以"真实用一次"为验收：

- **M1 内核可见**：数据模型、一个 provider 适配器、最小 loop、headless 入口——对着真实模型跑通
  "问一句、流式答完"。
- **M2 工具闭环**：工具协议、读写与 bash、权限门——`-p "在 /tmp 建个文件"` 端到端成功。
- **M3 交互式**：REPL、流式渲染、中断、steering、会话持久化与 resume。
- **M4 打磨**：上下文压缩、grep / glob、`--json`、录制 fixture。

原文的要求是"每个里程碑结束停下来真实使用，把摩擦记下来再进下一个"。同一天的反目标里还有一条：
"为了通用性引入抽象层（基类继承树、插件注册机制、依赖注入容器）"。所以第一层不是靠预留抽象长大的，
而是把能力一件一件接线在 `agent/` 旁边——MCP、skills、子代理、自动化、goal——loop 不为其中任何一个
改一行。

顺序值得抄：**先让一次请求可信（事件契约），再让它能动手（工具契约），再让它活得久（会话），最后才谈
扩展。**

### 2.2 契约先于功能

内核的几条契约，逐条看"上层靠它得到了什么"：

| 契约 | 落点 | 上层靠它得到什么 |
|---|---|---|
| `StreamFn` 永不抛异常 | `zenagent/providers/registry.py` 的 `safe_stream` | 上层永远不用 `try/except` 包一次 run；bot 与 swarm 只看 `agent_end` |
| 取消是协议内的状态，不是异常 | `zenagent/events.py` 的 `AbortToken`、`Aborted` | 可以只打断一个 worker 当前的等待，而不污染它的长期状态 |
| 工具永远返回结果，调用与结果一一配对 | `zenagent/agent/tool_exec.py`、`zenagent/agent/protocol.py` | 任何一层加工具，都不必担心弄崩 loop 或留下悬空调用 |
| `approval` 是声明，不是强制 | `AgentTool.approval`（read / write / exec） | bot 的降权和 swarm worker 的审批，复用同一张声明表 |
| 所有工具结果过同一套预算 | `zenagent/agent/result_budget.py`、`zenagent/agent/artifacts.py` | N 个 agent 同时回帖，也撑不爆任何一份上下文 |
| 后台结果按不可信数据投递 | `zenagent/agent/background_result.py`（`BackgroundResultSource`、`_defang`） | 子代理、bot、worker 的输出进入父上下文时，走同一条防注入路径 |
| 读过的字节才能改 | `zenagent/tools/read_state.py`、`zenagent/agent/active_run.py` | 同进程多个会话时，"读过"的许可不串门 |

### 2.3 一份内核，多个前端：把装配收成一条路径

`zenagent/app/` 是 REPL、headless、JSONL RPC、Textual TUI、ACP 五个前端共用的装配与状态层。装配入口
只有一个：`zenagent/app/runtime/bootstrap.py` 的 `prepare()`，顺序固定为 broker → `Runtime.bootstrap` →
`ChatController` → `AppServices` → commands。它的 docstring 记着为什么要收：四份装配已经漂移过一次，
只有 RPC 把 `read_only` 传进了权限门。

确认弹窗、`ask` 处理器这类交互回调不算装配——它们属于拥有那块界面的前端。UI 无关也不是口头约定：
`tests/test_layering.py` 禁止 `app/` import `zenagent.cli`，也禁止 import argparse、textual、rich、
prompt_toolkit。

这一步是后面两层能"累计"的前提。**只要装配还有第二份，上层迟早长出第三份。**

### 2.4 所有权边界：slot、session、run

- **slot**：`zenagent/app/runtime/slot_registry.py` 的 `SlotRegistry` 管常驻运行时的 LRU 顺序。它不设容量
  上限——"a slot exists because someone opened a session… The machine — not a constant — decides how many
  runtimes fit"；也不构造运行时、不 import RPC——"Move policy here, not the protocol."。抽出来的目的写在
  docstring 里：让别的宿主（a daemon, a bot, a test double）复用，而不是再抄一份 RPC 宿主。
- **session**：`zenagent/app/sessions/lease.py` 的 `SessionLease` 保证一个会话文件只有一个写者（进程内
  登记表加跨进程文件锁）。
- **run**：`zenagent/agent/active_run.py` 给每次 run 一个身份，"读过哪些文件"这类 per-run 状态按它隔离——
  同一个进程服务多个会话时，一个会话里的读取不能许可另一个会话里的盲写。

### 2.5 权限与审批是接缝

`zenagent/app/permissions.py` 的第一句是 "The kernel has no permission concept on purpose"。策略全在
harness：

- 模式只有三档 `plan` / `ask` / `auto`（`zenagent/app/modes.py`）。
- `PermissionGate` 负责分类与判定；`PermissionBroker` 负责交互确认（注入 confirm 回调；"always" 授权
  按目标记，shell 命令只认精确匹配）。
- `zenagent/app/approval_router.py` 的 `ApprovalRouter` 是跨常驻 slot 的待审批登记表，用类型化的登记
  取代请求 id 前缀运算。
- `ask` 工具的处理器每个 Runtime 一份（`runtime.ask_handler`），由当前前端安装；headless 没有界面时
  降级成"按最保守的选项继续"，而不是卡死。

上层两次都插在同一个接缝上：bot 把 broker 的 confirm 回调接到渠道卡片上；swarm 用 `scoped_approval_agent`
给审批打上 worker 的名字。

### 2.6 为上层留接缝——但等真实消费者出现再加

| 接缝 | 何时、为谁而加 | 上层怎么用 |
|---|---|---|
| `AgentProfile`（`zenagent/app/runtime/agent_profile.py`） | 下游产品与具名子代理需要"换人格、换工具面、换模型"；它是"装配里角色的一半"，通用旋钮留在 `RuntimeOptions` | bot：`BotSpec` 映射到它；swarm：worker 继承主会话的工具策略 |
| `SlotRegistry` | RPC 宿主需要多项目常驻，2026-12-02 从宿主里抽出 | bot：每个 bot 会话一个常驻 slot |
| `ZenAppSpec`（`zenagent/app/runtime/app_spec.py`） | v0.20.0：下游不 fork 就能发布自己的产品 | 给了 `BotSpec` 一个先例——一份声明式清单映射到 `AgentProfile` + `RuntimeOptions` |
| `RuntimeOptions.no_default_model`、`AgentProfile.skill_dirs`、`AgentProfile.mcp_servers_allow` | bot 需要显式模型、额外技能目录、按名放行 MCP server | 没选模型的 bot 报"尚未选择模型"，而不是静默用目录里的第一个 |
| `zenagent/subagent/` 一等子系统 | 2026-12-14：把 worktree、看门狗、工具策略、存储从旧的 `task` 工具里抽出来 | swarm 复用 `create_isolated_worktree`、`child_allowed`、`wrap_worktree_gate`、`sanitize_resumed_messages` |

### 2.7 让架构成为事实

第一层最后一件产品不是功能，是门禁：

- `tests/test_layering.py`：按 AST 扫 import（函数内的延迟 import 也算真边），每个新包一条规则；
- `scripts/import_graph.py`：运行期 import 图必须 0 个环；
- `scripts/check_shape.py`：结构预算，量类表面积、函数复杂度、TS 导出面和环。它取代了旧的行数上限，
  理由是 "file length was a proxy for coupling, and the proxy trained the cheapest compliance path to be
  editing JSON"；
- `tests/test_rpc_contract.py`：Python 的请求种类与桌面的 `REQUEST_KINDS`、两侧的 `PROTOCOL_VERSION`
  双向钉住，类型由 `scripts/gen_rpc_ts.py` 生成、不手改；
- prompt golden：`compose_system` 的输出按字节钉死，任何一层想让系统提示词"顺便长一点"都会变红。

### 2.8 进入第二层之前的检查清单

- [ ] 一次 run 的失败只有一种呈现方式（事件或 `is_error` 结果），没有上层需要捕获的异常
- [ ] 所有前端走同一条装配路径；新增一个前端不需要复制装配
- [ ] 每个常驻运行时、每个会话文件、每次 run 都有唯一所有者
- [ ] 审批能被"换一个界面"接走：confirm 回调与 `ask` 处理器属于前端，不属于内核
- [ ] 新增能力只接线、不改 loop；分层与环有测试守着
- [ ] 每个里程碑都停下来真实用过，而不只是测试通过

## 3. 弯路：第三层试了三次才站稳

这一节讲顶层三次没站稳的尝试。它们都在 bot 层之前；第三次的 ADR 与后来 swarm 的设计文档，都把前两次
的删除当作起点。

### 3.1 taiji（2026-11-07 → 11-10）：叠在旁边的编排层

一个带回滚的 Supervisor、一组 dispatch board RPC、自己的 worker 传输层。三天后整段删除（`6f605f11`，
91 个文件、−10,020 行）。后来复盘时它的一个细节被反复提起：taiji 有一道真正的工具门——协调者被从
工具集里摘掉 `edit_file` / `write_file`（`ROUTER_EXCLUDED_TOOLS`），"协调者不动手"是机制，不是措辞。

### 3.2 zen fleet + swarm 房间（2026-11-10 → 11-25）：把编排做成了模式

工作区有了三种模式 coding / zen / swarm：角色 manifest、房间、只追加的任务表、消息预算、共用的
Supervisor 与 dispatch 控制面、四族 wire、两张配置表，桌面上一整套 store 与页面。删除它们的
[设计文档](https://github.com/encyc/zen-agent/blob/main/docs/superpowers/specs/2026-11-25-coding-only-design.md)给出的理由不是"功能没做完"：

> zen 与 swarm 不在 kernel 里，它们叠在 RpcHost 的 slot 体系之上，各自带来一套并行的所有权模型……
> 一个"模式"实际是两套 mini-OS，和 coding 的唯一交集是都跑在 `Agent` 上。删它们不是删功能开关，
> 是拆掉第二套内核。

后来那份 ADR（3.3 节）还记了一个退化：zen 重写时丢掉了 taiji 的工具门，只留下提示词里的一句"不要
亲自实现具体任务"。**纪律从机制退化成社会契约，只用了一个版本。** 删除落在 `5cece7d0`（97 个文件、
−14,203 行），随后发布 0.15.0，"一个会话，一个 agent"。

### 3.3 swarm 作为动词（2026-12-11 → 12-13）：方向对了，次日撤下

第三次尝试先写了一份 ADR（`a2d477e8`，现存于备份分支 `backup/pre-revert-d115f46d`）。它问对了问题——
"上一版为什么必须被整个删掉"——并给出十二条决策，其中几条直接活到了今天的实现：

- **动词，不是模式**：`/swarm` 不改变会话的任何有状态事实。"没有状态 = 没有所有权问题"。
- **命令即授权，不是命令即执行**：命令只负责在紧接着的一轮里把 swarm 工具挂进工具集，分解与派工
  由模型决定。
- **主 agent 就是协调者**，不新增 router 身份——router 是一个新的所有权实体，要占 slot、要拆。
- **协调者不动手要落成工具门**，不能只写提示词。
- **"谁的审批就写谁的名字"**：worker 的审批送到人的审批面，并带 worker 归属。
- **合并只 merge 不 rebase，冲突即停**；启动时主 checkout 必须干净，不静默 stash。

其中有两条在最终版里被放宽了："动词没有状态"——现在的 swarm 有消息板与成员转录；"授权只活一轮"——
现在的工具一直挂到 `/swarm close` 才卸载（切走会话时暂时卸载，切回来恢复）。放宽的边界见下面的教训 4。

实现在 2026-12-12 合入 main（`d115f46d`），次日被整体撤下：main 回到 0.21.1（`702f1c71`），这批提交
只保留在备份分支上。**仓库里没有留下撤下原因的记录。** 能确定的只是此后三件事的顺序：12-14 子代理
成为一等子系统（[设计](https://github.com/encyc/zen-agent/blob/main/docs/superpowers/specs/2026-12-14-subagent-architecture-design.md)里写明"当前目标
基线 `main`（`v0.21.1`）中已不存在 `zenagent/app/swarm/`"）；12-16 bot 层落地；12-20 swarm 以独立的
薄包重做，并在设计里写明前提是 worktree、看门狗、`ApprovalRouter` 与桌面面板"均已成熟"。

### 3.4 五条教训

1. **模式有所有者，所有者就是第二个内核。** 把上层做成会话里的一个动词或一份协议，不做成工作区的
   一种状态。
2. **纪律要落成机制。** "协调者不动手"只写在提示词里，一次重写就会丢；要落成工具集的增减。
3. **先把原语做成一等公民，再做编排。** worktree、看门狗、工具策略、存储各自成包、各自有测试，
   编排层才有东西可复用。
4. **状态不是不能有，而是只能有一个所有者。** 第三版有持久状态（消息板、成员转录），但全部挂在
   当前 coding 会话的旁路目录下。
5. **失败的层要敢整段删。** 连 wire、配置、桌面、测试、文档一起删；旧数据留盘不读；协议版本 +1，
   明确拒绝旧客户端。

## 4. 第二层：Bot——让同一个 agent 离开终端

### 4.1 新增的维度

在终端里，发起者永远是人，人就在屏幕前，输入默认可信。离开终端以后三件事都变了：发起者可能是一句
群消息或一个定时器；没人在屏幕前；输入来自外部。bot 层要补的就是这三件事，内核不动。概念上的种子是
一份 11-19 的[调研笔记](https://github.com/encyc/zen-agent/blob/main/docs/research/personal-agent-architecture.md)："personal Agent 与 coding Agent 的
差别不在内核循环，而在'渠道 + 主动唤醒 + 个人记忆 + 连接器'四件套"；以及一句"主动性的来源是
Scheduler，不是模型"。

### 4.2 先做资产审计，再决定复用、扩展、新增

bot 设计的第一步不是画新模块，而是一张资产表
（[设计文档](https://github.com/encyc/zen-agent/blob/main/docs/superpowers/specs/2026-12-16-bot-system-architecture-design.md) §1.3），每个现有模块标
一个处置：

| 处置 | 例子 |
|---|---|
| 直接复用 | `zenagent.app` 公开门面（强制唯一入口）、`SlotRegistry`、`Session` + `SessionLease`、`PermissionGate` / `PermissionBroker`、`zenagent/automations/` 的日历算法 |
| 复用并扩展 | `ApprovalRouter`（外面叠一层持久化票据）、`AgentProfile`（加 `skill_dirs`、`mcp_servers_allow`）、`RuntimeOptions`（加 `no_default_model`） |
| 新增 | `zenagent/bot/`（可选依赖组 `[bot]`，内核仍然只依赖 `httpx`） |

总原则是 "One Core, Two Topologies"：本地模式（`zenagent.bot`，SQLite，同进程）与托管模式（独立仓库
`zen-bot`，PostgreSQL）共享同一份 `BotSpec` 与信封契约，运行时内核只有 `zen-agent` 一个真理源。本文
只讲本地模式。

### 4.3 声明式配置映射到第一层的装配

`BotSpec`（`zenagent/bot/spec.py`，`zenbot/v1`）是一份校验过的冻结 dataclass：人格、模型策略、能力
白名单、工作区与沙箱策略、渠道绑定、触发器、治理规则。`build_runtime_config` 把它映射成
`(AgentProfile, RuntimeOptions)`——模块 docstring 写的是 "using only the public `zenagent.app` facade"。
三个映射细节值得抄：

- `tools_deny` 不另写拦截器，而是变成一个 `before_tool_call` hook，接进第一层已有的责任链；
- 能力默认最严：`read_only` 默认为真；
- 模型必须显式：`no_default_model=True`，没选模型的 bot 报"尚未选择模型"。

### 4.4 Gateway 就是又一个前端

`BotGateway`（`zenagent/bot/gateway.py`）对每个 bot 会话做的事，和 RPC 宿主对每个项目会话做的一样：
`_default_slot_factory` 调 `prepare()`，把得到的 runtime、broker、chat 包成 `BotSlot`，放进第一层的
`SlotRegistry`。会话身份是五段式 `SessionKey`（tenant : project : bot : channel : scope，
`zenagent/bot/router.py` 的 `build_session_key`），由它决定"哪句话接哪段历史"。常驻 slot 空闲 15 分钟
回收（`WARM_S`），`BotSpec` 变了就在空闲时重建。

### 4.5 渠道适配器：把平台差异挡在信封之外

`ChannelAdapter` 协议（`zenagent/bot/protocol.py`）只有 `start` / `send` / `health` / `stop` 加一张能力
矩阵。入站归一成 `InboundEnvelope`，出站是 `OutboundEnvelope` 加一份带 Markdown 兜底的 `RichCardIR`。
飞书、钉钉、Web、桌面协作大厅（`zenagent/bot/channels/desktop_room.py`）各写一个适配器；IM 的 SDK 全在
`[bot]` 可选组里懒加载（`zenagent/bot/channels/base.py` 的 `require_optional_dependency`）。

流式输出用 `AdaptiveThrottler`（`zenagent/bot/streaming.py`）把 `AgentEvent` 投影成卡片更新：按首字
延迟、最小增量、状态变化三个条件刷新；遇到 429 就把节流间隔翻倍，连续三次就降级成只发里程碑与终稿。
刷卡片失败不会中断 agent 的 run。

### 4.6 无人值守的三道闸

没人在屏幕前，是把 bot 和"又一个聊天前端"区分开的地方。

1. **降权**（`_apply_unattended_policy`）：按触发器的策略把运行时降到只读或拒绝写。要求审批的运行
   即使 bot 配成了 `auto`，也被强制切到 `ask`；没有可用的权限门就直接报错——fail-closed。策略在运行
   结束后原样还原。
2. **审批票据**（`zenagent/bot/approvals.py`）：IM 审批要跨分钟、可能多人点、进程会重启，内存里的
   future 不够。`ApprovalTicket` 落 SQLite，带 nonce 防重放，过期即拒绝，重启后把未决的票据标成
   `orphaned`。决策映射只有一种合法写法：`approved → allow`、`approved_session → always`、其余 `deny`。
3. **预算与密钥**：日预算只记**每轮增量**（复用的常驻 slot 以已有转录为基线，不重复入账）；密钥在
   `BotSpec` 里只能是引用（`secret://`、`env:`、`file:`），解析后的值被脱敏，模型和审批卡都看不到。

### 4.7 触发器：复用纯函数，不复用别人的状态

`TriggerScheduler`（`zenagent/bot/triggers.py`）复用 `zenagent/automations/` 的日历算法（六种 schedule、
时区、夏令时、补跑规则），但**没有**复用自动化的任务库和运行器——那是项目级的桌面任务，触发器是
bot 级、要投递到渠道的 prompt。两者共享词汇，各管各的持久化。

### 4.8 委派：bot 调 bot 的四道护栏

`make_delegate_to_bot_tool`（工具名 `delegate_to_bot`，`zenagent/bot/delegation.py`）把"找另一个 bot"
做成一个普通的 `AgentTool`，`DelegationGuard` 守四条：调用方能力检查、同租户加调用链防环、截止时间
继承、token 预算透传。子轮用独立的会话键（`…:delegation:{trace}:hop{n}`），并持有目标会话的锁串行
执行。

### 4.9 托管：进程内，不新增所有权

`InProcessBotHost`（`zenagent/cli/rpc/bot_host.py`）把网关、调度器、渠道适配器直接跑在 `RpcHost`（`zenagent/cli/rpc/host.py`，同在 cli 层）的
asyncio 循环里，不另起守护进程。它挂在一张 `WeakKeyDictionary` 侧表上，`RpcHost` 不因此多一个实例
属性；每个适配器包一层监督，渠道崩溃不拖垮宿主；所有事件转成 `bot_event` 帧，走已有的 stdio 推送。
[工作台设计](https://github.com/encyc/zen-agent/blob/main/docs/superpowers/specs/2026-12-20-desktop-bot-workbench-design.md)为此立的反目标是一条线：
"任何渠道断连、凭证错误、单个 Bot 报错或死循环，都必须被隔离在 Bot 托管层内"。

分层由测试钉死：`zenagent/app/` 及以下永不 import `zenagent.bot`；`zenagent/bot/` 位于 `zenagent/cli/`
之下、不 import 它（`tests/test_layering.py`）。

### 4.10 先评估，再扩面

bot 落地两天后的全面评估给了它两张 P1。委派侧：上下文跨轮复用、`token_budget` 全仓没有消费者、
配额把累计用量重复入账、`ask_approval` 可能被 `approval.mode=auto` 绕过。触发器侧：只用 trigger id
做键（两个 bot 的同名触发器只跑一个）、按进程本地时间算日历、顺序触发、失败被记成 completed。路线图
写明"在 P1-4/P1-5 修完前冻结 Bot 新功能面"。2026-12-18 的六批加固逐条修掉，每条都有测试钉住：键统一成
`(bot_id, trigger_id)`、日历按触发器时区算、到期的并发派发、启动时只回收本调度器作用域内的僵尸
运行、每轮重建委派上下文、配额只记增量。

### 4.11 进入第三层之前的检查清单

- [ ] 上层只通过下一层的公开门面装配运行时；下层没有为它加分支
- [ ] 每个上层会话都有确定性的身份（键），并落在下一层的常驻机制里
- [ ] 无人值守路径默认最严；缺关键组件时 fail-closed
- [ ] 需要人决定的事有持久化凭证：重启不丢、过期即拒
- [ ] 记账只记增量；密钥只以引用出现
- [ ] 上层包的 import 方向有测试守着；新增依赖进了可选组
- [ ] 做过一次对抗性评估，P1 修完再扩面

## 5. 第三层：Swarm——让多个 agent 同时干活

### 5.1 新增的维度

bot 层解决了"谁发起"，但一次仍是一个 agent。swarm 要解决的是 N 个 agent 同时改同一个仓库：怎样
互不覆盖、怎样互通进展、谁来收尾。新增的是**人数与地盘**。

### 5.2 三个包，三种委派语义

设计时先把已有的两种委派摆清楚，再决定新东西放哪
（[设计文档](https://github.com/encyc/zen-agent/blob/main/docs/superpowers/specs/2026-12-20-coding-swarm-design.md)）：

| 包 | 语义 | 成员之间 |
|---|---|---|
| `zenagent/subagent/` | 主从树状、单次委派：主 agent 派独立的子任务 | 彼此不可见，不能递归 |
| `zenagent/bot/` | 常驻团队：固定人设、定时任务、IM 入口 | 通过委派工具互相调用 |
| `zenagent/swarm/` | 临时编队：为一次性的工程任务组队，做完解散 | 在公共消息板上平级地 `@` |

被否掉的两条路：把 swarm 塞进 `subagent/`（概念混杂），或用 bot 网关承载 swarm（概念错位：bot 面向
常驻的 IM 与定时，且不绑定 worktree 的生命周期）。结论是一句话：`subagent/` 保持纯粹的主从委派，
`swarm/` 保持纯粹的平级消息板协作。

### 5.3 形态：动词，不是模式

`/swarm <目标>` 只做一件事：给当前会话的 agent 挂上四个工具和一段协调协议，然后把目标交给它。不切换
工作区、不加顶层页面、不设"当前处于 swarm"的模式位。两条硬约束：

- **零平时开销**：没触发 `/swarm` 的会话，工具列表与系统提示词一个字节都不变（prompt golden 与挂载 /
  卸载测试）；
- **事件驱动**：等待必须挂在 asyncio 事件上，禁止定时轮询消息板——"绝不轮询空烧 token"。

### 5.4 依赖倒置：新包放在 app 的下面

`zenagent/swarm/` 不许 import `zenagent.app`、`zenagent.bot`、`zenagent.cli`
（`tests/test_layering.py` 的 `test_swarm_never_imports_app_or_cli`）。但它需要应用层的能力：创建
`Agent`、解析模型目录、取协调者的转录、推送界面事件。做法是把方向反过来，`SwarmSession`
（`zenagent/swarm/runtime.py`）只认两个协议：

- `SwarmWorkerAgent`：一个 worker 需要的全部接口只有 `messages`、`abort()`、`prompt()`——也就是第一层
  的 `Agent`；
- `SwarmHostCallbacks`：应用层必须注入的八个钩子（`create_worker_agent`、`resolve_model`、
  `on_coordinator_wake`、`on_swarm_event`、`is_read_only` 等）。

`zenagent/app/swarm_wiring.py` 的 `AppSwarmBridge` 实现这些钩子。结果是编排逻辑可以脱离界面与 RPC
离线测试，而应用层不因 swarm 多出一条向上的 import。

### 5.5 三个核心原语

**共享消息板**（`zenagent/swarm/board.py` 的 `BoardStore`）。`board.jsonl` 只追加，每帖一个递增的 `seq`。
板是唯一的事实源：谁做了什么、谁 `@` 了谁，都在这一份文件里。两个细节：等待者先在锁内检查"工作期间
已经到的帖子"，所以不会漏唤醒；派工帖的 `mentions` 显式只写目标成员，brief 正文里出现 `@all` 也不会
误唤醒别人。

**零成本的 `@mention` 休眠与唤醒**。`swarm_wait` 把成员挂到一个 `asyncio.Condition` 上，不耗 token，
被 `@` 才醒。成员有四个状态：`working`、`waiting`、`stopped`（不在内存里；桌面重启后从
`members/<name>.jsonl` 原地复活）、`killed`（永久销毁，工作区已回收）。只有显式的 `@name` 会复活
`stopped` 成员，`@all` 不会——否则一句广播就能叫醒一整支历史编队。

**Git worktree 隔离**（`zenagent/swarm/workspace.py` 的 `SwarmWorkspaceManager`）。三种工作区：
`inherit`（共用创建者的目录，给读代码、评审、跑测试的）、`share`（detached linked worktree）、
`branch`（带 `swarm/<id>/<name>` 分支的 worktree）。复用的是 `zenagent/subagent/worktree.py` 的
`create_isolated_worktree`。四条守卫：

- 当前会话是 `plan` 模式时禁止 `share` / `branch`——只读会话不该生出可写的隔离区；
- 非 Git 目录请求隔离直接报错，绝不静默降级成 `inherit`；
- `inspect_dirty` 对 git 错误 fail-closed——查不出干净，就当它不干净；
- `kill` 分三步：先查脏，再停协程，最后才删 worktree。有未提交或未合入的改动时默认拒绝并返回 diff
  摘要，要 `force=true` 才放行——"绝不静默丢弃未合入代码"。

### 5.6 四个工具与协调协议

四个 `AgentTool`（`zenagent/swarm/tools.py` 的 `build_swarm_tools`），协调者与 worker 用的是同一套：

| 工具 | 做什么 |
|---|---|
| `swarm` | `add`（单人、`n` 份同质、`tasks` 分片、`fork` 克隆上下文）、`status`、`models`、`model`（热切换，保留历史）、`resume`、`kill`、`title` |
| `post_message` | 发帖，解析 `@name` / `@all`，唤醒匹配的成员 |
| `read_board` | 按 `since` 或 `seqs` 读板；`status=true` 读花名册 |
| `swarm_wait` | 挂起等帖，零 token |

"怎么协作"写在提示词里（`zenagent/prompts/blocks/swarm_coordinator.md` 与 `swarm_worker.md`），对标
Antigravity 的原生 swarm：

- **协调者不动手**（Do Not Do the Work）：写代码、跑测试、调查都派出去；一轮只做"写 brief、回话、
  结束"。
- **按不冲突切分**：一个文件或模块一个所有者；每 2–4 个作者配一个只读的 verifier；按角色选工作区。
- **Brief 是 worker 的全部**："A brief is public and is everything a fresh worker sees"——写清拥有
  什么、不碰什么、必要的上下文、什么算完成；引用早先的帖子用 `#seq`，不复制粘贴。
- **`@` 是门铃，不是抄送**：每个 `@` 都会叫醒一个 agent、花掉一轮。`@coordinator [done]` 只在完成、
  阻塞或需要决策时发；`@all` 只留给大家一起遵守的规则与接口。
- **`waiting` 免费，`kill` 永久**：不要拿 `kill` 当暂停；杀之前先合入。
- **worker 不直接问用户**：需要人介入，就在板上 `@coordinator`。

提示词之外是硬护栏。`MAX_ALIVE_MEMBERS = 12`、`MAX_HELPER_DEPTH = 2`；成员记录带 `owner`，worker 只能
`kill` 或 `model` 切换自己招的 helper；`kill` 一个 worker 不级联杀它的 helper。worker 的工具集沿用
`zenagent/subagent/policy.py` 的 `child_allowed`：`plan` 下只留只读工具，`ask` / `auto` 下保留写工具、
交给权限门把关；`ask`、`todo`、`rewind`、`subagent*`、`memory*`、`checkpoint*` 一律摘掉——"worker 不
问用户"因此也是机制，不只是措辞。

### 5.7 运行时：协调者就是你的会话，worker 就是第一层的 Agent

- **协调者**：`AppSwarmBridge._mount_coordinator` 把四个工具换入当前会话 agent 的工具表，并把协调
  协议段作为后缀追加到系统提示词；`/swarm close` 时原样卸载。用户仍然只跟这一个 agent 说话。
- **Worker**：`AppSwarmBridge.create_worker_agent` 造一个全新的第一层 `Agent`——同一个模型目录、同一
  套工具、同一个 `stream_fn`，外加 worktree 的写入围栏——不是另一个 slot。`_worker_loop` 是每个成员的
  事件循环：组装工具与提示词 → 加载历史 → `agent.prompt()` → 落盘转录 → 向 owner 报告 → 在板上挂起 →
  被叫醒再来一轮。
- **模型契约**：`add` 不传 `model` 就继承调用方当前的模型；调用方自己没选模型就报错。
  `RuntimeOptions.no_default_model` 立下的"不回退到默认模型"，一路带到了 worker。
- **持久化**：全部放在会话旁路目录 `<sessions>/swarms/<会话名>/`（`state.json`、`board.jsonl`、
  `members/`、`archives/`），布局对齐 `zenagent/subagent/store.py`。重启时 `working` / `waiting` 一律
  归一为 `stopped`，等 `@` 或 `swarm(action='resume')` 再复活；会话文件本身一个字节不动。

### 5.8 审批：谁的审批写谁的名字

worker 走的是和主会话**同一个**权限门。`create_worker_agent` 复用运行时的 `before_tool_call`，外面
再包两层：worktree 的写入围栏，和 `scoped_approval_agent("swarm:<name>")`（`zenagent/app/approval_router.py`）。
审批请求于是带着 `agentId = "swarm:<name>"` 走现有的 RPC 路径到桌面，审批卡上直接显示是哪个成员要
写文件。swarm 没有使用 bot 层的房间或 `ApprovalService`——两层各管各的审批，共享的只有下面的
`ApprovalRouter`。

两条范围规则让"停"变得可预测。用户在主聊天框点停止，只打断协调者这一轮，后台 worker 不受影响
（`ChatController` 在提交、steer、abort 三个入口调 `interrupt_coordinator_wait`）。有 `working` 成员
的 slot 不会被空闲回收（`zenagent/cli/rpc/slot_pool.py` 的 `sweep_idle_slots`），切到别的会话，编队
照常在后台跑。

### 5.9 唤醒通道要分家

第一层给后台结果准备的唤醒通道有两道保险：`MAX_CHAINED_WAKES = 3`（防止"一个作业再起作业"把会话
永远留住），以及"不可信外部数据"的包裹。swarm 的板面事件恰好会撞上这两道——多轮协作会被 3 次上限
截断。所以这版给 `@coordinator` 单开了一条通道：`<swarm-board-event>` 信封
（`zenagent/app/swarm_wiring.py` 的 `format_swarm_board_event`），只在协调者空闲时投递，不复用通用的
后台唤醒。教训：**下层为防失控设的保险，遇到合法的长循环时不要去调大它，另开一条有明确所有者的
通道。**

### 5.10 可观测：复用已有的面

RPC 加一族请求（`swarm_snapshot`、`swarm_post`、`swarm_member_transcript`、`swarm_action`）和四种
推送事件（`swarm_state`、`swarm_member_update`、`swarm_board_message`、`swarm_member_stream`），类型
照旧由注册表生成。桌面上成员的实时转录没有新写渲染器：`swarmStore` 把 `swarm_member_stream` 桥接成
合成的 `subagent_event`，直接复用子代理转录组件。宿主关闭时 `shutdown_host_swarms` 把存活成员落盘为
`stopped`、保留 worktree。

### 5.11 落地当天补的四件事

合并当天的最后一个提交（`656948e4`）补上了测试和真实使用才暴露的缺口：

1. **worker 的错误与结果自动上报 owner**——此前 worker 崩了，或者干完没发帖，协调者会一直等；
2. **brief 的 `@` 隔离**——brief 正文里的 `@all` 会误唤醒别的成员；
3. **模型继承写进工具说明与提示词**——协调者会自作主张给 worker 换模型；
4. **`resume`**——中断或重启之后，需要一条明确的"带着历史复活"的路。

### 5.12 已知边界

- 同进程 asyncio，不做跨机器的分布式 swarm；
- 没有 stall 监控：swarm 不接子代理的看门狗，一个卡住的 worker 只能靠人发现；
- 协调协议段靠"后缀跟踪"挂卸，别的代码同时改系统提示词时是个脆弱点；
- `snapshot()` 一次最多读一万条板面消息，长寿编队的板面增长没有治理；
- `zenagent/app/swarm_wiring.py` 仍有直接访问 `ChatController` 与 `Runtime` 私有字段的地方，这正是
  12-18 评估点名的写法。

## 6. 三层合起来看

### 6.1 复用矩阵

| 能力 | 第一层提供 | Bot 怎么用 | Swarm 怎么用 |
|---|---|---|---|
| 一次 run | `agent_loop` + `Agent` | 每个 bot 会话一个常驻 `Agent` | 协调者与每个 worker 各一个 `Agent` |
| 装配 | `prepare()` / `Runtime` | `_default_slot_factory` 调 `prepare()` | worker 由 `create_worker_agent` 构造 |
| 身份与配置 | `AgentProfile` / `RuntimeOptions` | `BotSpec` 映射过来 | 继承调用方的模型与工具策略 |
| 常驻与回收 | `SlotRegistry` | bot 会话即 slot，`WARM_S` 回收 | 有成员在跑的 slot 不回收 |
| 权限 | `PermissionGate` / `PermissionBroker` | 无人值守降权 + 票据化审批 | 同一个门，外加 `swarm:<name>` 归属 |
| 审批路由 | `ApprovalRouter` | 外面叠持久化票据 | 直接复用 |
| 后台与唤醒 | `BackgroundResultSource` | 触发器把 prompt 包成合成信封，走同一条轮次管线 | 单开 `<swarm-board-event>` 通道 |
| 结果投递 | 结果预算 + 不可信包裹 | `AdaptiveThrottler` 投影成卡片 | 帖子按 `#seq` 引用，不复制 |
| 工作区 | `subagent/worktree.py` | `BotSpec.workspace` 声明 shared / per_project / per_channel / ephemeral | `inherit` / `share` / `branch` |
| 协议与界面 | RPC 注册表 + TS codegen + 契约测试 | `bot` 请求族 + `bot_event` 推送 | `swarm_*` 请求族 + 四种事件 |

### 6.2 每层只新增一个维度

| 层 | 新增的概念 | 落点 |
|---|---|---|
| Coding | 循环、工具、上下文、会话、权限、装配、门禁 | `zenagent/agent/` 及其下各层、`zenagent/app/`、`zenagent/cli/` |
| Bot | `BotSpec`、Gateway 与 Router、信封与渠道适配器、票据化审批、触发器、委派、配额 | `zenagent/bot/`（19 个文件） |
| Swarm | 消息板、成员状态机、四个工具、工作区管理、协调协议 | `zenagent/swarm/`（8 个文件） |

### 6.3 五条不变量逐层对照

| 不变量 | Coding | Bot | Swarm |
|---|---|---|---|
| 失败不伪装成功 | `safe_stream` 把传输失败收敛成终局事件；工具失败是 `is_error` 结果 | 触发器的 `failed` / `skipped` 不再记成 completed；provider 错误上卡片 | worker 的异常与错误终局自动发帖上报 owner |
| 会话是所有权边界 | `SessionLease` 单写者；作业、子代理、审批按 run 归属 | 五段式 `SessionKey`；委派子轮独立会话键、持锁串行 | 状态挂会话旁路目录；成员带 `owner`；`kill` 不级联 |
| 状态改写是原子的 | JSONL 只追加；压缩块带提交标记 | SQLite WAL；票据是 CAS 状态机 | `state.json` 临时文件加 `os.replace`；`board.jsonl` 只追加 |
| 外部输入不能自行提权 | 内核无权限概念；后台结果按不可信数据包裹 | 群消息包进清洗过的发言人信封；bot 发的消息不路由；密钥只以引用出现 | worker 没有 `ask`，需求经协调者转达；审批带成员归属；工具走 `child_allowed` |
| 事实源唯一，门禁查新代码 | 分层测试、import 图、结构预算、RPC 契约测试 | `test_app_never_imports_bot`、`test_bot_never_imports_cli` | `test_swarm_never_imports_app_or_cli`；prompt golden |

### 6.4 两道检验的实证

**拿掉检验**：bot 层是可选依赖组，渠道 SDK 懒加载，不装不影响内核；swarm 不激活，就不挂工具、提示词
不变。反向也验证过一次——2026-11-25 整段删掉两套编排器之后，0.15.0 照常发布。

**加层检验**：两层都给下层加过东西，但都是接缝而不是分支——`AgentProfile` 多两个字段、`RuntimeOptions`
多一个开关、slot 回收多一条"忙就不收"的规则、`ChatController` 多三个 `interrupt_coordinator_wait`
调用点。它们在下层都讲得通，不需要知道 bot 或 swarm 是什么。没完全做到的地方也记着：5.12 节列出的
私有字段访问，就是下层开始"认识"上层的苗头。

### 6.5 bot 层给 swarm 铺了什么

12-20 的工作台设计曾预期，进程内托管会"直接演进为 Swarm"。次日合并进 main 的 swarm 并没有 import
bot 层。真正传下去的不是代码，而是三样东西：**宿主模式**（在 `RpcHost` 的循环里托管、事件走 stdio
推送、监听器随 slot 关闭而卸载）、**隔离线**（任何上层故障都不能拖垮主聊天），以及一类**做法**——bot
加固时的"键带命名空间、缺组件就 fail-closed、规模有硬上限"，在 swarm 里对应成员的 `owner`、对 git
错误的 fail-closed 脏检查、12 个成员与 2 层深度的上限。

## 7. 方法论：十条步骤

1. **先写不变量。** 加任何一层之前，把失败、所有权、原子性、信任边界、事实源这五条的当前形态写下来；
   缺的先补。
2. **第一层用最小闭环起步，每个里程碑真实使用。** 顺序是事件契约 → 工具契约 → 会话 → 扩展。
3. **契约先于功能。** 先定"永不抛异常""永远返回结果"这类跨层契约，再往里加能力；能力只接线，
   不改循环。
4. **把装配收成一条路径。** 一份内核多个前端；装配一旦有第二份，上层就会有第三份。
5. **接缝等真实消费者出现再加。** 每个接缝都对应一个具体的上层需求，不预留"将来可能有用"的抽象。
6. **新层先做资产审计。** 每个现有模块标"复用 / 扩展 / 新增"；运行时装配强制唯一入口。
7. **新层只引入一个新维度，并把它做成动词或协议，不做成模式。** 模式需要所有者、恢复、拆除；
   动词只需要一次授权。
8. **每个状态只能有一个所有者。** 上层状态放在下层状态的旁边（旁路目录、平台自己的库），不双写
   下层的事实——会话转录只由内核写。
9. **无人值守和多 agent 之前，先做对抗性评估。** 修完不变量再扩面。
10. **纪律落成机制，门禁随层生长。** 该是工具门、上限、fail-closed 的，就不要只写在提示词里；新包
    进分层测试，协议进契约测试，提示词进 golden。

### 加一层之前问自己

- [ ] 这一层新增的**那一个**维度是什么？能用一句话说清吗？
- [ ] 拿掉它，下层是否一行不改？
- [ ] 它在依赖图的哪一侧？谁能 import 它，有测试吗？
- [ ] 它的每个常驻实体（会话、slot、worker）归谁所有？重启后谁恢复、谁清理？
- [ ] 它的状态放在哪？是不是只有一个写入者？
- [ ] 没人在屏幕前时，它的默认权限是什么？缺组件时是 fail-open 还是 fail-closed？
- [ ] 它的失败怎么呈现？会不会被记成成功？
- [ ] 它的外部输入（渠道消息、别的 agent 的输出）从哪里进入模型上下文？
- [ ] 它的协调纪律，哪些在提示词里，哪些在机制里？

## 8. 已知边界与文档漂移

- **Bot**：`BotSpec.runtime.fallback_models` 已声明，但全仓没有消费者；`webhook` / `event` 两类触发器
  在仓库内没有传输实现，只有一个入队接缝（`enqueue_event`）；委派预算是事后扣减，不是原子预占；
  托管形态（`zen-bot`）不在本仓库。
- **Swarm**：见 5.12。
- **评估余项**：12-18 评估里桌面 Tauri 边界、Job / 子代理生命周期的部分 P1 仍在跟踪。
- **文档缺口**：`docs/feature-map.md`、`docs/feature-inventory.md`、`docs/reference/file-map.md` 与五端能力矩阵
  都还没有 bot 与 swarm 的条目；bot 也没有面向使用者的指南，只有设计稿和本文第 4 节。

## 附录 A：时间线

| 日期 | 事件 | 依据 |
|---|---|---|
| 10-29 | 第一份设计；M1–M4 内核闭环 | `docs/superpowers/specs/2026-10-29-zenagent-design.md` |
| 10-29 → 10-31 | s1（daily-usable）、s2（extensible harness）、TUI、提示词子系统、`task` 子代理 | `docs/superpowers/plans/2026-10-29-zenagent-s1.md`、`docs/superpowers/plans/2026-10-29-zenagent-s2.md` |
| 11-06 | 桌面端（Tauri）起步；首轮架构评审 | `docs/reviews/2026-11-06-architecture-review.md` |
| 11-07 → 11-10 | taiji 编排层：设计到删除（91 个文件、−10,020 行） | `6f605f11` |
| 11-10 → 11-25 | zen fleet + swarm 房间运行时（工作区三模式） | `docs/superpowers/specs/2026-11-10-swarm-runtime-design.md` |
| 11-19 | personal agent 架构调研——bot 层的概念种子 | `docs/research/personal-agent-architecture.md` |
| 11-25 | coding-only：删除 zen 与 swarm（97 个文件、−14,203 行），发布 0.15.0 | `5cece7d0`、`37a9d6cf` |
| 11-26 → 11-29 | 自动化任务：先做 daemon，两天后重做为宿主内调度器 | `docs/superpowers/specs/2026-11-28-automations-redo-design.md` |
| 12-02 | `SlotRegistry` 从 RPC 宿主抽出 | `d873cec9` |
| 12-07 → 12-08 | v0.20.0：App SDK（`ZenAppSpec`）、RPC `ext`、桌面壳槽位 | [构建下游产品](../guide/downstream-apps.md) |
| 12-11 → 12-13 | swarm 作为动词：ADR → 合入（`d115f46d`）→ 撤下 | 备份分支 `backup/pre-revert-d115f46d` |
| 12-14 | 子代理一等子系统 `zenagent/subagent/`，发布 0.21.2 | `9d1faefa`、`024a9de6` |
| 12-16 | Bot 体系设计；Phase 1 与 Phase 3 落地 | `6f3ab1f6` … `b4230182` |
| 12-18 | 全面架构评估；六批加固，含 bot 触发器与控制面 | `docs/reviews/2026-12-18-architecture-assessment.md` |
| 12-20 | Desktop Bot Workbench；`InProcessBotHost` 进程内托管 | `8770ff75` |
| 12-20 → 12-21 | Coding Swarm：设计 → 实现 → 合并 → 协调纪律 → 修复与 `resume` | `2c258fb5`、`15f70748`、`656948e4` |

## 附录 B：源码对照

| 主题 | 文件 | 符号 |
|---|---|---|
| 内核契约 | `zenagent/providers/registry.py`、`zenagent/events.py`、`zenagent/agent/tool_exec.py`、`zenagent/agent/protocol.py` | `safe_stream`、`AbortToken`、`Aborted`、`AgentTool`、`ToolResultAgent` |
| 后台结果 | `zenagent/agent/background_result.py`、`zenagent/agent/agent.py` | `BackgroundResultSource`、`_defang`、`MAX_CHAINED_WAKES` |
| 装配与前端 | `zenagent/app/runtime/bootstrap.py`、`zenagent/app/runtime/slot_registry.py`、`zenagent/app/chat.py` | `prepare`、`SlotRegistry`、`ChatController` |
| 角色与配置 | `zenagent/app/runtime/agent_profile.py`、`zenagent/app/runtime/app_spec.py` | `AgentProfile`、`ZenAppSpec` |
| 权限与审批 | `zenagent/app/permissions.py`、`zenagent/app/approval_router.py`、`zenagent/app/modes.py` | `PermissionGate`、`PermissionBroker`、`ApprovalRouter`、`scoped_approval_agent` |
| 子代理原语 | `zenagent/subagent/worktree.py`、`zenagent/subagent/policy.py`、`zenagent/subagent/watchdog.py` | `create_isolated_worktree`、`child_allowed`、`wrap_worktree_gate`、`SubagentWatchdog` |
| Bot 定义 | `zenagent/bot/spec.py` | `BotSpec`、`build_runtime_config` |
| Bot 网关 | `zenagent/bot/gateway.py`、`zenagent/bot/router.py` | `BotGateway`、`BotSlot`、`_default_slot_factory`、`_apply_unattended_policy`、`build_session_key` |
| Bot 渠道与流式 | `zenagent/bot/protocol.py`、`zenagent/bot/channels/base.py`、`zenagent/bot/streaming.py` | `ChannelAdapter`、`InboundEnvelope`、`RichCardIR`、`AdaptiveThrottler` |
| Bot 审批与治理 | `zenagent/bot/approvals.py`、`zenagent/bot/store.py`、`zenagent/bot/triggers.py`、`zenagent/bot/delegation.py`、`zenagent/bot/quota.py` | `ApprovalService`、`ApprovalTicket`、`TriggerScheduler`、`DelegationGuard`、`make_delegate_to_bot_tool` |
| Bot 托管 | `zenagent/cli/rpc/bot_host.py`、`zenagent/cli/rpc/bot_bridge.py` | `InProcessBotHost`、`bot_dispatch` |
| Swarm 协议 | `zenagent/swarm/runtime.py`、`zenagent/swarm/types.py` | `SwarmSession`、`SwarmHostCallbacks`、`SwarmWorkerAgent`、`MemberRecord` |
| Swarm 原语 | `zenagent/swarm/board.py`、`zenagent/swarm/workspace.py`、`zenagent/swarm/store.py`、`zenagent/swarm/tools.py` | `BoardStore`、`SwarmWorkspaceManager`、`inspect_dirty`、`SwarmStore`、`build_swarm_tools` |
| Swarm 接线 | `zenagent/app/swarm_wiring.py`、`zenagent/app/commands/swarm.py`、`zenagent/cli/rpc/ops_swarm.py`、`zenagent/cli/rpc/slot_pool.py` | `AppSwarmBridge`、`create_worker_agent`、`format_swarm_board_event`、`run_swarm_command`、`dispatch_swarm_op`、`sweep_idle_slots` |
| 协调协议提示词 | `zenagent/prompts/blocks/swarm_coordinator.md`、`zenagent/prompts/blocks/swarm_worker.md` | —— |
| 分层与门禁 | `tests/test_layering.py`、`scripts/check_shape.py`、`scripts/import_graph.py`、`tests/test_rpc_contract.py` | `test_app_never_imports_bot`、`test_bot_never_imports_cli`、`test_swarm_never_imports_app_or_cli` |

## 附录 C：延伸阅读

- [架构总览](../architecture.md) · [核心契约](../reference/contracts.md) · [文件地图](../reference/file-map.md)
- 第一层的由来：[zenagent 设计（2026-10-29）](https://github.com/encyc/zen-agent/blob/main/docs/superpowers/specs/2026-10-29-zenagent-design.md)
- 顶层的前几次：[swarm 运行时设计（2026-11-10）](https://github.com/encyc/zen-agent/blob/main/docs/superpowers/specs/2026-11-10-swarm-runtime-design.md) ·
  [coding-only 设计（2026-11-25）](https://github.com/encyc/zen-agent/blob/main/docs/superpowers/specs/2026-11-25-coding-only-design.md)
- 原语与评估：[子代理一等子系统（2026-12-14）](https://github.com/encyc/zen-agent/blob/main/docs/superpowers/specs/2026-12-14-subagent-architecture-design.md) ·
  [全面架构评估（2026-12-18）](https://github.com/encyc/zen-agent/blob/main/docs/reviews/2026-12-18-architecture-assessment.md)
- Bot：[体系架构设计](https://github.com/encyc/zen-agent/blob/main/docs/superpowers/specs/2026-12-16-bot-system-architecture-design.md) ·
  [Phase 3 设计](https://github.com/encyc/zen-agent/blob/main/docs/superpowers/specs/2026-12-16-bot-phase3-design.md) ·
  [Desktop Bot Workbench 设计](https://github.com/encyc/zen-agent/blob/main/docs/superpowers/specs/2026-12-20-desktop-bot-workbench-design.md)
- Swarm：[Coding Space 原生 Swarm 设计](https://github.com/encyc/zen-agent/blob/main/docs/superpowers/specs/2026-12-20-coding-swarm-design.md) ·
  [Antigravity 原生 swarm 调研](https://github.com/encyc/zen-agent/blob/main/docs/research/antigravity-swarm-skills/native_swarm.md)
