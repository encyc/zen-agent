---
layout: home

hero:
  name: ZenAgent
  text: 可读、可嵌入、可修改的编码 Agent
  tagline: 一个纯 Python 内核（唯一运行时依赖 httpx），TUI、REPL、headless、RPC 与 ACP 共用同一个 runtime，桌面端只是另一个客户端。
  image:
    src: /logo.png
    alt: ZenAgent
  actions:
    - theme: brand
      text: 快速开始
      link: /guide/quick-start
    - theme: alt
      text: 架构总览
      link: /architecture
    - theme: alt
      text: GitHub
      link: https://github.com/encyc/zen-agent

features:
  - title: 一个小内核
    details: 七层依赖严格向下，读一遍就能改一层；wheel 约 1 MB 纯源码，你和模型之间没有守护进程。
  - title: 五个界面，一个 runtime
    details: TUI、REPL、headless（-p/--json）、zen rpc 与编辑器用的 zen acp 驱动同一套 Runtime，行为不会各走各的。
  - title: 嵌入只需要 30 行
    details: Agent + subscribe 就是全部；发布带 py.typed，编辑器和 mypy 直接读取真实签名。
  - title: 文件即扩展
    details: Skills、提示词模板、扩展、MCP server、自定义 provider 都是文件，/reload 即时生效。
  - title: 成本与历史可见
    details: 每次请求的 cost、usage 与预算开关都在 [limits] 里；历史会话是 agent 可以调用的工具。
  - title: 自动化是一行配置
    details: 一个保存的 prompt 加上 daily HH:MM 或 every N<m|h>，每个项目按计划跑一轮。
  - title: 离开终端也能用
    details: 一个 bot.yaml 把同一个 agent 接到飞书或钉钉，无人值守默认只读、要确认的开成票据；/swarm 让多个 worker 各居 worktree 同时干活。
---

## 从这里开始

### 第一次用

- [快速开始](/guide/quick-start)：安装、API key、第一次运行
- [CLI](/guide/cli) · [TUI](/guide/tui) · [斜杠命令](/guide/commands)
- [配置与目录](/guide/config)：`config.toml`、providers、预算

### 想读懂它

- [架构总览](/architecture)：七层依赖与一次请求的完整数据流
- [Agent Loop](/internals/agent-loop) · [Agent 类](/internals/agent-class)
- [核心契约](/reference/contracts)：内核只依赖的几条不变量

### 嵌入与集成

- [RPC 与 Python SDK](/guide/rpc-sdk)：同进程嵌入，或从任何语言走 JSONL
- [ACP 与编辑器](/guide/acp)：Zed 等 ACP 客户端直接拉起 `zen acp`
- [工具与权限](/guide/tools-permissions) · [MCP](/guide/mcp)
- [扩展](/guide/extensions) · [插件与连接器](/guide/plugins)
- [Bot](/guide/bot)：一个 `bot.yaml` 把 agent 接到飞书 / 钉钉 / mock 渠道
- [自动化任务](/guide/automations)：按时间表跑一轮，定义与 CLI/桌面共用

### 项目现状

- [功能地图](/feature-map) · [五端能力矩阵](/frontend-matrix) · [测试策略](/testing)
- [开发与发版](/development)
