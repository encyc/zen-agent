# ACP（Zed）接入

`zen acp` 启动一个 **Agent Client Protocol v1** 服务，走 stdio JSON-RPC，供 Zed
等 ACP 客户端拉起。它和 TUI/REPL/headless/桌面壳一样，底层是同一个
`app/bootstrap.prepare()` + `Runtime` + `ChatController`。

```bash
zen acp [--model ...] [--mode plan|ask|auto] [--yes] [--read-only]
        [--no-mcp] [--no-skills] [--no-templates] [--no-context-files]
```

stdout 只写协议帧；日志、bootstrap 警告和 traceback 全部走 stderr。直接运行会看到一行
stderr 提示——它应由客户端启动，而不是人手动敲。

## Zed 配置

在 Zed 的 `settings.json` 里加（`type: "custom"` 是键，registry 里的 agent 不带它）：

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

`command` 必须是**装的 CLI 路径**，不是 `uv run`：Zed 拉起的子进程没有 workspace cwd，
`uv run zen acp` 会找不到项目而失败；ACP 自己的 `session/new.cwd` 才是工作目录来源。
因此从源码用时写死 checkout 里的 `.venv/bin/zen`（`uv sync` 会生成），装了 PyPI 版本则
直接 `"command": "zen"`。改完在 Zed 里 `agent: new thread` 选 `zen` 即可。

已验证的握手：`initialize` → `{protocolVersion: 1, agentCapabilities.loadSession: false,
agentInfo.version}`，`session/new` → `{sessionId, modes: plan/ask/auto}`
（`tests/test_acp_end_to_end.py` 钉住这两步，以及 stdout 只有协议帧）。

## P0 支持范围

| 能力 | 状态 |
|---|---|
| `initialize` / `session/new` / `session/prompt` / `session/cancel` | ● |
| 流式文本与思考（`agent_message_chunk` / `agent_thought_chunk`） | ● |
| `tool_call` / `tool_call_update`（含绝对路径 locations） | ● |
| `session/request_permission`（allow once / always / reject） | ● |
| `session/set_mode`（plan / ask / auto） | ● |
| `session/set_config_option` + `configOptions`（model / thinking / mode） | ● |
| `session/close` | ● |
| `session/load` / `list` / `resume` / `fork` | — |
| 客户端 MCP servers（`session/new.mcpServers`） | — |
| 客户端 `fs/*` / `terminal/*` 路由 | — |
| `elicitation/create`（`ask` 工具） | — |
| diff / plan / usage / slash commands | ◐（`plan` 从 todo 结果投影；其余未做） |

P0 的会话是**一次性**的：Zed 关闭线程后，ZenAgent 侧没有 `session/load` 可恢复；需要恢复
历史请用 TUI/REPL 的 `/sessions` 或 `zen rpc`。客户端 MCP 配置也不会被读取——zen 仍按
`~/.zenagent/mcp.json` 和项目配置连接；`--no-mcp` 可关闭。

## 模型、思考档位与模式（configOptions）

客户端的选择器**不是客户端自带的**，必须由 agent 在 `session/new` 里用 `configOptions`
广告出来。旧的 `models: {availableModels, currentModelId}` 字段已经从 ACP v1 schema 移除，
Zed 1.30 的 `agent_servers` 层对 `availableModels` 零引用，所以只返回旧字段的 agent
（例如 Gemini CLI 0.72）在 Zed 里没有模型选择器。

zen 发送三个选项，全部是 `type: "select"`（Zed 只把 Select 放进工具栏，且只认
`model` / `thought_level` / `mode` 这三个 category）：

| id | category | 取值 | 说明 |
|---|---|---|---|
| `model` | `model` | `provider/model-id`，来自 `catalog.yaml` 的可用模型 | 值必须是全名：zen 拒绝裸 id（两个 provider 可能同名）。只列 key 已配置的模型 |
| `thinking` | `thought_level` | `off` / `low` / `medium` / `high` / `max` | 只在该模型 `reasoning: true` 时出现，避免出现按了没反应的选择器 |
| `mode` | `mode` | `plan` / `ask` / `auto` | 与旧的 `session/set_mode` 等价，两条路都保留 |

`session/set_config_option` 应用后回传**完整**的选项集合并广播 `config_option_update`；
切换模型会让 thinking 档位重新计算（非推理模型被重置为 `off`），客户端因此始终看到一致状态。

## 失败时发生了什么

ACP 没有“出错”这个 stopReason。早前 zen 把 provider 失败映射成 `refusal`，客户端于是打印
「模型认为你的提示词违反了内容政策」——对 402、超时、5xx 都是误导。现在失败的一轮以
`end_turn` 结束，真实原因作为普通消息文本发给客户端（`ChatController` 已把它归纳成可操作
的一句话，例如「账户余额不足：充值后再发一次」），原始报错跟在 `｜` 后面作为证据。

## 设计边界

- ACP 只覆盖“编辑器里的一轮对话”：prompt、流式更新、工具卡片、权限、取消、模式。
  automations、secrets、plugins、runs、多项目、内建终端仍只走 `zen rpc` / 桌面壳。
- 不广告未实现的能力：`loadSession: false`，没有 `sessionCapabilities`、`fs`、`terminal`、
  `elicitation`、`subagents`。客户端不会调用不存在的方法。
- 工具仍在 Agent 进程内直接读写文件/执行命令；ACP 的 `fs/*`、`terminal/*` 是可选能力，
  后续需要“未保存缓冲区”或“编辑器集成终端”时再加桥接。

## 实现位置

- 协议/传输：`zenagent/acp/`（仅标准库）
- 适配器：`zenagent/cli/acp/`（`agent.py` 方法面、`session.py` 回合与事件投影、
  `mapper.py` 纯投影、`permissions.py` 权限往返、`main.py` stdio 入口）
- 测试：`tests/test_acp_*.py`
