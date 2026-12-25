# RPC 与 Python SDK

## RPC 模式（编辑器/桌面壳嵌入）

```bash
zen rpc [--model ID] [--yes] [--mode plan|ask|auto] [--read-only]
        [--thinking LEVEL] [--retries N]
        [--resume [SESSION]] [--no-mcp] [--mcp-file PATH] [--mcp-server NAME]
        [--no-skills] [--no-templates] [--no-auto-compact] [--extension PATH]
        [--no-context-files] [--trace PATH] [--metrics PATH]
        [--cwd PATH] [--allow-dangerous] [--allow-outside PATH]
        [--allow-destructive] [--allow-protected]
```

`--mode`/`--thinking` 是 argparse choices，非法值由 argparse 以退出码 2 拒绝；不传
`--mode` 时按 `--read-only`（plan）/`--yes`（auto）/默认 ask 解析，与 TUI/REPL/headless
同一套 `resolve_mode`。启动期模型未知或缺少 API key 打一行 stderr 后以 2 退出，
`--cwd` 不是目录是 1，Ctrl+C 是 130。没有 `--theme`/`--image`：图片走 `prompt.images`。

协议：**一行一个 JSON**；stdout 只写协议，日志走 stderr。`zen rpc` 启动的是宿主
`RpcHost`：先为一个项目创建 Runtime slot，再按需为其他项目或并行会话开 slot。每个
slot 仍是完整的 `Runtime`，所以会话持久化、MCP、skills、扩展、工具集和审批与
TUI/REPL 是同一套实现（headless `-p` 例外，它自己装配 Agent，见
[功能地图](../feature-map.md) §6.5）。当前 `PROTOCOL_VERSION = 5`，握手与桌面契约由
`tests/test_rpc_contract.py` 双向钉住。

### 请求

| type | 字段 | 作用 |
|---|---|---|
| `session` `promote` | `pending_id`、可选 `to`（`steer`/`continue`） | 改一条排队消息的送达时机 |
| `session` `pending_drop` | `pending_id` | 丢弃一条待投递消息，不把文本退回输入框 |
| `prompt` | `text`, `images?` | 跑一轮；`images` 是图片路径列表（同 `--image` 的校验：非 vision 模型/坏文件报 `error`）。运行中再发返回 `error`（`message: "busy"`） |
| `cancel` | — | abort 当前 run |
| `status` | — | running / busy / messages / model / session / mode / tools / usage / termination / detail / follow_ups / steering / continuing / cost，以及 TUI reducer 字段：thinking / context_used / context_window / cache_hit_ratio / turn_ms / todos / last_error / pending / jobs / subagents / active_subagent / subagent_cost / subagent_tokens |
| `shutdown` | — | 等运行中的 run abort 后退出 |
| `steer` | `text` | 插话（下一个工具轮边界注入）；空闲时进入 follow-up 排队 |
| `follow_up` | `text` | 接续：让运行中的本轮在该停时继续（同一 run 的普通 user 回合）；空闲时进入下一次 run 的排队 |
| `session op=interrupt_pending` | `pending_id` | 立即插话：占用地中断当前回合并把它作为新回合发送；未送达的插话降级到排队 lane，中断幂等 |
| `tools` | — | 模型可见工具 `[{name, description, approval}]` |
| `model` | `model_id` | 切模型（key / thinking / session id / 窗口一起更新） |
| `mode` | `mode` | `plan` / `ask` / `auto`（旧客户端可继续发 `zen`，服务端归一为 `auto`） |
| `usage` | — | tokens / cache / cost 汇总 |
| `approval` | `request_id`, `decision` | 回答 `approval_request`：`allow` / `always` / `deny` |
| `session` | `op`, `path?`, `scope?`, `format?` | `current` / `list` / `new` / `fork` / `resume` / `import` / `undo` / `delete` / `compact` / `retry` / `export` |
| `subagent_transcript` | `call_id`, `after?`, `watch?` | 一个 `task` 子代理的只读转录：`available` / `transcript` / `total`，`patch_seq` 是快照已包含的最后一个补丁序号。`after` 只要客户端没持有的行；默认 `watch:true` 订阅该 call 的实时行补丁，面板关闭时发 `watch:false` 退订（未订阅的子代理不占任何推送） |
| `command` | `name`, `argument?` | 跑共享斜杠命令（63 条；含 Prompt 模板与扩展命令），返回 `message` / `screen` / `target` / `show_help` / `reset_transcript` / `quit` / `appearance` / `language` / `model`（模板提交时返回 `submitted: true`）；`/lang` 会在服务器侧生效 |
| `ext` | `ns`, `op`, `params?` | 下游产品注册的 Host 级 / Slot 级自定义 RPC 操作（配合服务端 `ext_event` 推送），详见 [构建下游产品（App SDK 与桌面壳）](downstream-apps.md) |

### 响应与事件

- `result` / `error` 的既有键与 v1 形状一致；v2 只做**增量字段**，v1 客户端忽略未知键即可。
- `prompt` 的 `result`：`ok`（provider 失败或提前终止时为 `false`）、`text`（流式 delta；
  provider 只发终止消息时回退到该条 assistant 消息）、`usage`、`termination`、`error`
  （`ok:false` 时的原因）、`detail`（终止有原因时的说明，如 `loop_detected` 重复的调用批次），
  有 Runtime 时再带 `session`。`ok:false` 的轮次照样带 `usage`——它花掉的 token 仍然计入。
- `event`：`serialize_event` 的投影，带 `message` / `new_messages`（最多 20 条的
  bounded 投影）、`args`（JSON 文本）、`result_text`、工具 `details`（diff/exit_code/
  task_id/todo phases/子代理花费等结构化字段）、`duration_ms`、`tool_stats`；`agent_end`
  另带 `termination` 与 `detail`，以及
  assistant 失败时的 `assistant_event.error`；`partial_result` 仍是有界尾段。所有文本
  字段上限 4000 字符。
- `subagent_event`（服务器主动推送，只发给 `watch` 过的 call id）：
  `{"type":"subagent_event","call_id":"c1","seq":3,"patch":{"op":"delta","id":"v2","field":"text","delta":"…"}}`。
  `patch.op` 是 `reset` / `append` / `replace` / `delta` / `drop` / `end`；行用服务端稳定 id
  （`v{n}`）寻址，所以客户端按 id 就地打补丁，不必为每个 delta 重读转录。`seq` 单调递增，
  快照的 `patch_seq` 及以下的补丁已被快照包含（在途补丁按此去重）；`end` 表示子代理已结束，
  客户端此时取一次权威快照收尾。`delta` 走 `message_update`，所以子代理的正文是流式的，不是
  每条消息落一次。
- `approval_request`（服务器发起的事件）：
  `{"type":"event","event":{"type":"approval_request","request_id":"a0","tool_name":"bash","args":"{\"command\":\"ls\"}","kind":"confirm","risk":null,"target":null,"reason":"..."}}`，
  客户端用 `approval` 请求回答；默认 120 秒无响应按 `deny` 处理。

### 最小客户端

```python
import json, subprocess, sys
p = subprocess.Popen([sys.executable, "-m", "zenagent.cli.main", "rpc"],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
p.stdin.write(json.dumps({"type":"prompt","id":"1","text":"say hi"}) + "\n"); p.stdin.flush()
for line in p.stdout:
    msg = json.loads(line)
    if msg.get("type") == "result" and msg.get("id") == "1":
        print(msg["text"]); break
p.stdin.write(json.dumps({"type":"shutdown","id":"2"}) + "\n"); p.stdin.flush()
```

### 常用请求示例

```json
{"type":"prompt","id":"p1","text":"what is in this picture?","images":["shot.png"]}
{"type":"session","id":"s1","op":"new"}
{"type":"session","id":"s2","op":"list","scope":"all"}
{"type":"command","id":"c1","name":"mode","argument":"plan"}
{"type":"command","id":"c2","name":"lang","argument":"zh"}
{"type":"tools","id":"t1"}
{"type":"model","id":"m1","model_id":"deepseek/deepseek-flash"}
```

### 宿主级请求

宿主本身处理少量跨 slot 的请求；没有 `project` 字段时落在当前激活 slot 的项目上。
其余请求原样转发给目标 slot，并且 slot 发出的帧都带 `project`。

| type | 字段 | 作用 |
|---|---|---|
| `hello` | — | 协议版本握手：返回 `protocol_version`、当前 `active` 项目和全部常驻 `projects` |
| `project` | `op`, `root?`, `resume?`, `background?` | `open` / `switch` / `close` / `relocate`；打开项目或并行会话 slot |
| `runs` | `op`, `runId?`, `kind?`, `agent?`, `workItem?`, `session?`, `status?`, `since?`, `limit?` | `list` / `get` 项目 run 账本（只读） |
| `automations` | `op`, `task_id?`, `title?`, `prompt?`, `project?`, `schedule?`, `permission?`, `model?`, `thinking?`, `timeout_minutes?`, `max_runs?`, `keep_runs?`, `enabled?` | `list` / `get` / `create` / `update` / `delete` / `set_enabled` / `run_now` / `stop` / `preview`；变化经推送帧 `automation_changed` 到达 |
| `terminal` | `op` | 桌面终端会话 |

```json
{"type":"runs","id":"r1","op":"list","project":"/repo","kind":"subagent","limit":20}
```

```json
{"type":"automations","id":"a1","op":"create","title":"日报","prompt":"跑取数脚本找异常","schedule":"daily 09:00"}
```

宿主级不再有 `supervisor` / `workspace` / `swarm` / `zen_fleet` 四个族：0.15 删除了
zen 与 swarm 两个工作区模式，coding 是唯一形态，交互直接走 `prompt`。

## Python SDK（同进程嵌入）

```python
from zenagent.agent import Agent
from zenagent.tools import ALL_TOOLS
from zenagent.types import AssistantMessage, TextContent

agent = Agent(
    model=model,                      # zenagent.providers.catalog.Model
    system_prompt="be brief",
    tools=list(ALL_TOOLS),
    api_key="...",
)

agent.subscribe(lambda event: print(event.type))   # 可选：观察事件
await agent.prompt("explain this repo")
last = agent.messages[-1]
if isinstance(last, AssistantMessage):
    print("".join(b.text for b in last.content if isinstance(b, TextContent)))
```

常用 API：

| 成员 | 作用 |
|---|---|
| `await agent.prompt(text, images=None)` | 跑一轮（内部是 task，可并发 abort） |
| `agent.subscribe(fn)` | 订阅 AgentEvent，返回取消订阅函数 |
| `agent.steer(text)` | 追加 steering 消息（工具轮次后生效） |
| `agent.abort()` | 取消当前 run |
| `await agent.wait_for_idle()` | 等 run 结束 |
| `agent.messages` | 只读历史 |
| `agent.replace_messages(...)` / `agent.reset()` | 恢复/清空会话 |
| `agent.termination` | `None`/`stop`/`length`/`error`/`aborted`/`loop_detected`（`max_turns`/`max_cost` 为历史值，不再产生） |
| `agent.termination_detail` | 终止有原因时的说明（`loop_detected` 时形如 `5x bash({...})`），否则 `None` |

自己投影事件（wire 增量帧、自带渲染层）时用 `TranscriptBuilder`，它和
`ChatController.transcript` 是同一套映射：

```python
from zenagent.app.views import TranscriptBuilder

builder = TranscriptBuilder()
unsubscribe = runtime.agent.subscribe(builder.apply)  # 返回 True 表示视图变了
for view in builder.views:            # list[TranscriptView]
    ...
builder.finalize()                    # run 中途死掉时收尾最后一行
```

需要会话、MCP、skills、审批与命令时用 app 层：`Runtime.bootstrap(RuntimeOptions(...))`
+ `ChatController`，见 `examples/embed.py`；RPC 就是这套对象之上的 JSONL 协议。
完全离线的最小例子：`examples/custom_tool.py`；其他示例：`examples/headless.py`、
`examples/embed.py`、`examples/mcp.py`、`examples/rpc_client.py`、
`examples/unattended_bot.py`。每个示例演示什么、需要不要 key，见 `examples/README.md`。

### 嵌入自己的宿主

不是 coding agent 的宿主（聊天 bot、任务执行器）只需要三个开关：

| 字段 | 行为 |
|---|---|
| `RuntimeOptions.system_prompt` | 整段替换基础系统提示（`AgentProfile.extra_prompt` 仍追加）；context files / skills / memory / extension 提示与 mode note 都不再拼上去 |
| `RuntimeOptions.session_path` | 宿主钉住的会话文件：存在则续写，不存在则懒建（第一次写盘才出现）；路径原样使用（只展开开头的 `~`），与 `resume` 同时给会报错 |
| `RuntimeOptions.coding_scaffolding` | `False` 跳过快照日记、子代理工具与自动标题；后台任务管理器与 LSP 客户端是引用计数单例，仍会获取（bash/lsp 工具会惰性用到它们，跳过获取反而没人释放） |

`examples/unattended_bot.py` 是这三者的完整用法。

### 类型支持与版本策略（py.typed）

从 0.16.7 起，发布的包内含 PEP 561 的 `py.typed` 标记，下游不需要任何配置：
编辑器补全、mypy、pyright 直接读取包里的内联注解。

- **注解就是契约**：仓库不发布 `.pyi` 存根，改注解等于改契约。
- **公开面**：`zenagent/__init__.py` 的 `__all__`，加上本文出现的 `Agent`、
  `Runtime` / `RuntimeOptions`、`ChatController`，`zenagent.app` 顶层懒加载门面的
  App SDK 入口（`ZenAppSpec`、`AppCommandSpec`、`ExtRpcError`、`AgentProfile`、
  `CommandResult`、`prepare`），以及 `zenagent.app.views` 的视图类型
  （`TranscriptView`、`MessageView`、`ToolCallView`、`JobView` 等），还有把
  `AgentEvent` 映射成视图的 `TranscriptBuilder`。
- **是检查，不是兼容承诺**：不提供向后兼容垫片，破坏性更新可能随 minor 版本发布，
  升级前读 CHANGELOG。
- **覆盖范围**：`zenagent.types` 与 `zenagent.app` 的视图/会话/运行时/命令入口已移出
  mypy 基线、由 CI 强制检查；仍有约 60 个内部模块在基线内（如 `zenagent.config`、
  多数 provider 适配器、部分工具），它们的注解可能不完整，遇到错误请上报。
- 嵌入方**不要** `from zenagent.config import ...`：上下文守卫由 `Runtime` 建好，用
  `runtime.guard`；`zenagent.config` 仍在 mypy 基线内，不作为契约面。
- **用法**：`pip install zenagent-py` 后直接 `mypy --strict your_app.py`，无需手写 stubs。

收益最大的是联合类型——转录、消息、工具状态都是联合，`isinstance` 收窄后才有成员：

```python
import sys

from zenagent.app import ChatController, MessageView, Runtime, RuntimeOptions, ToolCallView


async def main() -> None:
    runtime = await Runtime.bootstrap(RuntimeOptions())
    chat = ChatController(runtime)
    await chat.submit("explain this repo")
    await chat.wait_for_idle()
    for view in chat.transcript:            # list[TranscriptView]
        if isinstance(view, MessageView) and view.kind == "assistant":
            print(view.text)
        elif isinstance(view, ToolCallView) and view.status == "error":
            print(f"{view.name}: {view.result_text}", file=sys.stderr)
    await runtime.close()
```

## 源码对照

- RPC：`zenagent/cli/rpc/`（`RpcHost`、`RpcServer`、`serialize_event`、`ops_*`、审批往返）
- SDK：`zenagent/agent/agent.py::Agent`；app 层：`zenagent/app/runtime/core.py`、`zenagent/app/chat.py`
- 示例：`examples/`
- 对应测试：`tests/test_rpc.py`、`tests/test_rpc_v2.py`、`tests/test_examples.py`
