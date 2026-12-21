# ZenAgent

[![PyPI](https://img.shields.io/pypi/v/zenagent-py.svg)](https://pypi.org/project/zenagent-py/)
[![CI](https://github.com/encyc/zen-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/encyc/zen-agent/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/downloads/)

简体中文 · [English](https://github.com/encyc/zen-agent/blob/main/README.md)

一个**能读完、能嵌进自己程序、能改**的编码代理：纯 Python 内核，运行时只依赖 `httpx`，
五个入口（TUI、REPL、headless、RPC、ACP），外加一个桌面端——它只是同一个运行时的另一个客户端。
它读写文件、跑命令、联网搜索、把自成一体的任务交给子代理、维护任务清单——从桌面端、终端、
一次性的 headless 调用，或你自己的程序里都行。

仓库 <https://github.com/encyc/zen-agent> · PyPI 包名 `zenagent-py`（import 名 `zenagent`）

![ZenAgent 桌面端：一轮进行中的会话，带工具行、过程分组与任务清单](https://raw.githubusercontent.com/encyc/zen-agent/main/assets/screenshots/desktop-chat.png)

## 一个会话，一个 agent

ZenAgent 是编码代理，不是一个要在模式之间切换的工作区。一个会话就是：一个项目里、一段对话、
一个 agent。桌面端按项目组织会话，五个入口驱动同一个运行时；没有第二个需要盯着看的编排器。
定时轮次、会跨轮续跑的目标、找回旧会话、子代理，都是 agent 在这个会话里能用的工具。

唯一的「模式」是权限：`plan`（只读）、`ask`（写操作与命令要确认）、`auto`（不打断）。
`zen` 默认 `ask`，`--mode` 改它。

## 安装

```bash
uv tool install "zenagent-py[cli]"   # 或：pip install "zenagent-py[cli]"
zen --version
```

需要 Python **3.11+**（3.11–3.14 都发）。只装内核（`pip install zenagent-py`）拿到的是 SDK，
不含终端界面。

API key 从环境变量读，变量名按 provider 定义在
[`zenagent/catalog.yaml`](https://github.com/encyc/zen-agent/blob/main/zenagent/catalog.yaml)：

| provider | 环境变量 |
|---|---|
| `openai` | `OPENAI_API_KEY` |
| `zai` | `ZAI_API_KEY` |
| `zai-coding-cn` | `ZAI_CODING_CN_API_KEY` |
| `deepseek` | `DEEPSEEK_API_KEY` |
| `kimi` | `KIMI_API_KEY` |
| `moonshotai`, `moonshotai-cn` | `MOONSHOT_API_KEY` |
| `minimax` | `MINIMAX_API_KEY` |
| `minimax-cn` | `MINIMAX_CN_API_KEY` |
| `google` | `GEMINI_API_KEY` |
| `xai` | `XAI_API_KEY` |
| `openrouter` | `OPENROUTER_API_KEY` |
| `xiaomi` | `XIAOMI_API_KEY` |
| `xiaomi-token-plan-cn` | `XIAOMI_TOKEN_PLAN_CN_API_KEY` |
| `xiaomi-token-plan-ams` | `XIAOMI_TOKEN_PLAN_AMS_API_KEY` |
| `xiaomi-token-plan-sgp` | `XIAOMI_TOKEN_PLAN_SGP_API_KEY` |
| `opencode-go` | `OPENCODE_API_KEY` |

海外站与国内站是两个 provider，共用同一个 key（`moonshotai` / `moonshotai-cn`）。
包月套餐端点（`zai-coding-cn`、`xiaomi-token-plan-*`）按量计 0。

配一个 `[providers.custom.<id>]` 表，同一个内核就能指向任何 OpenAI 兼容的 endpoint（本地服务也算）
——见[配置](https://github.com/encyc/zen-agent/blob/main/docs/guide/config.md)。

### 第一次运行

```bash
zen                                     # TUI：转录、工具卡、侧栏
zen --no-tui                            # 行式 REPL，共用同一套命令
zen -p "explain this repo" --json       # headless：一个 JSON 对象，适合脚本/CI
```

TUI 每小时最多查一次 PyPI，有新版本时安静打一行；`-p`/`--json` 从不检查。
`ZENAGENT_NO_UPDATE_CHECK=1` 关掉它。

## 这是什么，为什么

编码代理要么闭源、锁死厂商，要么大到「改一层要先读十层」。ZenAgent 是那个小的：一个晚上能读完、
一个下午能嵌进项目、不需要谁批准就能改的 Python 内核。

- **只有一个依赖。** `types`、`events`、`providers`、`agent`、`tools` 只 import `httpx`，
  没有别的；wheel 约 1 MB 纯源码，你和模型之间没有 daemon。
- **纯 Python。** 没有 node runtime、没有编译步骤 —— `pip install` 就跑。
- **一套内核，五个入口。** TUI、REPL、headless（`-p`/`--json`）、`zen rpc`（JSONL 协议）
  和 `zen acp`（编辑器用的 Agent Client Protocol）驱动的是同一个运行时，行为一致。
- **做 GUI 是写客户端，不是重写。** RPC 面已经存在，所以 Tauri 桌面端复用它，
  而不是 fork 一份内核 —— 提供 macOS、Windows、Linux 安装包。
- **桌面端是工作台。** 同一个会话，加上逐步的 Trace、Git 审查栏、终端、文件树、项目记忆、
  内置浏览器、agent 随手画的图表，以及一个读内核账本的用量页。
- **三十行嵌进你的程序。** `Agent(model=..., tools=..., api_key=...)` 加一个 subscribe 回调：
  你的工具、你的存储、你的事件循环。
- **扩展不用重启。** skills、提示词模板、扩展、MCP server、自定义 provider 全是文件，
  `/reload` 当场生效。
- **不锁厂商。** 四个协议适配器（`openai-completions`，含 zai/deepseek 方言；`openai-responses`、
  `anthropic-messages`、`google-generative-ai`）加一份内置 catalog（带单价和上下文窗口）。
- **花费看得见。** `zen usage`、`/usage`、转录里逐轮成本，以及 `[limits]` 里的预算。
- **历史也是工具。** `list_sessions`、`search_sessions`、`read_session` 让 agent 自己去找
  早先会话里已经定下的结论，而不是让你再贴一遍。
- **定时任务就是一个文件。** 一条自动化 = 一段保存的 prompt + `daily HH:MM` 或 `every N<m|h>`；
  每个项目一个 daemon 在固定会话里跑一轮，报告留在那里。
- **目标能活过一轮。** `/goal <objective>` 会一轮接一轮地做下去，直到你写的检查命令通过
  （`--check "cmd"`）、预算用尽，或者你把它暂停 —— 判据是那条命令的退出码，不是模型对自己的评价。
- **shell 命令跑在 OS 沙箱里。** macOS 用 Seatbelt，Linux 用 bubblewrap：工作区可写，
  凭据路径拒之门外，宿主有后端时 `auto` 自动开启。

## 特性

| | 你能拿到什么 | 去哪看 |
|---|---|---|
| **一个小的内核** | 七层依赖严格向下；每一层都能单独换掉 | [架构](https://github.com/encyc/zen-agent/blob/main/docs/architecture.md) |
| **五个入口** | TUI（转录、工具卡、侧栏）、REPL、headless 一次性调用、RPC/SDK、ACP（Zed 等编辑器） | [CLI](https://github.com/encyc/zen-agent/blob/main/docs/guide/cli.md) · [TUI](https://github.com/encyc/zen-agent/blob/main/docs/guide/tui.md) · [ACP](https://github.com/encyc/zen-agent/blob/main/docs/guide/acp.md) |
| **内置工具** | 文件读写、带后台作业的 bash、grep/glob、联网搜索 + 抓取、子代理、任务清单、项目记忆、LSP、GitHub（装了 `gh` 才有）、checkpoint/rewind、跨会话检索、图表（桌面端） | [工具与权限](https://github.com/encyc/zen-agent/blob/main/docs/guide/tools-permissions.md) |
| **62 条命令** | TUI 与 REPL 共用同一套斜杠命令，支持 Tab 补全 | [斜杠命令](https://github.com/encyc/zen-agent/blob/main/docs/guide/commands.md) |
| **可扩展** | skills、模板、扩展、MCP server、插件、自定义 provider —— 全是文件驱动 | [扩展](https://github.com/encyc/zen-agent/blob/main/docs/guide/extensions.md) · [MCP](https://github.com/encyc/zen-agent/blob/main/docs/guide/mcp.md) · [插件](https://github.com/encyc/zen-agent/blob/main/docs/guide/plugins.md) |
| **自动化任务** | 每个项目一个 daemon，按计划跑一轮；定义是纯文件，CLI 与桌面端共用 | [自动化任务](https://github.com/encyc/zen-agent/blob/main/docs/guide/automations.md) |
| **Bot** | 同一个 agent 离开终端：每个 bot 一份 `bot.yaml`，本地网关（`zen bot up`，可选依赖 `[bot]`）带飞书、钉钉、web 适配器，支持定时触发，审批开成票据，没人盯着的轮次按只读 / 拒写 / 先问的策略跑 | [架构](https://github.com/encyc/zen-agent/blob/main/docs/architecture.md) · [三层 Harness](https://github.com/encyc/zen-agent/blob/main/docs/internals/three-layer-harness.md) |
| **Swarm** | `/swarm <任务>`：当前会话的 agent 当协调者，worker 可以隔离在各自的 git worktree 或分支里，共用一块消息板；不用的时候什么都不挂载 | [斜杠命令](https://github.com/encyc/zen-agent/blob/main/docs/guide/commands.md) · [三层 Harness](https://github.com/encyc/zen-agent/blob/main/docs/internals/three-layer-harness.md) |
| **可嵌入** | Python 里用 `Agent` + `subscribe`（带类型，发布 `py.typed`）；其它语言用 `zen rpc`；上面还有一层可组合的 App SDK | [RPC 与 SDK](https://github.com/encyc/zen-agent/blob/main/docs/guide/rpc-sdk.md) · [下游应用](https://github.com/encyc/zen-agent/blob/main/docs/guide/downstream-apps.md) |
| **桌面端** | 同一个 `zen rpc` 之上的 Tauri 外壳：会话与项目、分屏、Chat 与 Trace 两个视图、文件、Git 审查、终端、记忆、内置浏览器、图表、插件、用量、自动化、审批、自动更新 | [desktop](https://github.com/encyc/zen-agent/blob/main/desktop/README.md) |

### 桌面端

桌面端是同一个内核套一层 Tauri 外壳，也是一个会话最完整的视图：左侧会话与项目，中间是这一轮，
旁边是工作面板。这一轮有两个视图 —— **Chat**（工具行与过程分组的转录）和 **Trace**（记录下来的执行过程）；
面板里放着 Git 审查栏、文件树、终端、项目记忆、插件和内置浏览器。一个会话可以分屏到另一个会话旁边，
也可以拖成独立窗口；打开着的项目由宿主保持常驻。

活过一轮的工作会画成「工作」，而不是画成你说的话：`bash async` 起手就是一张卡片，结果落回同一张卡，
并且自己重新进入上下文 —— 会话不用等你下一句话才发现它跑完了。agent 画的图表直接出现在转录里，
「设置 → 用量」读的是内核一直在写的账本。

审查栏把工作区改动分组，点开任何文件都是内联 diff，下面还有提交图——不用离开对话就能读完一次改动。

![工作面板的 Git 审查栏：分组变更、内联 diff 与提交图](https://raw.githubusercontent.com/encyc/zen-agent/main/assets/screenshots/desktop-review.png)

#### 自动化任务

一条任务 = 一段保存的指令 + 一个时间表。看板是一张时刻表：未来 24 小时在同一条轴上，
正在运行的和需要关注的排在前面。点进任务是一个 profile，指令、最近一次报告、运行历史
和时间表放在一起。

![自动化看板：24 小时时间轴、正在运行的轮次，以及按紧急程度分组的任务](https://raw.githubusercontent.com/encyc/zen-agent/main/assets/screenshots/desktop-automations.png)

## 参与贡献

```bash
uv sync --extra cli      # 内核 + 终端界面 + 开发工具
bash scripts/check.sh    # 唯一门禁：sync + ruff + pytest（CI 跑的完全一致）
```

包本身支持 3.11+，但仓库把 `.python-version` 固定在 3.15 —— 那是 `uv` 的开发工具链，
不是使用者的门槛。

接下来读什么：

| | |
|---|---|
| [架构总览](https://github.com/encyc/zen-agent/blob/main/docs/architecture.md) | 分层，以及一次请求会碰到什么 |
| [斜杠命令](https://github.com/encyc/zen-agent/blob/main/docs/guide/commands.md) | 全部 62 条命令 |
| [配置与目录](https://github.com/encyc/zen-agent/blob/main/docs/guide/config.md) | `config.toml`、provider、预算 |
| [自动化任务](https://github.com/encyc/zen-agent/blob/main/docs/guide/automations.md) | 定时轮次与项目级 daemon |
| [插件](https://github.com/encyc/zen-agent/blob/main/docs/guide/plugins.md) | 能力包：把外部应用接成模型可用的工具，一个目录加一份 manifest |
| [ACP](https://github.com/encyc/zen-agent/blob/main/docs/guide/acp.md) | 从编辑器里驱动 ZenAgent |
| [下游应用](https://github.com/encyc/zen-agent/blob/main/docs/guide/downstream-apps.md) | 嵌入外壳、自定义网关、App SDK |
| [核心契约](https://github.com/encyc/zen-agent/blob/main/docs/reference/contracts.md) | 内核赖以成立的不变量 |
| [开发与发版](https://github.com/encyc/zen-agent/blob/main/docs/development.md) | 门禁、打包检查、发版流程 |
| [文档索引](https://github.com/encyc/zen-agent/blob/main/docs/README.md) | 其余全部，按阅读顺序 |

**沙箱是一道围栏，不是判词。** 它限定一条 shell 命令能碰到什么，但不会告诉你下这条指令的是不是你自己。
`/sandbox` 能看到当前模式、后端和环境变量覆盖；两种后端都没有的宿主上，沙箱是关的，不会默认假装它开着。

MITNC-1.0（MIT + NO CLAUDE）许可 —— 见 [LICENSE](https://github.com/encyc/zen-agent/blob/main/LICENSE)。
