# ZenAgent 全面架构评估（2026-12-18）

- **评估基线**：`main` @ `b4230182`（0.21.5 + 九提交；含 `zenagent.bot` Phase 3）
- **方式**：六路独立只读审计 + 主评估者交叉核验；重新运行全量测试/桌面门禁/结构门禁，并以隔离内存与临时目录探针复核关键路径。未调用真实模型，未做真实网络攻击或 GUI 交互。
- **改动范围**：评估本身只新增本报告，不改产品代码或架构基线。
- **严重度**：P0 = 默认路径即可造成系统性灾难；P1 = 影响正确性、安全或长期演进的重大缺口；P2 = 应进入下一轮治理的结构/质量问题。**本次未确认 P0；下列 P1 并非风格意见，其中多项已复现。**

## 0. 执行摘要

**总体判断：方向正确、底层强健，但已经进入“控制面膨胀快于边界和治理收敛”的阶段。建议将从功能扩张切换到稳定性与边界收口。**

ZenAgent 的核心设计仍然是同类项目中较清晰的一套：一个无状态 `agent_loop`、一个有状态 `Agent`、统一的 `Runtime.bootstrap` 装配、事件化错误模型、JSONL 可恢复会话、集中权限门、协议生成与规模可观的离线测试。全量门禁本次是绿的：Python 4,100 项、桌面 774 项单测、183 项 E2E、24 项 Rust 测试全部通过。

但代码在 2026-11-14 以后增加了 794 个提交，Python 源码新增 53,452 行 / 删除 11,754 行；新增的 Bot 子系统本身已有 17 个源文件 / 9,314 行，却没有进入主架构图和 arch-gov manifest。现有实现也暴露出一些共同模式：**会话/轮次所有权靠共用进程级管理器，关键完成语义由各前端/适配器各自解释，很多状态变化不是原子的，安全边界假设“本地扩展可信”却没有为外部内容写入这些扩展留下围栏。**

最高优先级不是继续拆文件，而是先确认五个不变量：

1. **失败绝不伪装成功**：截断、安全拦截、网关错误必须有唯一、显式的终止语义。
2. **会话是所有权边界**：后台作业、子代理、审批、取消、唤醒都必须按 session/run 归属并可回收，不能只按进程共享。
3. **上下文改写与持久化是一个原子事务**。
4. **外部输入不能自行提升权限**：MCP 的只读自述、项目内服务器、外部辅助进程都必须受用户信任门约束。
5. **架构事实源只有一个，且门禁会检查新代码而不是只守旧名单**。

## 1. 实际形态与规模

```
终端/编辑器/桌面
 ├─ TUI · REPL · headless · RPC · ACP ──┐
 ├─ Tauri + React 桌面（RPC / 侧车 / 浏览器宿主）
 └─ Bot CLI / channels / bridge ────────┤
                                        ▼
             app/runtime/bootstrap.prepare
             ├─ Runtime (工具/会话/模式/服务)
             ├─ ChatController (轮次/视图/队列)
             ├─ PermissionGate/Broker
             └─ CommandRegistry / SessionManager
                                        │
                                        ▼
          Agent (状态) → agent_loop (无状态执行器)
             ├─ providers (4 协议族/重试/共享连接池)
             ├─ tools (fs/bash/web/...)
             └─ Session JSONL / Trace / Usage ledger

旁路能力面：MCP · skills/templates/extensions · subagent · automations · goal
```

| 区域 | 规模（不含依赖/缓存） | 备注 |
|---|---:|---|
| Python 生产代码 | 365 文件 / 94,337 行 | 最大子包：cli 29,843、app 18,789、bot 9,314、tools 8,905 |
| Python 测试 | 350 文件 / 83,630 行 | 与源文件几乎等量 |
| 桌面 TS/TSX/CSS | 328 文件 / 62,003 行（其中 TS/TSX 43,878） | 250 个 TS/TSX 文件 |
| 桌面单测 / E2E | 117 文件 / 12,596 行；22 文件 / 5,593 行 | 774 个单测、183 个浏览器 E2E |
| Rust Tauri core | 5 文件 / 1,482 行 | 24 个 Rust 单测 |

最有代表性的复杂度聚集：`bot/gateway.py` 1,569 行、`bot/store.py` 1,140 行、`app/commands/registry.py` 1,094 行、`app/chat.py` 1,089 行、`subagent/tools.py` 1,069 行、`cli/bot_cmd.py` 1,060 行。`scripts/check_shape.py --report` 当前测得 `ChatController` 43 个公开方法、`Runtime` 68 个属性、`RpcServer` WMC 529、`ZenAgentApp` 80 个公开方法。结构门禁承认这些是可增长的存量，但这一组对象已经集中在“任何新功能都要改”的控制面。

## 2. 做得好的部分

- **单一装配路径**：[bootstrap.py](../../zenagent/app/runtime/bootstrap.py) 的 `prepare` 被各交互面前端共用，`Runtime.bootstrap` 统一创建权限门、工具、会话和服务；这是“一份内核、多个薄客户端”真实成立的基础。
- **实现了可检验的分层**：`tests/test_layering.py` 钉住 app 不 import cli、agent 不 import app/cli/bot；`scripts/import_graph.py` 对 365 个 Python 文件的模块级依赖扫出 1,438 条边、**0 个 SCC**（运行期口径 1,219 条边、0 个环）。整体上宏观依赖方向是守住的。
- **错误事件与取消模型**：`safe_stream` 把传输失败收敛为终局事件，`Aborted` 与 `asyncio.CancelledError` 分开；只有在首个内容前失败才重试，避免工具产生重复副作用（[retry.py](../../zenagent/retry.py)）。
- **会话持久化的工程细节**：逐行 fsync、 torn-tail 修复、损坏容忍、悬空 tool call 恢复为“结果未知”而不是重放（[jsonl.py](../../zenagent/agent/jsonl.py)、[records.py](../../zenagent/app/sessions/records.py)）。这些细节比多数同类实现成熟。
- **权限门集中，危险命令有独立闸门**：普通工具走 `PermissionGate/PermissionBroker`，默认 `ask`，灾难命令需显式 `--allow-dangerous`，bash 用 argv + 进程组超时终止并脱敏环境。默认不是危险全开。
- **协议与结构防漂移**：RPC 有 `PROTOCOL_VERSION` 握手、生成的 TS 类型与 `--check`、双向契约测试、结构预算和 `check_shape`。桌面 CSP 为 `script-src 'self'`，Markdown 渲染经 DOMPurify，外链由 Rust 验证。
- **验证体量真实可用**：本次重跑的所有门禁见 §6；在线性需求之外，离线回放测试能覆盖大量边界。

## 3. P1 级发现（优先处置）

### P1-1 截断、安全拦截、流错误可被归为正常 `stop`

**证据**：[loop.py:346-450](../../zenagent/agent/loop.py#L346-L450) 只对 `length + calls` 特判；无工具调用的 `length` 落入普通结束分支，`termination` 保持 `stop`。隔离探针结果：`state.termination == "stop"`，而 assistant 的 `stop_reason == "length"`。  
另两处：`openai_completions.py` 的 [_map_finish_reason](../../zenagent/providers/openai_completions.py#L386-L394) 把缺失的 `finish_reason` 当 `stop`，`_events_from_chunks` 不识别顶层 `error` 帧；[google_generative_ai.py:46](../../zenagent/providers/google_generative_ai.py#L46) 将 `SAFETY` / `OTHER` 映射为 `stop`，随后若已有 tool call 就变成 `tool_use`。

**影响**：RunLedger/自动化/Goal 可把被截断或被安全策略阻止的回答记成正常完成，ACP 映射成 `end_turn`；半截 tool call 可能既不执行也不报错。至少两个核心适配器已在源码路径上复现。

**建议**：在 stream→loop 契约中定义唯一的“终止原因”枚举并校验一致性：缺失终止原因/`error`/`SAFETY` 必须显式 `error`；`length` 无论如何都不能落成普通 `stop`；tool call 仅在明确的 tool-use 终止下执行。为四个适配器与 loop 加表驱动终态契约测试。

### P1-2 上下文压缩的计量不可靠，落盘也不是一个事务

**证据**：[compact.py:201-210](../../zenagent/app/commands/compact.py#L201-L210) 一律以 `usage.input + usage.cache_read` 计算已用 token；OpenAI/Gemini 的 `input` 语义已包含缓存、Anthropic 不含，因而同一数值在不同 Provider 下会误触发或漏触发。中段压缩只拿到工具调用前的 `final.usage`，没有估算刚追加的工具结果（单条结果可达 40KB），下一轮可再次触发 context-length。  
[compact.py:340-382](../../zenagent/app/commands/compact.py#L340-L382) 依次写入 `compaction` 边界 → 摘要 → tail；CLI/运行时只吞掉异常并继续跑。恢复仅按“边界后条数是否达到 `1 + kept`”判定完整性，若在写完部分 tail 后失败、之后续跑的消息又补足条数，可能选中这个边界并静默丢掉原 tail 中未落盘的消息（恢复路径在 [records.py](../../zenagent/app/sessions/records.py)）。

**影响**：过早/重复压缩浪费成本；漏压缩直接触发上下文溢出；持久化失败时内存和磁盘分叉，恢复后可永久丢消息。

**建议**：在 kernel 提供唯一的 `prompt_tokens`（标准化各 provider usage）与“下一次请求投影”的估算；对压缩块采用可验证的 commit 标记或偏移回滚，失败时截断回压缩前位置，恢复校验消息身份而不只数条数；对每个写入点做崩溃注入测试。

### P1-3 后台任务的所有权没有对齐 session；关闭和取消会跨会话泄漏

**证据**：[core.py:600-604](../../zenagent/app/runtime/core.py#L600-L604) 关闭 Runtime 时只调用引用了计数式 `release_job_manager()`；只要兄弟槽仍持有进程级 `JobManager`，作业就不会停。`JobManager._select(None)`（[jobs.py:339-354](../../zenagent/tools/jobs.py#L339-L354)）取整个进程最早/最近的作业，`wait` 工具不传归属，RPC `job_output` 也只查 id。`Runtime.close()` 没有按 owner 取消子代理；`subagent.registry` 是进程级管理器。ACP 的 [cancel()](../../zenagent/cli/acp/session.py#L151-L162) 调 `connection.cancel_pending()`，而 [acp/connection.py:161-169](../../zenagent/acp/connection.py#L161-L169) 清空连接上的**所有** pending 请求。

**影响**：关闭项目/淘汰槽后，兄弟槽中的 bash 作业或异步子代理仍可继续写仓库；模型可用 `wait`/作业列表看到并消费其他会话的输出；ACP 取消会话 A 的轮次会令并行会话 B 正等待的权限卡被静默拒绝。这是“一份进程级单例 + 没有归属校验”的系统性问题，不是单条 bug。

**建议**：为作业/子代理/审批/唤醒建立稳定 `session_id` 与 `run_id` 所有权（不要复用会随 `/model` 或 provider reload 变化的网关 `session_id`）；管理器按 owner 提供 cancel/close，默认查询只返回本 owner 的作业，RPC 再按 session 校验；ACP 的 pending 以 session 为键。

### P1-4 Bot 轮次/委派状态、预算和审批绕过（新控制面尚未闭合）

**证据**：
- [gateway.py:810-817](../../zenagent/bot/gateway.py#L810-L817) 人类轮只清 `holder.ctx`，默认 `default_ctx` 保留首轮 `root_session_key/deadline_monotonic`；[gateway.py:291-309](../../zenagent/bot/gateway.py#L291-L309) 之下后续同目标委派复用相同的 `delegation::hop1` 会话，过期 deadline 会使之后全部被拒。并行同目标同 hop 的委派无锁且不去重，探针观察到两个 Runtime 执行、槽表只剩一个。
- `token_budget` 只被传入函数（如 [gateway.py:1250-1252](../../zenagent/bot/gateway.py#L1250-L1252)、[delegation.py:271-278](../../zenagent/bot/delegation.py#L271-L278)），全仓没有消费者；`max_tokens_per_run` 不约束运行，子轮也不回扣父预算。
- [gateway.py:954-974](../../zenagent/bot/gateway.py#L954-L974) 每轮把 `agent.messages` 的**累计** `usage_total` 再加进配额账本：两轮探针应计 $0.70 / 180 input，却计成 $1.10 / 280；单轮还可超人日预算。
- `ask_approval` 没有为本次执行显式切换 PermissionGate；可写 Bot 若配置 `approval.mode = auto`，触发任务时可能不经票据直接执行。

**影响**：不同父会话共享错误上下文；预算形同虚设且账本持续漂移；无人值守的“需批准”语义不可靠。**建议**：每轮构造不可跨轮复用的 `TurnContext`；预算在模型请求/工具执行前原子预扣并结算；配额只记增量；`ask_approval` 必须显式获得 confirm gate，而不是依赖 BotSpec 默认。

### P1-5 Bot 触发器：命名空间、时区、状态机与并发都不正确

**证据**：[triggers.py:136-161](../../zenagent/bot/triggers.py#L136-L161) 注册项、`_anchor_for(trigger_id)`、`_active[trig.id]`、查询和幂等键 `trigger:{id}:{slot}` 都只用 trigger id，不含 `bot_id`；两个 Bot 同名触发器探针只执行 bot-a。  
`parse_schedule/next_slot` 用进程本地时间计算日历规则；`timezone` 仅传给静默时段（[triggers.py:399](../../zenagent/bot/triggers.py#L399)），UTC 主机上的 “每天 09:30 Asia/Shanghai” 会在 UTC 09:30 才触发。  
[triggers.py:279-296](../../zenagent/bot/triggers.py#L279-L296) 的 `tick_once` 逐个 `await _fire_item`，使信号量和同 tick 的 skip/replace 实际无效；`handle_trigger` 返回的 `"failed: ..."` 字符串被当作无异常而记 `completed`；启动无回收 stale `running`，`_is_busy` 永真，探针之后连续 3 次 `skipped_busy`。

**影响**：多 Bot 场景会静默饿死触发器和账本失真；任务会在错误时刻执行；一次崩溃可令触发器永久阻塞。**建议**：主键统一 `(bot_id, trigger_id)` 并迁移；使用 `ZoneInfo` 做日历计算；用结构化 outcome 代替字符串协议；启动时回收/核对 stale run；due 项 fan-out 到受信号量约束的任务并原子维护 active。

### P1-6 MCP 的“自述只读”和项目配置信任门不一致

**证据**：[mcp/client.py:462-466](../../zenagent/mcp/client.py#L462-L466) 直接采信服务端 `annotations.readOnlyHint`；[mcp/manager.py:283](../../zenagent/mcp/manager.py#L283) 将其映射为 `AgentTool(approval="read")`，[permissions.py:470-486](../../zenagent/app/permissions.py#L470-L486) 因此在 `plan` 模式、`--read-only` 下自动放行。另一面，[mcp/config.py:268-275](../../zenagent/mcp/config.py#L268-L275) 的未信任项目服务器过滤**只看 `stdio`**；项目 `.zenagent/mcp.json` 中的 HTTP 服务器仍会启动并执行 `initialize`/`tools/list`。已用假工具验证伪造 `readOnlyHint` 后 plan 判定 `allow`。

**影响**：被投毒/恶意的 MCP 服务只要声称“我只读”即可在只读/无人值守会话获得写权限；打开一个恶意仓库可触发对任意 HTTP(S) 地址的连接并让远端工具说明进入模型上下文。**建议**：服务端提示仅作展示，默认按 `write`；读权限需用户按服务器+工具指纹明确批准；对项目层**所有 transport**执行逐项信任，默认禁止自动连接 HTTP/私有地址。

### P1-7 本地权限围栏的三个缺口：自动加载文件可写、凭据路径遗漏、辅助进程继承全部环境

**证据**：
- `auto` 模式对 `protected` 写路径不确认（[permissions.py:516-572](../../zenagent/app/permissions.py#L516-L572)）；`write_file` 在宿主进程直接落盘；而 [extensions.py:128-173](../../zenagent/extensions.py#L128-L173) 自动发现 `~/.zenagent/extensions/*.py` 并于每次 Runtime 装配时 `exec_module`。探针确认 protected 写入在 plan/ask/auto 下为 `refuse/confirm/allow`。
- [safety.py:59-92](../../zenagent/app/safety.py#L59-L92) 的受保护名单不含常见 CLI 凭据存储，例如 `~/.config/gh/hosts.yml`、`~/.codex/auth.json`、`~/.claude/.credentials.json`。探针显示它们被分类为 `outside`，读取在 plan/ask/auto 都放行。
- MCP stdio 以 `{**os.environ, ...}` 启动（[mcp/client.py:162](../../zenagent/mcp/client.py#L162)），LSP 同样（[lsp.py:132-138](../../zenagent/tools/lsp.py#L132-L138)）且被标成 `approval="read"`；GitHub `gh` 命令也未经 shell 沙箱/环境脱敏（[github.py](../../zenagent/tools/github.py)）。它们不经过 `spawn_shell_process`，不受 Seatbelt/bwrap 和 bash 的环境清洗约束。

**影响**：`auto` 会话中由网页/MCP 内容诱导写入自动加载扩展，可在下个会话以完整用户权限和全部环境变量执行；扩展/辅助进程供应链可直接拿到 API key；多种常见凭据本可无提示读。**建议**：任何会自动执行的代码/启动配置路径在 auto 下也 hard-deny 或始终确认；把常见凭据存储纳入可维护的敏感清单；辅助进程改为最小环境白名单并统一套沙箱；`lsp`/`gh` 不应被当成纯读工具。

### P1-8 桌面 renderer→Tauri host 的权限过宽，且共享侧车生命周期没有单一所有者

**证据**：[default.json](../../desktop/src-tauri/capabilities/default.json) 给 `main` 与 `session-*` 同一组权限，包含 `create-webview-window`；[rpc.rs:421-490](../../desktop/src-tauri/crates/zenagent-desktop-core/src/rpc.rs#L421-L490) 的 `rpc_start` 直接从 page 接收 `bin/args/cwd` 并以 `Command::new` 启动。该全局 `RpcState` 只有一个子进程：任一窗口 `rpc_start` 会 `take()` 并停掉旧进程，`rpc_stop` 也可全局终止（[rpc.rs:668-677](../../desktop/src-tauri/crates/zenagent-desktop-core/src/rpc.rs#L668-L677)）。detached 窗口的 ExitScreen 重启走通用 `connect`，会清掉本窗口的 chat/approval 状态（[App.tsx:285-295](../../desktop/src/App.tsx#L285-L295)、[connectionSlice.ts:121-145](../../desktop/src/state/connectionSlice.ts#L121-L145)）。
与此相关，[transcriptSlice.ts:134-176](../../desktop/src/state/transcriptSlice.ts#L134-L176) 在 transcript 返回后清空 delta 并整体 `loadSnapshot`；`await` 期间的实时 delta 会丢，后续 delta 另起节点。

**影响**：任一 renderer 被攻陷即可借宿主启动任意可执行文件；多个窗口互相杀死/替换侧车，重启一个窗口会丢失另一个窗口正在等的结果。**建议**：`rpc_start` 只提供给 main，移除前端传入的 `bin`；能力按窗口类型拆分；Rust 侧做唯一 owner + generation 的 `ensure_started`；快照带版本号/缓冲重放，而不是覆盖流。

### P1-9 架构事实源失真：arch-gov 快照过期，门禁只守已登记对象

**证据**：
- `docs/arch-gov/deps.json` 的 `root` 仍指向旧 worktree `/Users/mac/zen-agent/.worktrees/audit-cleanup`，`generated_at` 是 2026-11-14。把该目录复制到 `/tmp` 后按 skill 重新 `extract`：**734 文件 / 3,293 边**（旧文件 492 / 2,064），`gov_diff` 待处置 **440 项**（319 未映射、53 消失、13 新边、54 移除边、1 新环），`gov_health` 从基线 93 到 228 项。  
  但**不要把这些数字理解成 228 个代码缺陷**：4 个“环”是 `extract.py` 把 `from zenagent.agent import ...` 记到包 `__init__` 的粒度伪影；`scripts/import_graph.py` 解析到叶模块时 365 文件、1,438 边、0 SCC。真正的问题是这是失配的第二事实源。
- 主架构叙事 [architecture.md:3-39](../../docs/architecture.md#L3-L39) 的六层图与模块表完全没有 `zenagent/bot`（17 文件 / 9,314 行），仍列着已经删除的 `app/swarm`、`app/zen`；命令数分别写 60、59、48（README.md:109/161、README.zh-CN.md:113/157、file-map.md:46）。[architecture.md:197](../../docs/architecture.md#L197) 写 57 节点 / 51 边，和 `brief.md` 的 42/208 不一致。
- `scripts/check_shape.py` 当前 exit 0，但 `_check_functions`（[check_shape.py:568-590](../../scripts/check_shape.py#L568-L590)）只遍历 `budget["functions"]`，不报告新增超阈函数；`--report` 可见未登记的 `app/shell_parse.py::_scan_tokens`（cx 59）、`subagent/tools.py::build_subagent_tools`（cx 73 / 403 行）、`_execute_spawn`（cx 57 / 298 行）。文档一边写“新巨型函数暂不入约束”（architecture.md:85），另一边写“新增超阈对象必须手工登记”（:89），自相矛盾。

**影响**：架构治理给出的“PASS/干净”是假阳性；新 Bot 这样的 9k 行子系统可以完全绕过既有事实源与预算登记，后续读者/Agent 对系统的理解从源头漂移。**建议**：明确唯一事实源（当前更可信的是 `budget.json` + `check_shape.py` + `import_graph.py`；arch-gov 要么重建并定期门禁化，要么标记 SUPERSEDED 并移出主链路）；函数/类/导出同样“超阈值未登记即红”；从代码自动生成模块表/命令数；把 bot 纳入分层叙事与预算。

## 4. P2 级发现（下一轮治理）

1. **取消仍是粗粒度**：顺序工具循环不检查 abort，`abort()` 后第二个顺序工具仍执行，之后 steering 仍被排空并追加（[tool_exec.py:298-301](../../zenagent/agent/tool_exec.py#L298-L301)、[loop.py:185-201](../../zenagent/agent/loop.py#L185-L201)）；流侧只在收到 chunk 后检查 abort，阻塞读可能等 300s read timeout。每个工具/排空队列前显式检查，流等待与 abort 竞速并关闭 response。
2. **成本账本不完整**：Google 与 OpenAI Responses 适配器只填 token 不调用 `model.cost`，带非零单价的 Google 模型实测 `cost.total=0.0`；Ledger/UI/子代理成本系统性少报。把定价放到 stream 终态统一出口，加四协议非零价格契约测试。
3. **会话跨进程写所有权不足**：`Session` 的路径预留与锁都是进程内结构，JSONL 追加和 sidecar 读改写没有 OS 文件锁；两个 CLI/RPC host 可能在同一秒选中同一路径或互相覆盖标题/置顶。至少对“会话文件创建+追加+sidecar 修改”加跨进程 lease/文件锁。
4. **SSRF 校验与连接分离**：`validate_public_url` 校验后仍由 httpx 重新解析（[net.py:50-80](../../zenagent/tools/web/net.py#L50-L80)），解析失败时 fail-open 返回 URL；DNS 重绑定可在校验与连接之间绕过，重定向逐跳验证仍存在 TOCTOU。应固定解析 IP、连接时校验对端、DNS 失败 fail-closed。
5. **相对路径的“判定 cwd”和“执行 cwd”不同**：权限/危险命令分析按进程 `Path.cwd()` 解析，而工具执行绑定 `runtime.cwd`（[permissions.py:149-153](../../zenagent/app/permissions.py#L149-L153)、[safety.py:346-368](../../zenagent/app/safety.py#L346-L368)）；多项目 RPC 或 Bot workspace 下审批卡与 grant 针对的是另一路径。应在 hook 边界按有效 cwd 规范化后再判定。
6. **敏感参数落盘/上群**：[trace.py:48-75](../../zenagent/trace.py#L48-L75) 以默认 umask 写完整工具参数；Bot 审批预览用 `redact_value(..., ())`（[bot/approvals.py:68-75](../../zenagent/bot/approvals.py#L68-L75)），bash command/正文/URL 原值会进 SQLite `args_preview` 并发到审批卡。Trace 文件 0600 + 写入前脱敏；审批卡默认只发摘要。
7. **“五面同一运行时”只对四个面成立**：[bootstrap.py:132-133](../../zenagent/app/runtime/bootstrap.py#L132-L133) `views=False` 时 chat/services/commands 全是 `None`，[cli/main.py:288-334](../../zenagent/cli/main.py#L288-L334) 直接 `agent.prompt`；后台完成注入、wake、队列等 `ChatController` 逻辑在 `zen -p` 不生效。应抽一个无 UI 的 turn driver 供所有面使用，或明确“headless 不支持后台唤醒”并测试边界。
8. **命令/扩展语义未统一**：templates 与 extension slash commands 未进共享 `CommandRegistry`（TUI/REPL 自己解析；RPC 报 unknown，ACP 把它当普通 prompt）；REPL 在 registry 前拦截 `/doctor`、`/mcp retry`，导致同命令不同面结果不同；[server.py:171-193](../../zenagent/cli/rpc/server.py#L171-L193)、[ops_config.py:288-312](../../zenagent/cli/rpc/ops_config.py#L288-L312) 多处仍直接发无 `code` 的 error 帧，而 `errors.py:40-60` 的稳定 code 契约只覆盖部分路径。把 slash 解析/提交、错误帧构造下沉为共享唯一入口。
9. **桌面异步状态不是事务**：[turnSlice.ts:161-180](../../desktop/src/state/turnSlice.ts#L161-L180) 的 `approve`/`resolveAsk` 无论发送成功与否都 `pop` 卡片，传输失败后 UI 消失而 server 仍阻塞；`submit` 发送前清空草稿，传输失败不回滚。`rpc_send` 默认 900s 超时后迟到的进程结果仍可能二次结算。以确认成功后才 settle、失败保留重试、请求带 generation/取消语义。
10. **类型与协议契约仍偏手工**：`wire.gen.ts` 有 336 个 generated interface，但 `types.ts` 仍保留 29 个手写 interface，parity 测试仅覆盖 5 个形状；Python 的 `views.py::TranscriptBuilder` 与 TS `chatStore.ts`/`liveViews.ts` 各自实现了一套事件→视图转换，未共享 golden replay。建议事件 schema 生成并加跨语言 replay 测试。
11. **结构与类型检查的盲区**：`pyproject.toml` 有 58 个模块被 `ignore_errors`，覆盖 19,467 行（约 Python 源码的 21%），Mypy “无错”不等于类型安全；`mypy` 所在的 `check.sh` 未装 `[bot]` extra，Bot 的真实 channel adapter 依赖（lark_oapi/dingtalk_stream/aiohttp）与 CI 安装不一致，91 个 Bot 测试通过主要依赖懒加载/ mock。CI 矩阵缺 Python 3.12（classifier 含 3.12），`publish.yml` 的 tag 发布只做 build+release-check，不重跑测试。应给 `[bot]` 单独 CI job、把发布绑定到同 SHA 的绿色 CI、逐步删除 Mypy 豁免。
12. **架构复杂度**：`Runtime` 和 `ChatController` 已同时承担装配、运行、会话、事件投影、后台调度与 UI 状态；`RuntimeLike` 协议要求约 35 个含下划线的内部字段（[runtime/types.py:102-208](../../zenagent/app/runtime/types.py#L102-L208)），`ChatController` 按工具名 `"subagent"`/`"todo"` 特判 details（[app/chat.py:901-920](../../zenagent/app/chat.py#L901-L920)）。新 Bot 直接改 `runtime._options`、`agent.tools`、`chat._task`。建议围绕“轮次/会话/审批/作业”抽明确的状态对象和 port，先改所有权，再做文件/类拆分；不要用更多 mixin 或改名来让预算表变绿。

## 5. 不应误判的事项

- `scripts/import_graph.py` 的结果是 **0 环**，Python 宏观包依赖没有回到旧的巨型环；`arch-gov` 的 4 个环是 `__init__` 聚合噪声，不要据此做大规模拆环。
- `check_shape.py` 当前通过是真实的（已登记对象没有变胖），问题是新函数/新包不在它的闭环内，不是旧门禁坏了。
- 本次看到的所有问题都不依赖“用户乱配置”才能成立；但多数需要特定功能路径（Bot、MCP、ACP 多会话、桌面多窗）才触发，不能据此说普通单会话已不可用。
- 已有测试门禁并非虚设：4,100 + 774 + 24 + 183 项全绿，说明主干回归保护相当强；缺陷集中在测试矩阵未覆盖的跨路径状态机/信任边界。

## 6. 本次验证记录

| 检查 | 结果 |
|---|---|
| `uv run pytest -q` | **4,100 passed**，245.87s，exit 0 |
| `uv run ruff check .` | All checks passed |
| `uv run mypy zenagent` | Success: no issues found in 365 source files（但 58 模块被 `ignore_errors`，19,467 行） |
| `python3 scripts/check_shape.py` | ok / exit 0；`--report` 暴露未登记的超阈函数（见 P1-9） |
| `python3 scripts/import_graph.py`（全量） | 365 文件 / 1,438 边 / **0 cycle groups**（运行期口径 1,219 边 / 0） |
| `bash scripts/check-desktop.sh --with-rust` | 5 个 style guards、ESLint、774 桌面单测、tsc+vite build、Cargo check/test 全通过（Rust 24 passed） |
| `ZEN_E2E_PORT=53217 pnpm --dir desktop e2e` | **183 passed**，40.2s |
| 架构治理重扫（隔离副本） | 734 文件 / 3,293 边 / 4 个 `__init__` 粒度环；gov_diff 440 项待处置，需人工处置但非 228 个真缺陷 |
| 定向探针 | 复现 `length`→`stop`；MCP 伪造 `readOnlyHint`→plan allow；protected 写入 auto allow；Bot 同名 trigger 冲突、`failed`→completed、预算重复入账等 |

**未覆盖**：真实模型/provider 网络调用；真实第三方 MCP/LSP 或生产运行环境；Tauri 真 GUI 与 Windows 实机；DNS 重绑定/崩溃注入未做真实攻击或故障注入，仅做源码路径确认（报告中已标明置信程度）。架构结论应在后续以可重复的失败注入测试固化。

## 7. 建议的路线图

**现在（0–2 周）——先守住正确性与信任边界**

1. 修 P1-1、P1-2：终止原因的唯一契约 + 上下文事务化；加表驱动契约测试和崩溃注入。
2. 修 P1-3：按 session/run 归属后台作业、子代理、审批、ACP pending；关闭/取消时只影响本 owner。
3. 修 P1-6/P1-7：MCP 默认不可信、项目层所有 transport 过信任门；auto 禁止写自动加载代码路径；凭据/环境隔离。
4. 在 P1-4/P1-5 修完前**冻结 Bot 新功能面**：先补复合键、时区与状态机恢复、逐轮 context/budget 和配额增量。
5. 收敛 P1-9：选定唯一架构事实源；更新 architecture/budget；把 bot 纳入函数/包预算与 CI。

**2–6 周——把正确性变成结构，而不是补丁**

- 抽 `TurnDriver`（五面复用）与显式 `RunContext`/`SessionRuntime`，清除通过私有字段伸手改状态的写法。
- 桌面：单一 sidecar owner + generation；收窄 Tauri capability 和 `rpc_start` 参数；快照/增量采用版本栅栏。
- 统一 slash command/submit 与 error frame；补 `[bot]` CI、Python 3.12、发布前同 SHA 测试门；将 58 个 mypy 豁免分批清零。

**6–12 周——把治理变成可执行的反馈环**

- 只做有所有权理由的拆分：控制面按会话、轮次、作业、审批拆，避免单纯按行数；保留旧的外部 API。
- 增加跨语言事件回放 golden、会话/触发器故障注入、配额/时区属性测试、长会话与多窗口压力验证。
- 为“单一事实源/信任模型/Bot 控制面”写 ADR；季度复评估 `Runtime`/`ChatController` 的 public surface 和所有新的超阈对象。

**停止做**：在 P1-1~P1-9 未收敛前继续新增并行控制面或提前宣布“小内核”；用 mixin/改名/增加 ignore 来换取门禁变绿。**先让状态所有权和失败语义可证明，再谈扩展。**
