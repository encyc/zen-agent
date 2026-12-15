# ACP（Zed / 编辑器）接入

`zen acp` 启动一个 **Agent Client Protocol v1** 服务，走 stdio JSON-RPC，供 Zed
等 ACP 客户端拉起。它和 TUI / REPL / Headless / 桌面壳一样，底层是同一个
`app/runtime/bootstrap.prepare()` + `Runtime` + `ChatController` + `GoalRunner`。

```bash
zen acp [--model ...] [--mode plan|ask|auto] [--sandbox auto|on|off]
        [--yes] [--read-only] [--allow-outside PATH]
        [--no-mcp] [--no-skills] [--no-templates] [--no-context-files]
```

stdout 只写 JSON-RPC 协议帧；日志、bootstrap 警告和 traceback 全部重定向到 stderr。

## Zed 配置

在 Zed 的 `settings.json` 中添加：

```json
{
  "agent_servers": {
    "zen": {
      "type": "custom",
      "command": "/path/to/zen-agent/.venv/bin/zen",
      "args": ["acp"]
    }
  }
}
```

`command` 应指向已安装的 CLI 可执行文件（或源码 checkout 的 `.venv/bin/zen`），不要写 `uv run`，因为编辑器拉起子进程时没有固定工作目录；实际工作目录来自 ACP `session/new` / `session/load` 的 `cwd`。

## 已实现能力总览（ACP v1）

| 能力 | 状态 | 说明 |
|---|---|---|
| `initialize` / `authenticate` | ● | 保存 `clientCapabilities`，准确广告 `loadSession`、`mcpCapabilities`、`sessionCapabilities` |
| `session/new` / `session/close` | ● | 创建与清理会话；支持会话级 `mcpServers` 挂载 |
| `session/load` | ● | 重新打开历史转录并全量回放（用户文本/图片、思考过程、正文、历史工具调用与结果），返回 `modes` 与 `configOptions` |
| `session/list` | ● | 按 `cwd`（或全项目）分页列出历史会话元数据（`sessionId`、`cwd`、`title`、`updatedAt`） |
| `session/resume` | ● | 不重放历史直接续接已有会话 |
| `session/fork` | ● | 复用 `fork_saved_session` 分叉会话而不修改原转录 |
| `session/prompt` / `session/cancel` | ● | 流式文本/思考、工具卡片、权限、取消，非零消耗时附带回合 `usage` |
| `session/set_mode` & `session/set_config_option` | ● | 双向同步 `current_mode_update` 与 `config_option_update` |
| `configOptions`（`model` / `thinking` / `mode` / `sandbox`） | ● | 实时推导，支持 OS Sandbox 切换（受 `--sandbox` / `ZENAGENT_SANDBOX` 锁定约束） |
| 共享斜杠命令 + `/skill:<name>` | ● | 启动后广播 `available_commands_update`；自动过滤会话切换/退出类命令（`/new`、`/clear`、`/fork`、`/quit`、`/exit`）与纯本地 UI 屏；保留 `/undo` |
| 单回合 `/goal` 驱动 | ● | 在活跃 `session/prompt` 内通过 `GoalRunner.run_to_completion()` 同步连续驱动多轮，`session/cancel` 可中止整个 goal；`session/load` 不会在无 prompt 时自动起跑 |
| `ask` → `elicitation/create` | ● | 客户端声明 `clientCapabilities.elicitation` 时映射为原生表单（单选 `enum`、多选 `array` + `<id>_custom`）；不支持时优雅降级为 `_NO_UI_TEXT` |
| 工具 `diff` content block & `plan` | ● | `write_file` / `edit_file` 自动附带 `{type: "diff", path, oldText, newText}`；`todo` 投影为 `plan` |
| `retry_attempt` / `context_compacted` / Subagent 进展 | ● | 重试与压缩走 `agent_thought_chunk`；子代理生命周期经 `runtime.subagent_observer` 推送为嵌套 `tool_call_update` |
| 会话级 `mcpServers`（`stdio` + Streamable `http`） | ● | `mcpCapabilities: {"http": true, "sse": false}`；默认信任客户端传入 server（受 `--no-mcp` 约束），仅限当前 session 有效，关闭自动清理；`sse` 记警告跳过 |
| 客户端 `fs/*` / `terminal/*` 路由 | — | **刻意不做**：工具全部本地执行，保障 OS Sandbox 与 `PermissionGate` 安全边界 |

## `configOptions` 说明

`session/new`、`session/load`、`session/resume`、`session/fork` 均返回最新的 `modes` 与 `configOptions`：

| id | category | 取值 | 说明 |
|---|---|---|---|
| `model` | `model` | `provider/model-id` | 仅列出已配置可用密钥的模型 |
| `thinking` | `thought_level` | `off` / `low` / `medium` / `high` / `max` | 仅在当前模型支持 `reasoning` 时出现 |
| `mode` | `mode` | `plan` / `ask` / `auto` | 与 `session/set_mode` 双向联动 |
| `sandbox` | `sandbox` | `auto` / `on` / `off` | 受 `--sandbox` 或 `ZENAGENT_SANDBOX` 环境变量锁定时拒绝修改 |

## 失败与循环守卫语义

- Provider 报错或触发 `loop_detected` 时，回合以 `end_turn` 结束（不误报 `refusal`），并将可读错误或 `[stopped: ...]` 作为 `agent_message_chunk` 发送给客户端。
- 客户端调用 `session/cancel` 会同时取消挂起的权限/表单请求、中断正在运行的 `ChatController` 与 `GoalRunner`，并返回 `stopReason: "cancelled"`。

## 实现位置

- 协议/传输：`zenagent/acp/`（纯标准库 JSON-RPC）
- 适配器：`zenagent/cli/acp/`
  - `agent.py`：ACP 方法分发与会话生命周期（`new`/`load`/`list`/`resume`/`fork`/`close`）
  - `session.py`：单会话回合执行、事件投影、`configOptions` 与 `subagent_observer`
  - `commands.py`：共享斜杠命令过滤、`/skill:<name>` 展开与单回合 `/goal`
  - `elicitation.py`：`ask` → `elicitation/create` 双向表单桥接
  - `mcp_bridge.py`：会话级 `mcpServers`（`stdio` + Streamable `http`）解析与挂载
  - `replay.py`：`session/load` 全量历史回放投影
  - `mapper.py`：纯投影函数（`diff` block、`usage`、`plan`、`stopReason`）
  - `permissions.py`：`session/request_permission` 权限往返
  - `main.py`：`zen acp` stdio 入口
- 测试：`tests/test_acp_*.py` 与 `tests/test_wave4_acp_parity.py`
