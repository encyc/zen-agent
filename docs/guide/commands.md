# 斜杠命令

TUI 与 REPL **共用同一个** `CommandRegistry`（`zenagent/app/commands/registry.py`，60 条内置命令）：
`/help` 列出全部命令，裸命令（如 `/model`）在 TUI 打开选择器、在 REPL 打印文本。
不认识的 `/xxx` 会得到**未知命令**提示（REPL 打印 `未知命令：/xxx（试 /help）`，TUI 在转录区
给一条 notice），**不会**被当作普通提问发给模型；如果名字匹配 prompt 模板
（`.zenagent/commands/*.md` 的 `/name args`）或扩展注册的命令，则展开模板 / 执行扩展命令。

表格里的命令名都可以直接配 Tab 补全；带参数的命令见每节末尾的说明。

## 通用

| 命令 | 作用 |
|---|---|
| `/help` | 列出全部命令 |
| `/quit` | 退出应用（Ctrl+D 也可以） |
| `/exit` | 退出应用（`/quit` 的别名） |
| `/settings` | 打开设置 |
| `/fresh` | 重置临时显示状态（不清会话） |

## 会话与历史

| 命令 | 作用 |
|---|---|
| `/new` | 开始新会话 |
| `/clear` | 清空可见对话 |
| `/sessions` | 浏览、恢复或 fork 会话（`all` 含跨项目与 legacy） |
| `/session` | 显示本会话的模型、上下文与花费 |
| `/rename` | 重命名当前会话 |
| `/pin` | 置顶/取消置顶当前会话 |
| `/fork` | 把本会话复制成分支并切换过去 |
| `/import` | 加载会话文件并继续它 |
| `/compact` | 立即压缩对话（写新会话文件，旧文件不动） |
| `/undo` | 撤回上一轮（同样写新文件，可恢复） |
| `/retry` | 重跑上一轮 |
| `/handoff` | 生成交接文档后压缩会话 |
| `/shake` | 丢弃工具结果/图片/思考，不重新总结 |
| `/export` | 把当前会话导出为 markdown |

`/sessions`、`/fork`、`/import`、`/shake` 会写**新的**会话文件：`/undo`、`/fork`、`/compact` 都不改写历史。

## 模型与运行模式

| 命令 | 作用 |
|---|---|
| `/model` | 浏览并切换模型（下一轮生效）；参数用 `provider/模型名`（如 `opencode-go/deepseek-v4-pro`），裸模型名只在目录里唯一时可用 |
| `/thinking` | 查看或设置推理等级：`off`｜`low`｜`medium`｜`high`｜`max` |
| `/mode` | 设置运行模式：`plan`｜`ask`｜`auto` |
| `/plan-review` | 复核 plan 模式下产出的计划，批准后切到 `auto` |
| `/lang` | 设置界面语言：`auto`｜`en`｜`zh` |
| `/theme` | 设置配色主题：`auto`｜`dark`｜`light`（REPL 另接受 legacy 主题名或 JSON 路径，如 `/theme solarized`） |

`/mode`、`/thinking`、`/model` 的参数都支持 Tab 补全；不带参数时 TUI 打开选择器、REPL 打印当前值。

## 输入与附加

| 命令 | 作用 |
|---|---|
| `/image` | 为下一条提示附加图片（`/image <path>`） |
| `/images` | 列出已附加图片，或 `/images clear` |
| `/add-dir` | 记录一个额外工作目录 |
| `/remove-dir` | 取消记录额外目录 |
| `/dirs` | 列出工作目录与额外根 |
| `/copy` | 复制文本、上一条回答、或其中第 `<n>` 条链接 |
| `/urls` | 列上一条回答里的链接（编号 + 长度） |
| `/open` | 在浏览器里打开上一条回答的第 `<n>` 条链接 |
| `/btw` | 旁路提问，不污染主上下文 |

`/copy` 有三种形态：不带参数复制上一条回答、纯数字（`/copy 2`、`/copy #2`）复制第 2 条链接的**原始字节**、
其它参数按字面文本复制。链接是从原始 markdown 文本里抽的（`zenagent/app/links.py`），不是渲染层，
所以代码块里的长 URL 也能拿到完整版本。

## 诊断与工具

| 命令 | 作用 |
|---|---|
| `/doctor` | 运行环境检查 |
| `/tools` | 列出模型可调用的工具（含 MCP、skill、扩展注册的） |
| `/skills` | 列出发现的 skills（会重新扫描目录） |
| `/reload` | 重新发现 skills、模板与扩展，当场生效 |
| `/mcp` | 重连 MCP server 并刷新工具 |
| `/desktop` | Computer Use：`status` 看状态、`on`/`off` 启停内置 server、`raw on`/`off` 在会话内展开 75 个原始工具 |
| `/usage` | 本会话的 token 与花费总计 |
| `/context` | 上下文窗口占用情况 |
| `/todo` | 查看 todo 列表：TUI 打开可编辑浮层（与模型 `todo` 工具共用 `<session>.todo.json`），REPL 打印只读文本 |
| `/memory` | 查看与编辑项目记忆库（`on`/`off` 开关，TUI 面板 / REPL 文本） |
| `/sandbox` | 查看或切换 OS 执行沙箱模式（`status` / `auto` / `workspace-write` / `read-only` / `off`） |
| `/metrics` | 查看当前与近期落盘的运行指标（turns / tools / tokens / spend） |
| `/checkpoints` | 查看模型侧上下文 rewind checkpoint 与历史分支，或 `/checkpoints clear` 清除当前投影 |
| `/secrets` | 管理 provider API key（设置/清除/连通测试；`/secrets <ENV>` 直达该行。TUI 面板 / REPL 文本列表） |
| `/plugins` | 浏览已装插件与内置目录：enter 开关、i 安装、x 卸载（TUI 面板 / REPL 文本列表） |
| `/limits` | 编辑预算旋钮（[limits] 等表：回合数、上下文、花费；enter 改值、r 重置。TUI 面板 / REPL 文本列表） |
| `/runs` | 查看项目 run 账本（每次 agent 运行一条记录：状态、时长、花费；enter 看单条详情） |
| `/worktrees` | 查看 git worktree 全景（只读；切换需用 `--cwd` 重启） |
| `/review` | 打开 Git 变更审阅面板（diff、暂存、丢弃确认、提交与日志） |
| `/goal` | 设置/查看/控制会话目标：`/goal <objective>`、`/goal --check "<cmd>" --budget N <objective>`、`/goal pause|resume|clear` |
| `/swarm` | 在当前 Coding 会话按需激活多 Agent 协作编队：`/swarm <任务>`、`/swarm status`、`/swarm stop`、`/swarm resume [name]`、`/swarm close [--force]` |
| `/router` | 查看或开关 Provider Router 模型路由：`/router`、`/router on`、`/router off` |
| `/ssh` | 查看、检查或测试已配置的 SSH 主机：`/ssh [list \| show <alias> \| test <alias>]` |
| `/jobs` | 列出还在跑的后台作业，或 `/jobs kill <id>` 终止一个（`bg_N` 是 bash 作业） |
| `/subagents` | 列出正在运行的子代理，或插话/终止/看日志（`sub_N`：`/subagents steer <id> <msg>`、`/subagents kill <id>`、`/subagents logs [id]`） |
| `/hotkeys` | 显示当前键位 |
| `/trace` | 显示 trace 文件路径（启动时带 `--trace` 才有） |
| `/search` | 联网搜索，或打开搜索设置 |
| `/restore` | 恢复上一次 agent 运行改动的文件（`/restore list` 列历史运行） |

### 目标（goal）

`/goal <objective>` 设置一个**会话级**目标并立即开始第一轮；目标在每轮正常结束后由独立检查
判定，未完成且未超预算就自动续跑。

- `/goal --check "<command>" <objective>`：用用户提供的确定性命令判定完成（退出码 0 = 达成）；
  命令由 controller 执行，模型不能改，也不会写进续跑 prompt。
- `/goal --budget N <objective>`：把本目标的轮次上限设为 N（`0` = 不设上限）；token（默认 2M）
  和 wall-clock（默认 4h）来自 `[limits.goal]`（桌面 Settings → 参数与预算，或手改
  `~/.zenagent/config.toml`；同样可以设成 `0` = 不限），到顶会硬中断当前 run，不再开新轮。
- `/goal` 查看目标、预算和最近一次判定；`/goal pause` 只停止后续续跑，不中断当前轮；
  `/goal resume` 恢复 paused/blocked；`/goal clear` 清除。
- 应用退出即暂停，重开恢复 active 目标；带 `check` 的目标在重启/导入后恢复为 paused，
  需要 `/goal resume` 确认后才会执行命令。设置里的「离开会话时暂停目标」决定切换 session
  时是保持 active 还是置 paused。

### 多 Agent 协作编队（swarm）

`/swarm <任务>` 在当前项目 Coding 会话内按需激活多 Agent 编队（未激活时零工具、零提示词开销）：

- 当前主 Agent 自动成为 Coordinator，获得 `swarm`、`post_message`、`read_board`、`swarm_wait` 四件套工具；
- 支持单成员、批量（`n`）与分片（`tasks`）派生、上下文 `fork`、热切换模型、Worker 二级 helper 招募，以及 `inherit` / `share`（独立 git worktree）/ `branch` 工作区隔离；
- 全员共享公开消息板，以 `@name` / `@all` 驱动零成本事件休眠与原地复活；Desktop 右侧栏自动打开 **Swarm** 一等面板展示花名册、消息板与成员实时 Transcript；
- `/swarm status` 查看当前花名册与板面摘要；`/swarm stop` 暂停所有成员（保留现场与未合入 worktree）；`/swarm close [--force]` 彻底关闭编队并卸载 Swarm 工具（历史消息板保留只读）。

## 执行中插话（steering）

agent 正在跑的时候，输入框里的内容**不是**新的一轮：它作为插话排队，在当前轮结束时交给模型，所以不会
并发跑两个 run。Ctrl+C 才是协作式中止。若一轮因为原地打转被打断（`loop_detected`），没送达的插话降级为下一条
排队输入，不自动重试。

斜杠命令是个例外，但它们**分两类**：改写转录、会话文件或工具集的命令（`/compact`、`/reload`、`/retry`、
`/undo`、`/clear`、`/export`、`/fork`、`/restore`、`/new`、`/fresh`、`/handoff`、`/import`、
`/mcp`、`/shake`、`/model`、`/plan-review`）在执行中被输入时，REPL 会**等这一轮结束再执行**，不会当场拒绝
（"cannot reload while the agent is working" / "nothing to compact"）而把你输入的那行丢掉。其余命令
（`/help`、`/mode`、`/theme`、`/quit` ……）仍然立即生效。清单见
`zenagent/app/commands/policy.py::DEFERRED_COMMANDS`。

## 源码对照

- 注册与派发：`zenagent/app/commands/registry.py::CommandRegistry`、`Command`、`_command`、`dispatch`
- 执行中延后执行的命令清单：`zenagent/app/commands/policy.py::DEFERRED_COMMANDS`
- 链接抽取（`/urls`、`/copy <n>`、`/open <n>`）：`zenagent/app/links.py::extract_links`、`parse_index`
- 命令文案（中英）：`zenagent/i18n/{en,zh}.py` 的 `cmd.<name>.description`
- 前端渲染差异：`zenagent/cli/repl.py`（文本）与 `zenagent/cli/tui/app.py`（选择器/浮层）
- 对应测试：`tests/test_app_commands.py`、`tests/test_app_links.py`、`tests/test_docs_commands.py`
