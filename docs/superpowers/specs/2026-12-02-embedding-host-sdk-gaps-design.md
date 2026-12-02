# 嵌入式宿主（非 coding agent）的 SDK 缺口

日期：2026-12-02
状态：待实现（下游 zen-bot 阻塞在此）
提出方：zen-bot（dock 里的 DingTalk bot 运行时）

## 意图 / 为什么

`py.typed` 之后，本仓库把"怎么嵌"写清了一次：公开面是 `zenagent.__all__` +
`Runtime`/`RuntimeOptions` + `ChatController` + `app.views` 的视图类型，定位是
**一方下游的便利层**。zen-bot 就是那个"一方下游"。

zen-bot 现在的做法是**不用 `Runtime`**：自己 `Agent(...)` + 自己挂
`ContextGuard` + 自己挂 `app.transcript_tail.TranscriptTail`，还因为「上游没导出
装配函数」在 bot 仓库里复制了一份 `assemble_agent`（该函数只在未合并的
`feat/assemble-agent` 分支上，落后 main 44 个提交）。这套手工接线的注释里自己写着
「重写写盘逻辑必然与 zen 的格式漂移，破坏 resume 与 compaction」——它靠复制上游
内部模块来避免漂移，这正是 SDK 面本该吸收的东西。

**目标**：让"不是 coding agent 的宿主"（聊天 bot、任务执行器、任何有自己人设和
自己会话落盘位置的嵌入方）能够**只用承诺面**跑起 `Runtime` + `ChatController`，
从而删掉 bot 侧全部私有 import 与复制品。

## 现状（我实测的证据，不是读文档得出的）

用一个最小脚本在临时工程里 `Runtime.bootstrap(RuntimeOptions(tools=[...],
profile=AgentProfile(skills=False, templates=False, plugins=False, mcp=False,
context_files=False)), stream_fn=fake)` 跑通了 `ChatController.submit` →
模型调工具 → 工具真执行 → transcript 落盘 → 视图渲染。**大部分能力是好的**，
下面三条是硬缺口。

### 缺口 1（阻断级）：宿主无法给出自己的系统提示

- `AgentProfile.extra_prompt` 是**追加**，不是替换
  （`zenagent/app/runtime.py:469`，`PromptContext.extension_fragments`）。
- 实测：`AgentProfile(extra_prompt="YOU ARE SUPPORT BOT X...")` 之后
  `rt.agent.system_prompt` 仍有 1304 字符的 coding-agent 基础提示（"你在用户的仓库
  里工作"、bash 用法、todo 政策、子代理手册），人设被压在最后一行。
- 对聊天 bot 这是**主动伤害**：它在教模型使用它根本拿不到的工具。
- **讽刺的是管线已经存在**：`PromptContext.system_override`
  （`zenagent/prompts/__init__.py:89`）在 `compose_system`
  （`zenagent/prompts/__init__.py:152`）里的语义**正是**"只用这段文本、不要基础
  block"，但**全仓库没有一个调用方设置它**。缺的是把它接出来。

### 缺口 2（阻断级）：宿主无法决定会话文件落在哪里

- 平台侧（`zen-bot/packages/application/src/sidecar_runtime.ts:172`）的
  `transcript_path` 是权威：Session key 由平台算
  （`org/.../bot/.../conv/.../thread/...`），一个 key 一个 JSONL，落点由平台钉住。
- `RuntimeOptions.resume` 只能**恢复已存在**的文件：
  `Runtime._open_session`（`zenagent/app/runtime.py:390`）在文件不存在时
  `runtime.warnings.append(t("runtime.no_resume", ...))` 然后回落到
  `use_new_session()` → `unique_session_path(root=self.root)`。
- 实测：传一个不存在的目标路径 → warning `no session to resume (...)`，
  session 落到 `~/.zenagent/projects/<hash>/sessions/<timestamp>.jsonl`。bot 不能
  接受这个路径，也不能事后改名（平台已经记账）。
- 现有变通：boot 之后 `rt.session = records.open_session(wanted, lazy=True)`
  —— 实测有效（session setter 会建 artifact sink、绑 lease、rebind todo/task
  tool），但这是**用内部模块绕过公开面**，正是本次要消除的形态。

### 缺口 3（非阻断，但每个 bot 进程都在付）：boot 无条件获取 coding-agent 的资源

`Runtime.bootstrap` 在任何宿主下都执行：

| 位置 | 代价 |
|---|---|
| `zenagent/app/bootstrap.py:183` `acquire_job_manager()` | 后台 bash 任务管理器；bot 的默认工具集里没有 bash，永远用不上 |
| `zenagent/app/bootstrap.py:189` `acquire_clients()` | 进程级 LSP client 缓存；同进程多个 bot 槽位共享它 |
| `zenagent/app/bootstrap.py:249` `build_task_tool(...)` | 子代理工具；bot 用不到，白建一个 |
| `zenagent/app/bootstrap.py:176` `journal_for(...)` | `BackupPolicy.enabled` 默认 `True`（`zenagent/app/journal.py:54`），每条消息写完都给写盘做一次快照日记；bot 的会话目录会持续长大 |

这些不是 bug（对 coding agent 全都有用），但对一次性回答一条群消息的 sidecar 是
纯开销，而且 `_jobs_acquired` / `_lsp_acquired` 是进程级引用计数，一个宿主里跑 N 个
bot 就是 N 份账。

## 方案（建议，实现者可在不违反下面"必须"的前提下调整形状）

### 必须（bot 的切换依赖这三条）

#### 1. `RuntimeOptions.system_prompt: str | None = None`

- 语义：**替换**基础 system blocks，只保留这段话（"你是一个钉钉群里的客服 bot，
  只能用 reply_to_channel 说话"）。不是追加。
- 落点：`Runtime._build_prompt`（`zenagent/app/runtime.py:447`）在构造
  `PromptContext` 时，若 `options.system_prompt is not None` 则设
  `system_override=options.system_prompt`（并在该分支跳过 context files / skills
  索引 / extension fragments —— 它们对 coding agent 有意义，对自定人设是噪声）。
- 必须与 `compose_system` 的 `system_override` 分支**行为一致**（它已经写好了）。
- 必须与 `_prompt_with_mode`（`zenagent/app/runtime.py:324`）相容：mode note 是
  追加的，bot 不设 mode（默认 `ask`）；`plan`/`auto` 的 note **不应**贴到
  override 之后，否则 bot 的人设会带上一段"计划模式"的说明。请在这条上做决定并
  写测试钉住。
- `AgentProfile.extra_prompt` 行为**不变**（仍然是追加），不要改它的语义。

#### 2. `RuntimeOptions.session_path: Path | str | None = None`

- 语义：**用这个路径**，新建还是接着写由文件是否存在决定。存在 → load
  （等价今天的 `resume`）；不存在 → 拿它当新会话的路径，**lazy**（不建文件，第一次
  写盘才出现，与今天的 `use_new_session` 一致），并且**不产生 `no_resume` warning**。
- 落点：`Runtime._open_session`（`zenagent/app/runtime.py:390`）。
- 必须让 `runtime.session.path` **等于**传入的路径（bot 会断言这一点）。
- 必须处理"父目录不存在"：`use_new_session` 里有
  `contextlib.suppress(OSError): session.path.parent.mkdir(parents=True, ...)`，
  新路径也要这样（平台可能已经建好，也可能没有）。
- 必须与 `resume` 的优先级明确：两者同时给时**报错**或 `session_path` 优先，
  二选一并写进 docstring 与测试。
- 必须让 `unused_session` / `_drop_unused_session`（`Runtime.close`）仍然正确：
  一个路径由平台钉住、但一个字都没写的会话，close 时不该被 unlink 掉平台的账。

#### 3. `zenagent.app.views` 必须导出 `TranscriptBuilder`，或提供等价的公开入口

- 现状：`ChatController.transcript` 返回 `list[TranscriptView]`，可以直接遍历
  （够 bot 用）；但要自己把 `AgentEvent` 变成视图（例如 wire 上要发"工具卡片的
  增量"），就得用 `TranscriptBuilder`——它在 `zenagent/app/views.py` 里、有
  `__all__`，但**没有出现在 `docs/guide/rpc-sdk.md` 承诺的公开面清单里**。
- 请求：把它写进 `docs/guide/rpc-sdk.md` 的公开面那段（或者明确说明"要自己渲染请
  用 ChatController 的快照，不要用 builder"）。**文档定调即算完成**，不需要改代码。
- 理由：py.typed 的定位是"注解即契约"，那契约清单就必须完整；下游不敢用一个
  文档里没写的东西。

### 建议（不阻断 bot 切换，但每个嵌入方都会碰）

#### 4. `RuntimeOptions` 上放行/关掉 coding-agent 的资源

最小形态是一个开关，而不是五个字段。建议 `RuntimeOptions.coding_scaffolding:
bool = True`（或复用一个已有的 profile 字段名），`False` 时：

- 跳过 `acquire_job_manager()` / `acquire_clients()`（以及 close 时的成对释放）；
- 跳过 `build_task_tool(...)`（`runtime.task_tool` 保持 `None`，已有代码用
  `getattr` 保护过）；
- `journal_for(...)` 用 `BackupPolicy(enabled=False)`。

要保证 `Runtime.close` 在从未 acquire 的情况下不解引用计数（现有实现已经用
`if self._jobs_acquired:` / `if self._lsp_acquired:` 保护，照着做）。

#### 5. `ContextGuard` 的公开身份

- `zenagent/config.py` **仍在 mypy 棘轮里**（CHANGELOG v0.16.7 明确说还剩 60 个
  模块，`config` 是其中之一），但 bot 目前 `from zenagent.config import ContextGuard`。
- 如果 4 不做，宿主还得自己要 guard。请在下列两者中选一个并写进文档：
  (a) 把 `ContextGuard` 移进承诺面（移出棘轮）；
  (b) 明确说"嵌入方不要自己构造 guard，用 `Runtime`"。

#### 6. 一个 `examples/unattended_bot.py`

用 `RuntimeOptions(tools=[reply_tool], system_prompt=..., session_path=...)` +
`ChatController` 跑一轮，把 `AgentEvent` 投影成 wire 帧。这个例子同时是上面三条的
验收测试。

## 非目标

- 不改 RPC 协议、不改 wire 帧、不动 `zenagent.types` 的联合。
- 不为"多租户"或"多 bot 同进程"重设计 `Runtime`（引用计数的语义保持不变）。
- 不做 `.pyi`、不做向后兼容垫片（沿用 py.typed 的既有策略）。
- 不改 `AgentProfile.extra_prompt` 的语义。

## 验收（可以直接变成测试）

1. `Runtime.bootstrap(RuntimeOptions(system_prompt="X", session_path=P, ...))`
   之后：`rt.agent.system_prompt` 里**不含**任何基础 block（可断言不含
   `"cwd"`/工具清单/子代理手册的标志句），且 `rt.session.path == P`。
2. 同一路径二次 boot：接着写（消息数不是从 0 开始），且 `warnings` 里没有
   `no_resume`。
3. `P` 的父目录不存在时不抛错；第一次写盘前 `P` 不存在。
4. `ChatController.submit` → `wait_for_idle` 一轮后，`P` 存在且是一行一个 JSON
   消息（与现有 `records` 格式逐字一致）。
5. 若实现 4：`coding_scaffolding=False` 时 `rt.task_tool is None`、
   `rt._jobs_acquired is False`，且 `close()` 不抛错。
6. `mypy zenagent` 仍然全绿（`runtime.py` 已在棘轮外，新字段必须带注解）。

## 风险

- **`system_override` 与 mode note 的交互**最容易做错：一个 bot 拿到 `auto` 模式的
  note 会开始遵守纯编造的子代理纪律。请用测试钉死"override 时不追加 mode note"，
  或者在文档里明确这一行为。
- **`session_path` 与 lease**：`Runtime.session` 的 setter 会
  `leases.bind_session_lease(self, session.path)`；平台已经用自己的
  `session_lease` 概念（`~/.zenagent/locks/<sha256>.lock`）保证一个 Session 一个
  writer。新路径必须走同一个 setter，不要另开一条赋值路径。
- **不要**为了满足嵌入方把 `Runtime` 变成"可选的 Session"——§4.4 的
  "权威 transcript 在 JSONL" 是下游整个设计的基础。
