# 功能地图

「这个能力在哪实现、怎么测、看哪篇文档」。按功能域组织。

## 1. 内核（Kernel）

| 功能 | 源码 | 测试 | 文档 |
|---|---|---|---|
| 消息/内容块/用量类型 | `zenagent/types.py` | `test_types.py` | [类型与事件](internals/types-events.md) |
| 两层事件 + 取消令牌 | `zenagent/events.py` | `test_events.py` | [事件全表](reference/events.md) |
| 无状态执行器 | `zenagent/agent/loop.py::agent_loop` | `test_loop.py` | [Agent Loop](internals/agent-loop.md) |
| 有状态包装 | `zenagent/agent/agent.py::Agent` | `test_agent_class.py` | [Agent 类](internals/agent-class.md) |
| 工具参数校验 | `zenagent/agent/validate.py` | `test_validate.py` | [护栏](internals/guardrails.md) |
| 会话 JSONL | `zenagent/agent/session.py` | `test_session.py` | [持久化](internals/persistence.md) |

## 2. Provider 层

| 功能 | 源码 | 测试 | 文档 |
|---|---|---|---|
| 模型目录/定价/兼容开关 | `providers/catalog.py` + `catalog.yaml` | `test_catalog.py` | [Provider 层](internals/providers.md) |
| thinking 归一化 | `providers/compat.py` | `test_catalog.py` | 同上 |
| HTTP/SSE/重试/用量 | `providers/transport.py` | `test_transport.py` | 同上 |
| 安全包装 `safe_stream` | `providers/registry.py` | `test_registry.py` | 同上 |
| OpenAI Chat Completions | `providers/openai_completions.py` | `test_openai_stream.py`、`test_openai_request.py` | 同上 |
| Anthropic Messages | `providers/anthropic_messages.py` | `test_anthropic.py` | 同上 |
| OpenAI Responses | `providers/openai_responses.py` | `test_openai_responses.py` | 同上 |
| Google Generative AI | `providers/google_generative_ai.py` | `test_google.py` | 同上 |
| message 级重试 | `retry.py` | `test_retry.py` | [持久化/重试](internals/persistence.md) |

## 3. 工具与权限

| 功能 | 源码 | 测试 | 文档 |
|---|---|---|---|
| 11 个内置工具 + `todo`/`task`/`ask`/`wait`/`checkpoint`/`rewind`/`lsp` + `github`（条件） + 工具内核（审批档/结果预算/分页/超时/循环守卫/hidden 注册表） | `tools/{fs,bash,search,todo,task,ask,wait,lsp,github}.py`、`tools/web/`、`app/commands/rewind.py`、`agent/{result_budget,timeouts,registry}.py`、`providers/limits.py` | `test_tools_*.py`、`test_rewind.py`、`test_result_budget.py`、`test_todo.py`、`test_timeouts.py`、`test_provider_limits.py`、`test_tool_registry.py` | [工具与权限](guide/tools-permissions.md) |
| 权限门（deny/allow/read-only/危险命令） | `app/permissions.py` | `test_permissions.py` | 同上 |
| 风险判定与路径围栏（workspace / protected / destructive） | `app/safety.py`、`app/permissions.py::assess` | `test_safety.py`、`test_permissions.py` | 同上 |
| 写入快照与 `/restore` | `app/sessions/journal.py`、`app/commands/restore.py`、`project.py::project_backups_dir` | `test_journal.py`、`test_restore.py` | 同上 |
| 运行模式 plan/ask/auto | `app/modes.py`、`app/permissions.py` | `test_modes.py` | 同上 |
| 交互审批（TUI 弹窗/超时/会话授权） | `app/permissions.py::PermissionBroker`、`cli/tui/screens/modals.py::ToolApproval` | `test_app_permissions.py`、`test_tui_approval.py` | 同上 |
| 参数校验 | `agent/validate.py` | `test_validate.py` | [工具内核](internals/tools-internals.md) |

## 4. 上下文

| 功能 | 源码 | 测试 | 文档 |
|---|---|---|---|
| 请求前整轮裁剪 | `config.py::naive_overflow_prune` + `ContextGuard` | `test_compact.py` | [上下文管理](internals/context-compaction.md) |
| 轮末总结压缩 | `app/commands/compact.py` | `test_compact.py` | 同上 |
| AGENTS.md 上下文文件 | `context_files.py` | `test_context_files.py` | 同上 |

## 5. 持久化与可观测性

| 功能 | 源码 | 测试 | 文档 |
|---|---|---|---|
| 会话、恢复、fork/import/undo | `agent/session.py`、`cli/repl.py` | `test_session.py` | [会话](guide/sessions.md) |
| 项目作用域（根/key/布局/legacy/adopt） | `project.py`、`agent/session.py`、`app/sessions/manager.py` | `test_project.py`、`test_project_scoping.py` | [项目作用域](guide/projects.md) |
| 会话显示名（brief/rename sidecar） | `agent/session.py`、`app/sessions/manager.py` | `test_session.py`、`test_app_sessions.py` | 同上 |
| trace | `trace.py` | `test_trace.py` | 同上 |
| run 指标 | `telemetry.py` | `test_telemetry.py` | 同上 |
| 崩溃日志/诊断 | `crash.py`、`cli/doctor.py` | `test_crash.py`、`test_doctor.py` | 同上 |
| 导出 MD/HTML | `export.py`、`cli/exportcmd.py` | `test_export.py` | 同上 |
| 跨会话用量 | `usage.py`、`cli/usagecmd.py` | `test_usage.py` | 同上 |

## 5.5 TUI（Textual）

| 功能 | 源码 | 测试 | 文档 |
|---|---|---|---|
| Textual 外壳、状态栏、输入 | `cli/tui/{app,run}.py`、`widgets/{status_band,prompt_input}.py` | `test_tui_skeleton.py` | [TUI](guide/tui.md) |
| 富渲染（markdown/工具卡/usage） | `widgets/{transcript,rows,tool_card}.py` | `test_tui_chat.py` | 同上 |
| 队列/steer/中断 | `app.py`、`app/chat.py` | `test_tui_controls.py` | 同上 |
| 待发区与插话：输入框上方排队/插话 band、点击/Ctrl+S 升格、滞留插话续跑、跨会话丢弃 | `app/{views,chat}.py`、`cli/tui/widgets/pending_band.py`、`cli/tui/app.py`、`agent/agent.py` | `test_app_pending.py`、`test_tui_pending_band.py`、`test_tui_controls.py` | [TUI](guide/tui.md) |
| 模型/会话选择器、命令面板 | `screens/modals.py` | `test_tui_pickers.py` | 同上 |
| 工作面板侧栏（Todo/Subagent/Jobs）+ 后台活提示条 | `widgets/{sidebar,work_strip}.py`、`app.py` | `test_tui_sidebar.py`、`test_tui_layout.py` | [TUI](guide/tui.md) |
| 目标（goal）：`/goal`、自动续跑、check/model verifier、预算/阻塞、GoalHud/侧栏 | `app/goal/{state,verifier,chat}.py`、`cli/tui/widgets/goal_hud.py` | `test_goal*.py`、`test_tui_goal.py` | [命令](guide/commands.md) · [TUI](guide/tui.md) |
| todo 只读浮层（HUD/侧栏点击、命令面板入口） | `screens/todo_list.py`、`widgets/todo_hud.py` | `test_tui_todo.py` | 同上 |
| 工作面板打磨：拖拽调宽、ctx 组成（条+浮层）、job 日志浮层、todo 全量内联、语义色板 | `widgets/{sidebar,sidebar_resize}.py`、`screens/{context_breakdown,job_log,todo_list}.py`、`palette.py`、`app/context.py` | `test_tui_{sidebar_resize,context,job_log,palette}.py`、`test_app_context.py` | [TUI](guide/tui.md) |
| 外观与主题：dark/light/auto、统一色彩 token、TUI 双 Textual 主题 + REPL 派生、即时切换 | `app/appearance.py`、`cli/tui/app_theme.py`、`cli/tui/{palette.py,theme.tcss}`、`cli/theme.py` | `test_appearance.py`、`test_tui_{app_theme,theme_css,palette}.py`、`test_theme.py` | [TUI](guide/tui.md) |
| 界面语言（i18n）：en/zh catalog、`/lang`/`--lang`/设置面板、TUI+REPL+命令描述翻译、CJK 宽度 | `i18n/{__init__,en,zh}.py`、`cli/tui/{app.py,labels.py,textutil.py}`、`app/commands/{registry,slash_args}.py`、`cli/{repl,completion}.py` | `test_i18n.py`、`test_i18n_tui.py`、`test_i18n_app.py`、`test_completion.py` | [i18n](guide/i18n.md) |
| 子代理转录：sidecar 持久化 + 只读查看 + 实时行推送（桌面）+ resume 回看；后台 run 可被 `subagent_control(action="kill")` / `/subagents kill` 按 id 停止 | `zenagent/subagent/{store,registry,tools,runtime,policy,watchdog,worktree}.py`、`app/chat.py`、`app/subagent_tracker.py`、`cli/tui/{widgets/subagent_banner.py,app.py}`、`cli/rpc/ops_session.py`、`desktop/src/state/{subagentLive.ts,subagentPage.ts}` | `test_subagent_store.py`、`test_subagent_dispatch.py`、`test_subagent_tools.py`、`test_app_chat.py`、`test_subagent_stream.py`、`test_rpc_v2.py`、`test_tui_subagent_view.py`、`test_tui_subagent_resume.py`、`desktop/tests/{subagentLive,subagentPage}.test.ts` | 同上 |
| 会话操作（new/fork/delete/export/rename） | `screens/modals.py::SessionPicker`、`cli/tui/app.py` | `test_tui_sessions.py` | 同上 |
| 收尾（窄屏/退出摘要） | `widgets/status_band.py`、`app.py` | `test_tui_polish.py` | 同上 |
| P1/P2 收尾：read 分组、plan review、hotkeys/usage/MCP 向导、todo 编辑、剪贴板/外部编辑器、ctrl+shift+o/alt+l | `widgets/rows.py::ReadGroup`、`screens/modals.py::{PlanReview,HotkeysSheet,UsageDashboard,McpAdd,TodoEditor}`、`app/clipboard.py`、`app.py` | `test_tui_chat.py`、`test_tui_controls.py`、`test_tui_tool_card_families.py` | [TUI](guide/tui.md) |

## 6. CLI / REPL

| 功能 | 源码 | 测试 | 文档 |
|---|---|---|---|
| 参数解析 / headless / 子命令 | `cli/main.py` | `test_cli.py` | [CLI](guide/cli.md) |
| REPL 与斜杠命令（Runtime 装配 + 共享注册表 + 文本降级） | `cli/repl.py`、`app/commands/registry.py` | `test_repl_logic.py`、`test_repl_commands.py` | [CLI](guide/cli.md) |
| 前端共享运行选项（thinking/trace/metrics/auto-compact/api-key/tools） | `app/runtime/core.py::RuntimeOptions` | `test_app_runtime.py` | [TUI](guide/tui.md)、[RPC](guide/rpc-sdk.md) |
| 流式渲染 / diff / 状态行 | `cli/render.py` | `test_render.py` | — |
| 补全（命令 + 参数值） | `cli/completion.py`、`app/commands/slash_args.py` | `test_completion.py`、`test_slash_args.py` | [CLI](guide/cli.md) |
| TUI 提示/选择器（值补全 + mode/thinking picker） | `cli/tui/app.py`、`widgets/command_hints.py`、`screens/modals.py::ChoicePicker` | `test_tui_usability.py` | [TUI](guide/tui.md) |
| 图片输入 | `attachments.py` | `test_images.py` | — |
| 主题 / 键位 | `cli/theme.py`、`cli/keybindings.py` | `test_theme.py` | — |
| 会话链接（`/urls`、`/copy <n>`、`/open <n>`） | `app/links.py`、`app/commands/registry.py` | `test_app_links.py`、`test_app_commands.py`、`test_tui_links.py` | — |

REPL/TUI 共用同一份命令表（`app/commands/registry.py`，54 条），REPL 额外支持 legacy 主题名：
`/help /exit /quit /clear /model /thinking /mode /session /sessions /rename /fork /import /undo /restore /retry /tools /compact /image /images /skills /mcp /reload /theme /lang /hotkeys /pin /new /settings /search /doctor /jobs /copy /urls /open /btw /shake /handoff /add-dir /remove-dir /dirs /fresh /trace /export /usage /context /plan-review /todo /goal /runs /worktrees /limits /secrets /plugins /memory`。

REPL 的 screen 类命令（picker/浮层）由 `render_command_result` 渲染成文本，不再静默无输出。

## 6.5 前端能力对照

四个入口都由 `prepare()` 装配，并且**共享同一个前端栈**：`Runtime` + `ChatController` +
`AppServices`（`ModelManager`/`SessionManager`）+ `CommandRegistry`（`zenagent/app`），差异只在
“怎么呈现”。TUI 过去传 `views=False` 自建了这一套，是唯一一处装配分叉，已改为接收
`prepared.chat/services/commands`（`tests/test_frontend_stack.py`）。

headless 分两种：`-p` 走 `views=False`，只保留自己的输出契约（`-p` 文本 / `--json` /
自动压缩 / 退出码），没有 `ChatController` 与 UI，所以审批往返、ask、steering、排队、斜杠命令
按设计缺席；automation 轮次则**需要** `ChatController`（`chat.submit` + `wait_for_idle`），
所以它必须 `views=True`——传 `views=False` 的轮次第一步就崩。

| 能力 | TUI | REPL | headless `-p` | RPC |
|---|---|---|---|---|
| 工具（含 checkpoint/rewind/lsp/github/todo/task/skill/memory） | ✅ | ✅ | ✅ | ✅ |
| MCP / skills / extensions（工具 + prompt + hooks） | ✅ | ✅ | ✅ | ✅ |
| 项目记忆（`memory`/`memory_write` + `## Project memory` 提示块；默认关，需项目 `[memory] enabled` / `--memory` / 设置开关开启） | ✅ 面板 | ✅ 文本 | ✅（无 UI） | ✅ |
| 图片输入 | ✅ `--image` / `/image` / 粘贴 | ✅ `--image` / `/image` | ✅ `--image` | ✅ `prompt.images` |
| 模板（`.zenagent/commands` 的 `/name args`） | ✅ | ✅ | ❌ 不加载 | ⚠️ 加载但不展开 |
| 扩展命令（`register_command`） | ✅ | ✅ | ❌ | ❌ `command` 只派发内置命令 |
| 会话持久化 / resume / fork / undo / compact / retry | ✅ 浮层 | ✅ 文本 | ⚠️ 仅 resume | ✅ `session` 请求 |
| 模型切换（key/thinking/session id） | ✅ | ✅ | ✅ 启动参数 | ✅ `model` 请求 |
| 审批 | ✅ 弹框 | ✅ 终端 y/n/a | ❌ 非交互（ask 下拒绝） | ✅ `approval_request` 往返 |
| ask 工具 | ✅ 弹框 | ✅ 终端问答 | ❌ 降级 | ❌ 降级 |
| steering / 排队 | ✅ 双 lane | ✅ 插话 | ❌ | ✅ `steer` |
| 异步子代理（`task` + `async` / `wait`） | ✅ 工具 + 侧栏实时状态 | ✅ 工具（文本） | ✅ 工具（无 UI） | ✅ 工具（事件 `details`） |
| 用量 / context / trace / metrics | ✅ 面板 + flag | ✅ 文本 + flag | ✅ `--json` / flag | ✅ `usage` / flag |
| 斜杠命令 | ✅ 54 | ✅ 54（文本降级） | ❌ | ✅ 54 内置（`command` 请求） |

RPC 的事件与状态数据最全：`event` 带 `message`/`new_messages`/工具 `details`/assistant `error`，
`status` 直接携带 TUI 同源 reducer 的 thinking、context 占用、todos、pending、jobs、subagents
与子代理花费；headless 只有 `--json` 的 `ok`/`text`/`usage`/`messages`/`error`/`termination`。

模板展开（`/name args`）与扩展命令在 TUI、REPL 都有，RPC 的 `command` 请求只派发内置命令；
TUI 的侧栏（todo/subagent/jobs/context）、job 日志浮层、子代理转录查看器是 TUI 独有的呈现，
见 [TUI](guide/tui.md)。REPL 额外保留 legacy 主题名（如 `/theme solarized`）。

## 6.6 Bot（`zenagent/bot/`）

| 功能 | 源码 | 测试 | 文档 |
|---|---|---|---|
| 声明式配置（`bot.yaml`、校验、模板、热重载） | `zenagent/bot/spec.py`、`zenagent/cli/bot_cmd.py` | `tests/bot/test_spec.py`、`test_spec_extensions.py`、`test_cli_and_e2e.py` | [Bot](guide/bot.md) |
| 网关与会话槽（`BotSlot`、路由、五段式会话键） | `zenagent/bot/gateway.py`、`zenagent/bot/router.py` | `tests/bot/test_gateway.py`、`test_router.py` | 同上 |
| 渠道适配器（飞书 / 钉钉 / mock）与信封 | `zenagent/bot/channels/`、`zenagent/bot/protocol.py` | `tests/bot/test_channels_{feishu,dingtalk,web_mock}.py`、`test_protocol.py` | 同上 |
| 流式与卡片投影 | `zenagent/bot/streaming.py` | `tests/bot/test_streaming.py` | 同上 |
| 票据化审批与控制面（Unix socket） | `zenagent/bot/approvals.py`、`zenagent/bot/store.py` | `tests/bot/test_approvals.py`、`test_store.py` | 同上 |
| 触发器（cron 调度、复合作用域、幂等 key） | `zenagent/bot/triggers.py` | `tests/bot/test_triggers.py` | 同上 |
| 委派与配额（护栏、令牌账本、密钥引用） | `zenagent/bot/delegation.py`、`zenagent/bot/quota.py`、`zenagent/bot/secrets.py` | `tests/bot/test_delegation.py`、`test_quota_and_kms.py`、`test_secrets.py` | 同上 |
| 桌面端托管（`InProcessBotHost`、房间、`bot` 请求族） | `zenagent/cli/rpc/bot_host.py`、`zenagent/cli/rpc/bot_bridge.py` | `tests/bot/test_inprocess_bot_host.py`、`test_rpc_bot_bridge.py`、`test_desktop_room.py` | 同上 |

## 6.7 Coding Swarm（`zenagent/swarm/`）

| 功能 | 源码 | 测试 | 文档 |
|---|---|---|---|
| 消息板与成员状态机 | `zenagent/swarm/board.py`、`zenagent/swarm/store.py`、`zenagent/swarm/types.py` | `tests/swarm/test_board_and_store.py` | [命令](guide/commands.md) |
| 运行时（成员起停、唤醒、模型继承、resume） | `zenagent/swarm/runtime.py` | `tests/swarm/test_runtime_and_tools.py` | 同上 |
| 四个工具（`swarm`/`post_message`/`read_board`/`swarm_wait`） | `zenagent/swarm/tools.py` | 同上 | 同上 |
| 工作区隔离（inherit / share / branch、脏检查） | `zenagent/swarm/workspace.py` | `tests/swarm/test_swarm_workspace.py` | 同上 |
| 协调协议提示词（coordinator / worker blocks） | `zenagent/swarm/prompts.py`、`zenagent/prompts/blocks/swarm_*.md` | `tests/golden/prompts/` | [三层 Harness](internals/three-layer-harness.md) |
| app 接线（`/swarm`、工具挂卸、审批归属） | `zenagent/app/swarm_wiring.py`、`zenagent/app/commands/swarm.py` | `tests/swarm/test_app_integration.py` | 同上 |
| RPC 面（`swarm_*` 请求族与推送） | `zenagent/cli/rpc/ops_swarm.py` | `tests/swarm/test_rpc_swarm.py` | [RPC 与 SDK](guide/rpc-sdk.md) |

## 7. MCP

| 功能 | 源码 | 测试 | 文档 |
|---|---|---|---|
| JSON-RPC / stdio / HTTP(JSON+SSE) | `mcp/client.py` | `test_mcp_client.py` | [MCP](guide/mcp.md) |
| 配置解析 | `mcp/config.py` | `test_mcp_client.py` | 同上 |
| 生命周期 / 迟到重连 / 热替换 | `mcp/manager.py` | `test_mcp_manager.py` | [MCP 内核](internals/mcp-internals.md) |
| 内置浏览器（桌面端 Playwright 右侧栏镜像与接管） | `zenagent/browser/`、`app/runtime/browser_wiring.py`、`cli/rpc/ops_browser.py`、`desktop/src/ui/rightbar/BrowserPanel.tsx` | `test_browser_{core,host,rpc}.py`、`desktop/tests/browser*.test.ts`、`desktop/e2e/browser-panel.spec.ts` | [MCP](guide/mcp.md) |

## 8. 文件即扩展

| 功能 | 源码 | 测试 | 文档 |
|---|---|---|---|
| Skills（SKILL.md、read_skill、索引） | `skills.py`、`frontmatter.py` | `test_skills.py` | [Skills/模板](guide/skills-templates.md) |
| 提示词模板（`/name args`） | `templates.py` | `test_templates.py` | 同上 |
| Prompt 体系（blocks / compose / golden / 预算） | `prompts/`、`app/support.py::system_prompt`（薄封装） | `test_prompts_*.py` | [设计](https://github.com/encyc/zen-agent/blob/main/docs/superpowers/specs/2026-10-31-prompt-system-design.md) |
| `/reload` 热加载 | `cli/repl.py::reload_runtime`、`app/runtime/core.py::rediscover` | `test_repl_logic.py`、`test_app_discovery.py` | 同上 |
| `/skills` 实时重扫 | `app/runtime/core.py::refresh_skills` | `test_app_discovery.py` | 同上 |
| Python 扩展（register(api)） | `extensions.py` | `test_extensions.py` | [扩展](guide/extensions.md)、[扩展内核](internals/extensions-internals.md) |
| 自定义 provider/模型（config.toml） | `config.py`、`providers/catalog.py::model_from_mapping` | `test_config.py` | [配置](guide/config.md) |

## 9. RPC / SDK

| 功能 | 源码 | 测试 | 文档 |
|---|---|---|---|
| JSONL RPC 服务（v1 + v2：审批/steer/会话/命令） | `zenagent/cli/rpc/` | `test_rpc.py`、`test_rpc_v2.py` | [RPC 与 SDK](guide/rpc-sdk.md) |
| Python SDK（Agent 直接调用） | `agent/agent.py` | `test_agent_class.py` | 同上 |
| 可运行示例 | `examples/` | `test_examples.py` | 同上 |

## 10. 评测

| 功能 | 源码 | 测试 | 文档 |
|---|---|---|---|
| 行为评测 runner | `scripts/eval.py` | —（需要 key） | [测试策略](testing.md) |
| 报告/baseline 对比 | `evals_runner.py`、`scripts/eval.py` | `test_evals_runner.py` | 同上 |
| 18 条用例 | `evals/cases/*.json` | — | 同上 |

## 已知未做（有意留白）

- **分发/安装**：安装器、原生构建、Nix、monorepo 拆包。
- **MCP 进阶**：OAuth、resources、prompts、sampling、调用级 abort。
- **telemetry 远端上报**：当前只写本地 JSONL。
- **OS 级沙箱**：没有容器/权限隔离。现有的是 harness 层护栏（写路径围栏、受保护路径、破坏性命令确认）与项目级写入快照；它们防手滑，不防恶意仓库 / prompt injection。
- **plan mode 进阶**：`/plan-review` 只是复核最近一次 assistant 文本（`a` 切 auto），还没有独立的计划文件/结构化计划产物。
- **扩展 UI**：扩展只能贡献工具/命令/prompt/hooks，不能改 REPL 界面。
- **多模态输出**：能读图片，但不能生成图片/音频。
- **Python 版本**：`requires-python >=3.11`（3.11–3.14 已验证）。
