# 快速开始

## 环境

Python **3.11+**（3.11–3.14 均可）。只装内核不需要任何额外依赖；终端界面（TUI/REPL）在 `[cli]` extra 里。

## 安装

```bash
uv tool install "zenagent-py[cli]"   # 或：pip install "zenagent-py[cli]"
zen --version
```

只要 SDK 的话：

```bash
pip install zenagent-py
```

## API key

key 从环境变量读取，变量名由 provider 决定。常见的几个：

| provider | 环境变量 |
|---|---|
| `openai` | `OPENAI_API_KEY` |
| `deepseek` | `DEEPSEEK_API_KEY` |
| `zai` | `ZAI_API_KEY` |
| `google` | `GEMINI_API_KEY` |

完整清单与自定义 OpenAI 兼容端点见[配置与目录](/guide/config)。

## 第一次运行

```bash
zen                                     # TUI：转录、工具卡片、侧边栏
zen --no-tui                            # 行式 REPL，命令与 TUI 相同
zen -p "explain this repo" --json       # headless：一个 JSON 对象，适合 CI
```

权限只有三种模式：`plan`（只读）、`ask`（写文件和执行命令前确认）、`auto`（不询问）。
`zen` 默认 `ask`，用 `--mode` 切换。

## 嵌入到 Python

```python
from zenagent.agent import Agent
from zenagent.tools import ALL_TOOLS

agent = Agent(
    model=model,                      # zenagent.providers.catalog.Model
    system_prompt="be brief",
    tools=list(ALL_TOOLS),
    api_key="...",
)

agent.subscribe(lambda event: print(event.type))
await agent.prompt("explain this repo")
```

需要会话持久化、MCP、skills、审批与斜杠命令时用 app 层：
`Runtime.bootstrap(RuntimeOptions())` + `ChatController`，见 [RPC 与 Python SDK](/guide/rpc-sdk)。
包内带 `py.typed`，编辑器和 `mypy --strict` 会直接检查这些调用。

## 下一步

- [CLI](/guide/cli) · [TUI](/guide/tui) · [斜杠命令](/guide/commands)
- [架构总览](/architecture)
- [RPC 与 Python SDK](/guide/rpc-sdk)
