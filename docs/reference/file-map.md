# 文件地图

「我想改 X，应该看哪个文件？」按任务索引。

## 内核

| 想改什么 | 文件 | 关键符号 |
|---|---|---|
| 消息/内容块/用量结构 | `zenagent/types.py` | `AssistantMessage`、`ToolCall`、`Usage`、`Cost`、`message_to_json`/`message_from_json` |
| 事件类型 | `zenagent/events.py` | `AssistantEvent`、`AgentEvent`、`AbortToken`、`Aborted` |
| 一轮对话怎么跑 | `zenagent/agent/loop.py` | `agent_loop`、`AgentConfig`、`AgentState`、`AgentTool`、`ToolResultAgent` |
| 多轮/订阅/取消 | `zenagent/agent/agent.py` | `Agent` |
| 工具参数校验 | `zenagent/agent/validate.py` | `validate_arguments` |
| 会话读写 | `zenagent/agent/session.py` | `Session`、`session_path`、`latest_session`、`truncate_last_turn` |

## Provider 层

| 想改什么 | 文件 |
|---|---|
| 模型目录/定价/兼容开关 | `zenagent/providers/catalog.py`、`zenagent/catalog.yaml` |
| thinking 等级归一化 | `zenagent/providers/compat.py` |
| HTTP、SSE、重试、用量解析 | `zenagent/providers/transport.py` |
| 适配器注册与安全包装 | `zenagent/providers/registry.py`（`safe_stream`） |
| OpenAI Chat Completions | `zenagent/providers/openai_completions.py` |
| Anthropic Messages | `zenagent/providers/anthropic_messages.py` |
| OpenAI Responses | `zenagent/providers/openai_responses.py` |
| Google Generative AI | `zenagent/providers/google_generative_ai.py` |
| message 级重试 | `zenagent/retry.py` |

## 工具

| 工具 | 文件 |
|---|---|
| `read_file` / `write_file` / `edit_file` / `list_dir` | `zenagent/tools/fs.py` |
| 先读后改门禁（read/write 前的文件新鲜度校验） | `zenagent/tools/read_state.py` |
| `bash`（危险命令拦截） | `zenagent/tools/bash.py` |
| `glob` / `grep` | `zenagent/tools/search.py` |
| 工具清单 | `zenagent/tools/__init__.py`（`ALL_TOOLS`） |

## CLI / 交互

| 想改什么 | 文件 |
|---|---|
| 参数解析、headless、子命令 | `zenagent/cli/main.py` |
| REPL 主循环 | `zenagent/cli/repl.py` |
| 斜杠命令注册表（63 条） | `zenagent/app/commands/registry.py` |
| Bot CLI（init/up/status/logs/approve/triggers/test） | `zenagent/cli/bot_cmd.py` |

## Bot（`bot/`）

| 想改什么 | 文件 |
|---|---|
| bot.yaml 的字段与校验 | `zenagent/bot/spec.py`（`BotSpec`、`load_bot_spec`） |
| 网关、会话槽与路由 | `zenagent/bot/gateway.py`、`zenagent/bot/router.py` |
| 渠道适配器（飞书 / 钉钉 / mock） | `zenagent/bot/channels/` |
| 信封、卡片与流式节流 | `zenagent/bot/protocol.py`、`zenagent/bot/streaming.py` |
| 审批票据与控制面 | `zenagent/bot/approvals.py`、`zenagent/bot/store.py` |
| 触发器调度 | `zenagent/bot/triggers.py` |
| 委派护栏与配额 | `zenagent/bot/delegation.py`、`zenagent/bot/quota.py` |
| 凭据引用（env/file/secret） | `zenagent/bot/secrets.py` |
| 桌面端进程内托管 | `zenagent/cli/rpc/bot_host.py`、`zenagent/cli/rpc/bot_bridge.py` |

## Coding Swarm（`swarm/`）

| 想改什么 | 文件 |
|---|---|
| 消息板读写与序号 | `zenagent/swarm/board.py` |
| 成员/编队状态落盘 | `zenagent/swarm/store.py` |
| 运行时（成员起停、唤醒、模型继承） | `zenagent/swarm/runtime.py` |
| 四个工具（`swarm`/`post_message`/`read_board`/`swarm_wait`） | `zenagent/swarm/tools.py` |
| 工作区隔离（inherit/share/branch） | `zenagent/swarm/workspace.py` |
| 协调协议提示词 | `zenagent/swarm/prompts.py`、`zenagent/prompts/blocks/swarm_*.md` |
| app 接线（`/swarm` 命令、工具挂卸） | `zenagent/app/swarm_wiring.py`、`zenagent/app/commands/swarm.py` |
| RPC 面（`swarm_*` 请求） | `zenagent/cli/rpc/ops_swarm.py` |

## 应用层（`app/`）

| 想改什么 | 文件 |
|---|---|
| 一次 run 的装配（catalog→model→tools→MCP→skills→agent→session） | `zenagent/app/runtime/core.py`（`Runtime.bootstrap`） |
| 运行状态、待发队列、压缩触发 | `zenagent/app/chat.py` |
| 命令注册表与 `/command` 语义 | `zenagent/app/commands/registry.py` |
| 视图模型（transcript 快照、`RunStatus`、`to_wire()`） | `zenagent/app/views.py` |
| 会话记录词汇表（`tool_end`/`compaction`/…） | `zenagent/app/sessions/records.py` |
| 会话列表/切换/分叉/撤销 | `zenagent/app/sessions/manager.py` |
| 权限与风险分级 | `zenagent/app/permissions.py`、`zenagent/app/safety.py` |
| 运行模式（plan/ask/auto） | `zenagent/app/modes.py` |
| 写入前快照与 `/restore` | `zenagent/app/sessions/journal.py`、`zenagent/app/commands/restore.py` |
| 流式渲染、状态行、diff | `zenagent/cli/render.py` |
| 权限门 | `zenagent/app/permissions.py`（`PermissionGate`/`PermissionBroker`/`build_broker_for`） |
| 上下文压缩 | `zenagent/app/commands/compact.py`（+ `zenagent/context_pipeline.py::ContextPipeline`） |
| 自动补全 | `zenagent/cli/completion.py` |
| `doctor` | `zenagent/cli/doctor.py` |
| 图片输入 | `zenagent/attachments.py` |
| RPC | `zenagent/cli/rpc/` |
| 导出/用量/主题/键位 | `zenagent/cli/{exportcmd,usagecmd,theme,keybindings}.py` |

## 扩展面

| 想改什么 | 文件 |
|---|---|
| MCP 传输/客户端 | `zenagent/mcp/client.py`、`zenagent/mcp/config.py` |
| MCP 生命周期/工具接入 | `zenagent/mcp/manager.py` |
| Skills | `zenagent/skills.py`（+ `frontmatter.py`） |
| 提示词模板 | `zenagent/templates.py` |
| Python 扩展 | `zenagent/extensions.py` |
| 配置解析 | `zenagent/config.py` |
| 上下文文件（AGENTS.md） | `zenagent/context_files.py` |

## 可观测性

| 想改什么 | 文件 |
|---|---|
| trace（turn/tool 序列） | `zenagent/trace.py` |
| 指标（每 run 一行 JSON） | `zenagent/telemetry.py` |
| 崩溃日志/诊断报告 | `zenagent/crash.py` |
| 会话导出 | `zenagent/export.py` |
| 跨会话用量 | `zenagent/usage.py` |

## 测试对应（节选）

| 测试 | 覆盖 |
|---|---|
| `tests/test_loop.py` | 循环、工具执行、终止条件、steering |
| `tests/test_agent_class.py` | 订阅、abort、wait_for_idle、reset |
| `tests/test_openai_stream.py` / `test_anthropic.py` / `test_openai_responses.py` / `test_google.py` | 各协议 fixture 回放 |
| `tests/test_transport.py` / `test_retry.py` | 重试、取消、用量解析 |
| `tests/test_tools_*.py` | 工具行为与边界 |
| `tests/test_permissions.py` | 权限门优先级 |
| `tests/test_mcp_client.py` / `test_mcp_manager.py` | MCP 协议与迟到重连 |
| `tests/test_skills.py` / `test_templates.py` / `test_extensions.py` | 文件即扩展 |
| `tests/test_session.py` / `test_compact.py` | 持久化与压缩 |
| `tests/test_rpc.py` | RPC 协议 |
| `tests/test_cli.py` / `test_repl_logic.py` | CLI/REPL 接线 |
| `evals/cases/*.json` | 行为评测（真实模型） |
