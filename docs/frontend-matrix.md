# 五端能力矩阵

> **维护型文档**：回答「哪个前端有哪些能力」。与 [feature-map.md](feature-map.md) 互补——那篇回答
> 「功能在哪实现、怎么测」，本篇回答「TUI / RPC+GUI / REPL / Headless / ACP 五个面各自有什么」。
>
> - 最近盘点：**2026-12-25**（完成五面能力对齐 Round 2 Wave 1–3：`v0.22.5`，协议 `v5`，63 条共享斜杠命令，66 个 RPC `REQUEST_KINDS`，10 个 CLI 子命令）。
> - 本轮成果（Round 2, 2026-12-25）：锁盘 ACP `/swarm` 过滤与 Headless/ACP 非空闲唤醒边界（`background_wakeup=False`）；对齐 MCP 项目级启停与作用域切换（共享 `/mcp` + `zen mcp` CLI）；将 `zen usage` 与共享 `/usage` 统一到 `JsonlUsageLedger.summarize_window`；新增共享 `/ssh` 只读与连通性测试命令；TUI `/settings` 补齐 Provider Router 开关；抽取 `app/commands/dispatch.py` 统一收口 `/skill:<name>`（含句中）、共享命令、`templates` 与 `extension_commands` 到 TUI / REPL / RPC / ACP 四端。
> - 本轮成果（Round 1, 2026-12-06）：修复 9 项跨面回归与缺陷；对齐 OS Sandbox / Memory / Compaction / Worktree / Goal 预算可观测性与 Session/Project 生命周期；抽取 `app/goal/runner.py::GoalRunner` 打通 Headless `--goal` 与 ACP 单回合 `/goal`；补齐 `metrics` / `rewind` / `restore` 与 `commands[].args` Wire 面；ACP 深度补齐 `session/list|resume|fork`、slash/skills、`elicitation/create`、`diff` 块、回合 `usage`、全量回放、`mcpServers` 与 `sandbox` 选项；TUI 新增 `/review` Git Review 面板，REPL 新增 `/followup` / `/queue` / `/jobs logs` / subagent 实时流与审批前 diff 预览，Desktop 补接 `session.retry`、`runs`、`usage`、`tools`、`metrics`、`rewind`、`restore` 与参数补全。
> - 图例：`●` 完整 · `◐` 部分（文本降级 / 仅启动期 / 子集）· `—` 无（含设计边界刻意不做）

## 架构拓扑

**五个面全部经 `app/runtime/bootstrap.prepare()` 装配同一套前端栈**（`Runtime` + `ChatController` + `AppServices` + `CommandRegistry`），共享统一的 `--sandbox`、`--allow-outside`、权限门控与项目存储布局：

```
headless ──┐                                    one-shot / --goal / -p - stdin
REPL ──────┼── app/runtime/bootstrap.prepare() ──► app 层（Runtime / ChatController / GoalRunner / CommandRegistry）
TUI ───────┘        （进程内直连）                      │
GUI(Tauri) ── zen rpc (JSONL, v5) ──► RpcHost (多项目 + runs/terminal/automations) ──► RpcServer (slot)
ACP(Zed)   ── zen acp (ACP v1 stdio) ──► AcpAgent ──► AcpSession (本地工具 + OS Sandbox + PermissionGate)
```

## 五面能力矩阵

| 能力域 | RPC / GUI | CLI / TUI | REPL | Headless | ACP | 关键符号 / 说明 |
|---|:-:|:-:|:-:|:-:|:-:|---|
| 多轮对话 + 流式 | ● | ● | ● | ◐ | ● | Headless 为单轮或 `--goal` 多轮 |
| steer（运行中插话） | ● | ● | ● | — | — | `ChatController.steer` |
| follow_up 通道 | ● | ● | ● | — | — | REPL `/followup <text>` 走 `chat.follow_up` |
| 队列管理（排队/晋升/取回/中断） | ● | ● | ● | — | — | REPL `/queue [list\|promote\|drop\|clear\|interrupt]` |
| 工具审批 + 审批前 Diff 预览 | ● | ● | ● | ◐ | ● | 共享 `app/diff_preview.py::preview_diff`；ACP 走 `session/request_permission` |
| `ask` 结构化问答 | ● | ● | ● | — | ● | ACP 在 `clientCapabilities.elicitation` 时桥接 `elicitation/create`，否则降级 |
| 共享斜杠命令（63 条）+ 参数提示 | ● | ● | ● | — | ● | `app/commands/registry.py` + `app/commands/slash_args.py`；RPC 暴露 `commands[].args` 与 `source`；ACP 过滤会话切换类与 `/swarm` |
| `/skill:<name>`、模板与扩展命令 | ● | ● | ● | — | ● | `app/commands/dispatch.py::resolve_slash_input` 统一四端（含句中 `/skill:`、模板展开、扩展命令执行） |
| 无 Key 降级启动 + 切换恢复 | ● | ● | ● | ◐ | ● | 全交互面 `allow_missing_key=True`；切换已配置模型自动清错 |
| OS Sandbox 开关与可见性 | ● | ● | ● | ● | ● | 全 5 面 `--sandbox` + `/sandbox`；TUI `SettingsPanel`/`StatusBand`；Headless `[bash: sandbox-denied]` + `--json.sandbox_denials`；ACP `sandbox` configOption |
| Context Compaction 通知 | ● | ● | ● | ● | ● | `AgentEvent(type="context_compacted")` + `CompactionNotice` |
| Retry 重试状态实时推送 | ● | ● | ● | ◐ | ● | `retry_attempt` 事件全端可见；GUI 重试按钮走 `session.retry` op |
| Goal 多轮驱动与硬预算展示 | ● | ● | ● | ● | ● | `app/goal/runner.py::GoalRunner`；Headless `--goal`（默认 `max_turns=20`）；ACP 单回合 `/goal` |
| Session 生命周期（列/切/归档/删/分叉） | ● | ● | ● | ◐ | ● | CLI `zen sessions archive/unarchive/delete`；TUI `a`/`v`；REPL `/sessions switch\|archive\|delete`；ACP `session/list\|load\|resume\|fork` |
| Project 生命周期（列/删/迁移） | ● | ◐ | — | — | — | CLI `zen projects list/delete`；RPC `project` host op |
| Metrics 实时与项目落盘查询 | ● | ● | ● | ● | ● | 默认挂载内存 `MetricsSession` + 项目 `metrics.jsonl`；RPC `metrics` op；`/metrics` |
| Context Rewind（模型侧分支/检查点） | ● | ● | ● | — | ● | `app/commands/rewind.py`；RPC `rewind` op；`/checkpoints` |
| File Snapshot Restore（磁盘文件恢复） | ● | ● | ● | — | ● | `app/sessions/journal.py`；RPC `restore` op（与 `rewind` 明确分离）；`/restore` |
| Git Review 面板（diff/stage/discard/commit/log） | ● | ● | ◐ | — | — | 共享 `app/git_review.py`；TUI `/review` (`screens/git_review.py`)；REPL 文本摘要 |
| Git Worktree 总览与分支可见性 | ● | ● | ● | — | — | TUI `/worktrees` + `ToolCard` 分支显示；REPL `tool_execution_end` 独立行 |
| Runs 历史账本 | ● | ● | ◐ | — | — | Host `runs` op；TUI `/runs`；GUI `RuntimeDiagnostics` |
| Subagent 实时进展与转录 | ● | ● | ● | — | ● | TUI/GUI/REPL/ACP 均订阅 `runtime.subagent_observer`；REPL `/jobs logs <id>` |
| MCP 接入与协商 | ● | ● | ● | ● | ● | ACP 支持 `session/new` & `session/load` 的 `mcpServers`（`stdio` + Streamable `http`，受 `--no-mcp` 约束） |
| MCP 项目级作用域与开关 | ● | ● | ● | ◐ | ● | 共享 `/mcp [enable\|disable\|scope\|trust\|retry]` 与 `zen mcp` CLI 对齐 `zenagent/mcp/config.py` |
| SSH 专用工具与主机管理 | ● | ● | ● | ◐ | ● | `ssh_exec`/`ssh_transfer` 全端可用；新增共享 `/ssh [list\|show\|test]`，增删配置走 `zen ssh` 或 Desktop |
| Model Provider 自定义与热重载 | ● | ◐ | ◐ | — | — | 自定义 Provider CRUD 仅 Desktop/RPC `ops_providers.py`；TUI/REPL 仅查看、选模型、配 Key 与 `/reload` |
| Provider Router（fast/balanced/strong） | ● | ● | ● | ● | ● | 路由推理、`/router` 与 TUI `/settings` Router 行全端对齐；RPC `ops_router.py` 挂在 `providers` 下 |
| Core Usage Ledger（跨会话账本） | ● | ● | ● | ◐ | ● | `JsonlUsageLedger.summarize_window` 统一驱动 `zen usage --days`、`/usage [days]` 与 RPC `usage_stats` |
| Background Job Wakeup（后台唤醒） | ● | ● | ● | — | — | `ChatController` 挂载后台完成唤醒；Headless 与 ACP 刻意不做空闲无主唤醒 |
| Built-in Browser（MCP vs 桌面接管） | ● | ◐ | ◐ | ◐ | ◐ | Playwright MCP 工具五面可用；侧栏推流与 `browser_*` 7 op 为桌面专属 |
| Desktop Chart Tool（`render_chart`） | ● | — | — | — | — | `skills_recompose.py` 双门控，仅 `zen rpc --desktop-charts` 开启 |
| Subagent v2 与具名 Profile | ● | ● | ● | ◐ | ● | TUI/GUI/REPL/ACP 均支持；Headless 为单次任务子集 |
| Automations 调度与运行 | ● | ◐ | ◐ | ● | — | `zenagent/app/automation/run.py` 强制遵守 `read_only` 门控与退出清理 |
| Bot 网关与控制面（`zen bot`） | ● 桌面托管 | — | — | — | — | 桌面端由 `InProcessBotHost` 挂在 RpcHost 里；终端用 `zen bot up/status/logs/approve`（`zenagent/cli/bot_cmd.py`） |
| Coding Swarm（`/swarm` 编队） | ● 右栏标签 | ● | ● | — | — | `zenagent/app/swarm_wiring.py::AppSwarmBridge`；RPC `swarm_*`；未激活时零工具零提示词 |
| Headless 管道与结构化错误 | — | — | — | ● | — | `zen -p -` 从 stdin 读 prompt；`--json` 启动前错误输出结构化 JSON |
| 内置 Terminal / 多项目驻留 / 文件树 | ● | — | — | — | — | 桌面端专属能力（by design） |

## RPC Op 清单（协议 v5）

- **Slot 级（`RpcServer`）**：`hello` · `prompt` · `cancel` · `status` · `shutdown` · `steer` · `follow_up` · `tools` · `models` · `commands`（含可选 `args`）· `transcript` · `subagent_transcript` · `model` · `mode` · `usage` · `approval` · `ask` · `session` · `command` · `fs_list` · `fs_read` · `fs_exists` · `fs_index` · `memory` · `git_worktrees` · `git_changes` · `git_diff` · `git_log` · `git_show` · `git_stage` · `git_unstage` · `git_discard` · `git_commit` · `secrets` · `skills` · `ssh` · `prefs` / `set_pref` · `limits` · `plugins` · `mcp` · `metrics` · `rewind` · `restore` · `project` · `providers`（含 `router_get` / `router_save` 子 op）· `job_output` · `memory_set` / `memory_state` · `usage_stats` · `browser_watch` / `browser_unwatch` / `browser_takeover` / `browser_text` / `browser_key` / `browser_input` / `browser_dialog`
- **Host 级（`RpcHost`）**：`project` · `terminal` · `runs` · `automations` · `bot` · `ext`
- **Swarm 族**：`swarm_snapshot` · `swarm_post` · `swarm_member_transcript` · `swarm_action`（推 `swarm_*` 事件）

契约由 `desktop/src/rpc/types.ts::REQUEST_KINDS`（66 项）、`scripts/gen_rpc_ts.py --check` 与 `tests/test_rpc_contract.py` / `tests/test_rpc_protocol.py` 联合锁定。

## 刻意保留的设计边界

- **ACP 不路由客户端 `fs/*` / `terminal/*`**：工具全部在 ZenAgent 本地进程内执行，确保 OS Sandbox 与 `PermissionGate` 安全策略始终由 Agent 独占控制。
- **ACP `mcpCapabilities`**：支持 `stdio` 与 Streamable `http`（`{"http": true, "sse": false}`），遇到旧版 `sse` 声明记警告跳过；仅在当前 session 生效，不修改全局 `mcp.json`。
- **Context Rewind 与 File Restore 分离**：`rewind` / `/checkpoints` 仅管理模型上下文投影与分支；`restore` / `/restore` 仅管理 `SnapshotJournal` 磁盘文件快照。
- **Custom Providers CRUD 保持桌面 + 配置文件**：增删改自定义 Provider 仅在 Desktop 表单与 `config.toml` 提供；TUI / REPL 保留查看、选模型、配 Key 与 `/reload`。
- **Coding Swarm 看板与 ACP 过滤**：TUI / REPL 保持 `/swarm` 文本命令与简洁状态输出；ACP 显式过滤 `/swarm`，避免无消息板盲跑。
- **Background Job Wakeup 仅限交互前端**：后台完成自动唤醒仅用于 TUI / REPL / RPC；Headless 与 ACP 不触发空闲态无主唤醒。
- **Desktop 专属能力**：`render_chart`、Built-in Browser 实时推流与接管（`browser_*`）、Bot 工作台、Context Panel、Unified Pending Card 与 Lumen II 维持桌面专属。
