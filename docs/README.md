# ZenAgent 文档

docs/ 里只有三类东西：**给人读的产品文档**、**给未来的过程档案**、**本地生成物**。
日常只需要第一类；另外两类留在仓库里是为了追溯，不必通读。

## 先读这三篇

| 你想… | 读 |
|---|---|
| 用起来 | [CLI](guide/cli.md) · [TUI](guide/tui.md) |
| 看懂内核 | [架构总览](architecture.md) |
| 嵌入到自己的程序 | [RPC 与 Python SDK](guide/rpc-sdk.md) · [构建下游产品](guide/downstream-apps.md) |

## 在浏览器里看

产品文档有一套 VitePress 站点：<https://encyc.github.io/zen-agent/>。
本地预览：`cd docs && npm install && npm run dev`（构建：`npm run build`，产物在 `.vitepress/dist/`）。
站点只收录下面「一、产品文档」；档案区与本地生成物只在 GitHub 上浏览。

## 一、产品文档（跟着代码维护）

### 1. 架构总览

[架构总览](architecture.md) — 七层依赖、一次请求的完整数据流、为什么这样分层，以及架构图的治理规则。
历史逐文件架构图 [public/architecture-full.html](public/architecture-full.html) 已 **SUPERSEDED**（2026-11-09 快照，不含 Bot 等后续变更，仅作历史参考）；
模块级简化版与 v2 渲染版由 archify 工作流**本地生成、不入库**。

### 2. 使用指南（guide/）

面向使用者，解释「怎么用 + 边界行为」，不要求读源码：

- [CLI](guide/cli.md) · [斜杠命令](guide/commands.md) · [项目与全局作用域](guide/projects.md) · [配置与目录](guide/config.md) · [工具与权限](guide/tools-permissions.md)
- [MCP](guide/mcp.md) · [插件与连接器](guide/plugins.md) · [Skills 与模板](guide/skills-templates.md) · [扩展](guide/extensions.md)
- [会话/导出/用量](guide/sessions.md) · [RPC 与 Python SDK](guide/rpc-sdk.md) · [构建下游产品](guide/downstream-apps.md) · [自动化任务](guide/automations.md)
- [Bot](guide/bot.md) · [TUI](guide/tui.md) · [界面语言（i18n）](guide/i18n.md)

### 3. 内核导读（internals/）

面向学习，解释「为什么这么写 + 不变量 + 失败模式」，按执行顺序读：

- [类型与事件](internals/types-events.md) → [Provider 层](internals/providers.md)
- [Agent Loop](internals/agent-loop.md) → [Agent 类](internals/agent-class.md)
- [工具内核](internals/tools-internals.md) → [Web 搜索链](internals/web-search.md) → [上下文与压缩](internals/context-compaction.md)
- [护栏与校验](internals/guardrails.md) → [持久化/重试/崩溃](internals/persistence.md) → [Run 账本](internals/run-ledger.md)
- [MCP 内核](internals/mcp-internals.md) · [扩展内核](internals/extensions-internals.md)
- 横向总览：[累计三层 Harness：Coding → Bot → Swarm](internals/three-layer-harness.md) — 三层怎样逐层长出来、各自新增什么、复用什么，以及顶层试了三次才站稳的经过
- 对照阅读：[配置持久化（codex/omp/dsh）](research/config-persistence.md)

### 4. 速查（reference/）

表格化速查，不做解释：

- [核心契约](reference/contracts.md) · [事件全表](reference/events.md) · [文件地图](reference/file-map.md)

### 5. 项目现状与开发

- [功能地图](feature-map.md)：功能 → 源码 → 测试，任何功能都能从这里跳到实现
- [五端能力矩阵](frontend-matrix.md)：tui / gui / repl / headless / acp 各有什么，新增功能时同步维护
- [功能清单](feature-inventory.md) · [测试策略](testing.md) · [开发与发版](development.md) · [评测全景](eval-landscape.md)

## 二、档案区（历史记录，不需要读）

| 目录 | 是什么 | 什么时候有用 |
|---|---|---|
| [research/](research/) | 调研笔记（omp-cli-study、bot-research、SDK 生态等） | 追溯某个设计当初比较过什么 |
| [reviews/](reviews/) | 历次架构评审与体检报告 | 想弄清某块为什么是现在这样 |
| [arch-gov/](arch-gov/) | 旧架构治理快照（**SUPERSEDED**，2026-11-14 历史档案） | 只用于追溯，不是当前基线 |
| [superpowers/plans/](superpowers/plans/) | 每个功能的施工计划 | 查某功能当时的任务拆分与验收方式 |
| [superpowers/specs/](superpowers/specs/) | 每个功能的设计文档 | 查某个决策的原始动机 |
| `posts/` · `za/`（不入库）· [demo/](demo/) | 对外文章草稿与演示记录 | 写宣传稿时 |
| [assets/](assets/) | 文档图片 | — |
| [architecture/](architecture/) | `budget.json`：架构结构预算配置（类/函数/导出/环基线），**不是文档** | 改架构预算时 |

这些目录的路径被 CHANGELOG 和部分测试引用（如 `docs/research/omp-cli-study/`）：
**保持路径稳定，不要为了"整齐"搬家。**

## 三、本地生成物（不入库）

- `explorer/`：文档浏览器构建产物，已被 `.gitignore` 忽略（`node_modules/` 约 2500 个文件）。
  它出现在 `ls docs/` 里，但不在 git 里，也不是文档。

## 新增文档放哪里

| 内容 | 位置 |
|---|---|
| 面向使用者的用法与边界 | `guide/` |
| 实现原理、不变量、失败模式 | `internals/` |
| 纯表格速查 | `reference/` |
| 调研、评审、计划、设计过程 | 各自的档案目录，**不进上面的主线索引** |

## 文档与代码的同步约定

- 代码里的行号会漂移，文档只写**符号名**（如 `AgentTool.execute`、`stream_with_retry`），不贴固定行号。
- 每篇末尾的「源码对照」给出文件路径 + 符号名，可直接 `grep -n "class Agent" zenagent/agent/agent.py`。
- **类型即契约**：公开入口的注解随 `py.typed` 发布并由 CI mypy 守卫，文档里的示例代码必须能通过类型检查。
- 行为以测试为准；文档与测试冲突时先看测试（`scripts/check.sh` 是唯一闸门）。

## 一句话记住这套设计

> 内核只有一个契约：`StreamFn` **永不抛异常**，所有失败都变成事件；取消是**协议内的正常状态**而不是
> `asyncio.CancelledError`；工具**永远返回结果**，所以 loop 里没有任何 `try/except` 包裹工具执行。
> 其余所有能力（MCP、skills、模板、扩展、RPC）都是在这套契约之上「接线」，不改变内核。
