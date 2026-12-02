# 嵌入式宿主的公开面补齐（实现设计）

日期：2026-12-02
状态：待批准（批准后转 writing-plans）
上游请求：`docs/superpowers/specs/2026-12-02-embedding-host-sdk-gaps-design.md`
下游来源：`zen-bot/docs/superpowers/notes/2026-12-02-upstream-asks.md`
已定：宿主系统提示采用 **A 方案** —— 替换基础 block，`AgentProfile.extra_prompt` 仍然追加。

## 意图

让"不是 coding agent 的宿主"（聊天 bot、任务执行器）只用公开面跑起
`Runtime` + `ChatController`：自己的系统提示、自己的会话落点、不要 coding-agent
的后台脚手架。下游 zen-bot 阻塞在此，三条阻断项到位才切换；切换后删掉它仓库里的
私有 import 与 `assemble_agent` 复制品。

## 目标

1. `RuntimeOptions.system_prompt` —— 替换基础系统提示。
2. `RuntimeOptions.session_path` —— 宿主钉住会话文件，存在则续写、不存在则懒建。
3. `docs/guide/rpc-sdk.md` 的公开面清单补上 `TranscriptBuilder`（纯文档）。
4. `RuntimeOptions.coding_scaffolding` —— 一个开关关掉后台脚手架。
5. `ContextGuard` 给出明确身份（纯文档：走 `Runtime`，不要自己造）。
6. `examples/unattended_bot.py` —— 离线可跑，同时是 1/2/4 的验收。

## 非目标

- 不改 RPC 协议、wire 帧、`zenagent.types` 的联合。
- 不为多租户 / 多 bot 同进程重设计 `Runtime`；引用计数语义不变。
- 不加 `.pyi`、不加向后兼容垫片。
- 不改 `AgentProfile.extra_prompt` 的语义。
- 不合并 `feat/assemble-agent`。
- 不动 `compose_system` 的既有行为（prompt goldens 是字节级契约）。

## 约束（实测得出，决定代码放哪里）

**`zenagent/app/runtime.py` 只有 10 行额度。** `docs/architecture/allowlist.json` 把它
记在 **863** 行（= 当时真实 853 + 10 余量），本文件现在 **853** 行，而 gate 的规则是
"allowlisted 文件只能缩、不能涨过记录值"。旁注还写着 2026-12-31 前要还账。

结论：**新逻辑不进 `runtime.py`**。放进新模块 `zenagent/app/embedding.py`，
`runtime.py` 只留字段与钩子，并借这次把 `_build_prompt` 的实现整体搬走（净减 ~17 行，
顺手还账）。不抬高 allowlist 的数字。

其余约束：`py.typed` 下注解即契约（新字段必须带注解，`runtime.py` 在棘轮外）；
`tests/golden/` 钉住提示字节；CI 就是 `scripts/check.sh` 那一套。

## 决策

### D1 `RuntimeOptions.system_prompt: str | None = None`（A 方案）

非 `None` 时 `_build_prompt` 走 override 分支：

| 通道 | override 时 |
|---|---|
| 基础 system blocks | 由 `system_prompt` 整段替换 |
| `profile.extra_prompt` | **仍然追加**在 `system_prompt` 之后（"追加"语义不变） |
| context files / skills 索引 / memory 索引 | 跳过（传空串；`compose_system` 对空串不渲染） |
| extension fragments（`_extension_prompt`）与 `extension_sections` | 跳过；若原本非空，`runtime.warnings` 记一条英文说明（照 `_note_session_scope` 的先例，不进 i18n 目录） |
| mode note（plan/auto） | **不追加**。`_prompt_with_mode` 在 override 下直接返回 `_base_prompt`，也不改 `prompt_report` |
| `include_mode` | 维持现状 `False`（`compose_system` 内部不加 mode block） |

- 语义：`system_prompt` 替换的是**基础提示**，profile 的其它追加通道仍归 profile 管；
  bot 那边五个开关本来就全关，所以它拿到的就是纯人设。
- `""` 按 override 处理（显式给空提示），不特殊对待。
- 实现落在 `embedding.build_prompt`，`runtime._build_prompt` 变成转发：
  ```python
  def _build_prompt(self, tools: list) -> str:
      rendered = build_prompt(self, tools)
      self._base_prompt_report = rendered
      self.prompt_report = rendered
      return rendered.text
  ```
- 为什么不改 `compose_system`：它的 override 分支已经正确，golden fixtures
  还把 override 当成一个维度在钉；改动只会制造字节级 churn。

### D2 `RuntimeOptions.session_path: Path | str | None = None`

- 存在 → `records.open_session(path, cwd=root)`（等价今天的 `resume`）。
- 不存在 → `records.open_session(path, lazy=True, cwd=root)`，第一次写盘才出现文件。
- `runtime.session.path` **严格等于**传入值：不 `resolve()`、不改写（符号链接与相对
  路径保持调用方给的样子）。父目录不存在时 `suppress(OSError)` 下 `mkdir(parents=True)`。
- **契约：一个 `Runtime` 绑定一个会话文件，启动时钉一次。** 下游的进程模型就是"一个进程
  服务一个 bot session"（`zen-bot/agent/zenbot_runtime/main.py` 的模块 docstring；
  `init` 帧必须带 `session_path`，收到第二个 `init` 直接拒绝），所以**运行期换会话不在
  本次范围**。将来若要支持，`Runtime.switch_session` 会撞上同一条 `legacy (unscoped)`
  警告，届时应把 skip 规则下沉到 records 层，而不是在 `switch_session` 里再抄一遍。
- **不加入 `_created_sessions`** —— `close()` 的 `_drop_unused_session` 因此永远不会
  unlink 平台钉住的路径；`runtime.unused_session` 对它恒为 `False`。
- 与 `resume` 同时给 → **`ValueError`**（docstring + 测试钉住）。不静默优先，两种写法
  同时出现只可能是调用方 bug。
- **跳过 `_note_session_scope`**：平台路径不在 `~/.zenagent/projects/<key>/sessions/`
  下，`project_key_for_session` 必然返回 `None`，不跳过的话第二次 boot 起每次都会多一条
  `legacy (unscoped) session` 警告。该检查只为 zen 自己的 projects 布局服务。
- 仍然 `_touch_project()`。
- 必须经 `runtime.session` setter 赋值（artifact sink / lease / todo / task 重绑都在里面）。
- 落点：`bootstrap.py:174` 那个分支调用 `embedding.attach_session`；`runtime._open_session`
  保持只处理 `resume`（它不知道 `session_path`，也就不会有人从别处传进来）。
- 注意 `runtime._options` 在 bootstrap 里**晚于** `_open_session` 赋值，所以这一段必须用
  局部 `options`，不能回头读 `self._options`。

### D3 `TranscriptBuilder` 进公开面（纯文档）

`docs/guide/rpc-sdk.md` 的公开面清单补 `TranscriptBuilder`，并给 5 行示例：
`builder = TranscriptBuilder()` → `agent.subscribe(lambda e: builder.apply(e))` →
`builder.views` 就是 `ChatController.transcript` 同款 `list[TranscriptView]`。
理由：`apply` 的返回值就是"要不要重绘"，wire 增量帧要自己投影事件时绕不开它。

### D4 `RuntimeOptions.coding_scaffolding: bool = True`

`False` 时 `bootstrap` 跳过五处：

| 位置 | 现状 | `False` 时 |
|---|---|---|
| `bootstrap.py:176` `journal_for(...)` | `BackupPolicy.enabled=True`，每条消息都做写盘快照 | `runtime.journal = None`（`attach_journal` / `/restore` 自然关闭） |
| `bootstrap.py:241` `build_task_tool(...)` | 子代理工具 | `runtime.task_tool` 保持 `None` |
| `bootstrap.py:342` `AutoTitler` + `HintCache` | 每个新会话多一次模型调用 | 不挂 |

**实现修正（2026-12-02，评审发现）**：`acquire_job_manager()` / `acquire_clients()`
**不在开关内**，无条件获取。原稿把它们列进来，是以"纯开销"为前提；实测两者只是
计数器（`acquire_clients` 就是 `_refs += 1`，`JobManager` 是个空字典对象）。而默认工具集
里仍注册 `bash` / `lsp`，它们**惰性**获取同一个单例——跳过 acquire 就没人 release，
`close()` 不回收，同进程里另一个 runtime 的 close 还会把引用计数清零、误杀它。开关
真正省下的是每条消息一次写盘快照（journal）与每个新会话一次模型调用（titler）。

`close()` 已有 `if self._jobs_acquired:` / `if self._lsp_acquired:` 保护，不用改。
**auto-titler 折叠进这个开关是本次的扩展**：下游清单没列它，但它和上面四项同类——为
zen 自己的会话 UI 服务的后台便利件，对平台已经管着 session key 的宿主持纯开销（一次
额外模型调用）。docstring 写清楚：只有工具集里没有 bash/task 的宿主才该关；将来若真有
宿主想要标题，再单开字段（additive）。

### D5 `ContextGuard` 走文档路线

在 `docs/guide/rpc-sdk.md` 的 py.typed 段落补一句：嵌入方不要 `from zenagent.config
import ...`，`Runtime` 建好的 `runtime.guard` 就是该用的那个；`zenagent.config` 仍在
mypy 棘轮里，不作为契约面。不改代码、不动棘轮（`config` 移出是 60 个模块的账）。

### D6 `examples/unattended_bot.py`

- `Runtime.bootstrap(RuntimeOptions(tools=[reply], system_prompt=..., session_path=...,
  profile=AgentProfile(skills=False, templates=False, plugins=False, mcp=False,
  context_files=False), read_only=True, coding_scaffolding=False), stream_fn=offline)`
- `reply_to_channel` 工具：`approval="read"`，返回 `ToolResultAgent`。
- 复用 `custom_tool.py` 的 fake `StreamFn` 手法，**离线可跑**、不需要 key；把
  `AgentEvent` 投影成 wire 帧 dict 打印出来。
- `main() -> int` 断言式返回（system prompt 严格等于传入值、session 文件写出来了、
  工具真被调用），同 `custom_tool.py`。
- `examples/README.md` 表格加一行；`tests/test_examples.py` 的 `NAMES` 加名字 + 一个
  实跑用例。

## 改动清单

| 文件 | 改动 |
|---|---|
| `zenagent/app/embedding.py` | 新增。`attach_session(runtime, path, resume)`、`build_prompt(runtime, tools)`（含 override 分支与丢弃 extension 文本的 warning） |
| `zenagent/app/runtime.py` | `RuntimeOptions` +3 字段；`_build_prompt` 变 5 行转发（净减 ~17）；`_prompt_with_mode` override 早退（+3） |
| `zenagent/app/bootstrap.py` | session 分支（+4）；`coding_scaffolding` 五个 `if`（+8）；其余不动 |
| `docs/guide/rpc-sdk.md` | 公开面 + `TranscriptBuilder` 示例 + `ContextGuard` 段落 + 新字段一段说明 |
| `examples/unattended_bot.py` | 新增 |
| `examples/README.md` | 表格 + 命令各加一行 |
| `tests/test_embedding_host.py` | 新增，约 9 个用例（见验收） |
| `tests/test_examples.py` | `NAMES` + 实跑用例 |
| `CHANGELOG.md` | 一个 `### Added` 块，点名三个字段与两条文档决定 |

## 验收

下游那 7 条，逐条落成测试：

1. `system_prompt="X"`、`extra_prompt=""` → `rt.agent.system_prompt == "X"`（严格相等）；
   不含 `"cwd"` / 工具清单 / 子代理手册标志句。
2. 同路径二次 boot：消息数不从 0 开始；`warnings` 里**既无 `no_resume` 也无
   `legacy (unscoped)`**。
3. 父目录不存在不抛错；写盘前 `P` 不存在。
4. `ChatController.submit` → `wait_for_idle` 后 `P` 存在，逐行 JSON 与现有 `records` 同格式。
5. `coding_scaffolding=False`：`task_tool is None`、`_jobs_acquired is False`、
   `journal is None`，`close()` 不抛。
6. `mypy zenagent` 全绿；`scripts/check.sh` 全绿。
7. wheel 仍含 `py.typed`（现有 gate 已覆盖）。

本次新增：

8. `system_prompt` + `extra_prompt="Y"` → 提示是 `"X\n\nY"`（A 方案钉死）。
9. `system_prompt` + `mode="plan"` → 不含 plan note；且 `set_mode("auto")` 之后仍不含。
10. `session_path` 与 `resume` 同时给 → `ValueError`。
11. `session_path` 且无消息 → `close()` 后文件仍不存在（懒建），`unused_session is False`。
12. `coding_scaffolding=False` + 有 extension prompt 文本时 → 有 warning 且提示里没有它
    （这条归 8 的分支）。

## 风险

- **override 与 mode note** 最容易做错：bot 拿到一段编造的子代理纪律就是事故。测试 9
  在 `_prompt_with_mode` 两侧都钉（直接切 mode 与 `set_mode`）。
- **`session_path` 与 lease**：必须走 setter，lease / artifact sink / todo-task 重绑都靠它。
- **`_created_sessions` 是 close 的删除名单**：session_path 一旦混进去就会删平台的账。
- **行数预算**：实现时先看 `scripts/check_architecture.py` 的输出，别把 `runtime.py`
  顶上 863；超了就继续往 `embedding.py` 搬，不抬数字。
- **提示字节**：`compose_system` 不动，goldens 不应有任何 diff；出现 diff 说明走错了路。
