# 五端能力矩阵

> **维护型文档**：回答「哪个前端有哪些能力」。与 [feature-map.md](feature-map.md) 互补——那篇回答
> 「功能在哪实现、怎么测」，本篇回答「TUI / RPC+GUI / REPL / Headless / ACP 五个面各自有什么」。
>
> - 最近盘点：**2026-12-06**（完成五面能力深度对齐 Wave 1–5，当时协议 v4、60 条共享斜杠命令）。其后的数字变化：协议 v5（2026-12-10，`c3bd268a`）、`/swarm` 加入后 62 条共享斜杠命令（2026-12-20，`1fc01065`）。
> - 本轮成果：修复 9 项跨面回归与缺陷；对齐 OS Sandbox / Memory / Compaction / Worktree / Goal 预算可观测性与 Session/Project 生命周期；抽取 `app/goal/runner.py::GoalRunner` 打通 Headless `--goal` 与 ACP 单回合 `/goal`；补齐 `metrics` / `rewind` / `restore` 与 `commands[].args` Wire 面；ACP 深度补齐 `session/list|resume|fork`、slash/skills、`elicitation/create`、`diff` 块、回合 `usage`、全量回放、`mcpServers` 与 `sandbox` 选项；TUI 新增 `/review` Git Review 面板，REPL 新增 `/followup` / `/queue` / `/jobs logs` / subagent 实时流与审批前 diff 预览，Desktop 补接 `session.retry`、`runs`、`usage`、`tools`、`metrics`、`rewind`、`restore` 与参数补全。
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
| 共享斜杠命令（62 条）+ 参数提示 | ● | ● | ● | — | ● | `app/commands/registry.py` + `app/commands/slash_args.py`；RPC 暴露 `commands[].args`；ACP 过滤会话切换类命令 |
| `/skill:<name>` 与模板 | ● | ● | ● | — | ● | `app/commands/skill.py::build_skill_submission` |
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
| Automations 调度与运行 | ● | ◐ | ◐ | ● | — | `zenagent/app/automation/run.py` 强制遵守 `read_only` 门控与退出清理 |
| Bot 网关与控制面（`zen bot`） | ● 桌面托管 | — | — | — | — | 桌面端由 `InProcessBotHost` 挂在 RpcHost 里；终端用 `zen bot up/status/logs/approve`（`zenagent/cli/bot_cmd.py`） |
| Coding Swarm（`/swarm` 编队） | ● 右栏标签 | ● | ● | — | — | `zenagent/app/swarm_wiring.py::AppSwarmBridge`；RPC `swarm_*`；未激活时零工具零提示词 |
| Headless 管道与结构化错误 | — | — | — | ● | — | `zen -p -` 从 stdin 读 prompt；`--json` 启动前错误输出结构化 JSON |
| 内置 Terminal / 多项目驻留 / 文件树 | ● | — | — | — | — | 桌面端专属能力（by design） |

## RPC Op 清单（协议 v5）

- **Slot 级（`RpcServer`）**：`hello` · `prompt` · `cancel` · `status` · `shutdown` · `steer` · `follow_up` · `tools` · `models` · `commands`（含可选 `args`）· `transcript` · `subagent_transcript` · `model` · `mode` · `usage` · `approval` · `ask` · `session` · `command` · `fs_list` · `fs_read` · `fs_exists` · `fs_index` · `memory` · `git_worktrees` · `git_changes` · `git_diff` · `git_log` · `git_show` · `git_stage` · `git_unstage` · `git_discard` · `git_commit` · `secrets` · `skills` · `prefs` / `set_pref` · `limits` · `plugins` · `mcp` · `metrics` · `rewind` · `restore` · `project` · `providers` · `job_output` · `memory_set` / `memory_state` · `usage_stats` · `browser_watch` / `browser_unwatch` / `browser_takeover` / `browser_text` / `browser_key` / `browser_input` / `browser_dialog`
- **Host 级（`RpcHost`）**：`project` · `terminal` · `runs` · `automations` · `bot` · `ext`
- **Swarm 族**：`swarm_snapshot` · `swarm_post` · `swarm_member_transcript` · `swarm_action`（推 `swarm_*` 事件）

契约由 `desktop/src/rpc/types.ts::REQUEST_KINDS`、`scripts/gen_rpc_ts.py --check` 与 `tests/test_rpc_contract.py` / `tests/test_rpc_protocol.py` 联合锁定。

## 刻意保留的设计边界

- **ACP 不路由客户端 `fs/*` / `terminal/*`**：工具全部在 ZenAgent 本地进程内执行，确保 OS Sandbox 与 `PermissionGate` 安全策略始终由 Agent 独占控制。
- **ACP `mcpCapabilities`**：支持 `stdio` 与 Streamable `http`（`{"http": true, "sse": false}`），遇到旧版 `sse` 声明记警告跳过；仅在当前 session 生效，不修改全局 `mcp.json`。
- **Context Rewind 与 File Restore 分离**：`rewind` / `/checkpoints` 仅管理模型上下文投影与分支；`restore` / `/restore` 仅管理 `SnapshotJournal` 磁盘文件快照。
