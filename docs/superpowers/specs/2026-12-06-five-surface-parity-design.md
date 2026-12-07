# 五面能力对齐总设计（RPC / CLI-TUI / REPL / Headless / ACP）

- **日期**：2026-12-06
- **基线版本**：v0.19.2（HEAD `ad84d11f`）
- **上次盘点基线**：v0.16.5（2026-12-01，`docs/frontend-matrix.md`）
- **状态**：Approved（用户审批通过，`/goal` 全自动按 Wave 1 → Wave 5 顺序推进）

---

## 1. Intent & Why

ZenAgent 有五个对外接入面——**RPC（Desktop GUI 后端）**、**CLI / TUI**、**REPL**、**Headless（`zen -p` 与自动化无头轮次）**、**ACP（Zed / Orca 编辑器面）**——底层均由 `zenagent/app/bootstrap.py::prepare()` 统一装配。

从 v0.16.5 到 v0.19.2，核心层陆续落地了 OS Execution Sandbox（Phase 1A）、Harness Convergence（Phase 1B：语义循环守卫、中段压缩、Goal 硬预算、Subagent Worktree 隔离）、Review-First Git 读写闭环（Phase 1C）、项目级 Memory Switch、Keyless Startup、Session Archive / Project Delete、以及 ACP `session/load` 与 `configOptions`。但由于各特性多先在单一前端（主要是 Desktop/RPC）落地，五个面之间出现了三类严重漂移：

1. **安全与功能回归**：如 `zen automations run` 只读任务在 CLI 无头路径被清零 `read_only` 获得写权限；TUI `/settings` 的 Memory 开关无响应；Desktop `keep_awake` 开关静默失效；RPC 契约测试被 `if kind in (...)` 绕过；REPL 漏接 keyless 启动且 `/model` 补全必败。
2. **新特性跨面断层**：OS Sandbox 全端缺少 `--sandbox` flag 且与 `--allow-outside` 脱节；Mid-run compaction 在五端运行中均静默不可见；ACP 未接入 55 个共享 slash 命令、`session/list` 与 `ask`；Session/Memory/Sandbox 在 TUI/REPL/CLI 参差不齐。
3. **历史结构性债未清**：`goal_chat.py` 仍强绑 `ChatController`（Headless 跑不了 goal）；`MetricsSession`、`app/rewind.py`、`app/slash_args.py`（RPC/ACP 侧）无暴露面；GUI 未接 `runs` 等 4 个现成 op；TUI 缺 Git Review；REPL 缺 `follow_up`/队列/subagent 流。

本设计将上述三类问题**全量纳入**，按依赖分层拆为 5 个可独立验收、合并的 Wave，一次性把五面拉齐到统一、可验证的契约基线。

---

## 2. Goals, Non-goals & Anti-goals

### Goals
1. **零留存已知漏洞与回归**：审计发现的 9 项实证缺陷全部修复并补齐回归/契约测试。
2. **共享能力由下而上对齐**：OS Sandbox、Memory Switch、Keyless Startup、Phase 1B 可观测性、Goal 多轮运行、Metrics/Rewind/SlashArgs、Session/Project 生命周期全部沉淀在 `tools/` / `agent/` / `app/` 层，再映射到适用的面。
3. **ACP 达到编辑器一等公民水平**：在保留本地工具执行安全边界的前提下，完整接入共享 slash 命令、会话发现/恢复/分叉、`ask`（`elicitation/create`）、diff 卡片、usage、`session/load` 完整回放、subagent 进度与 `mcpServers`。
4. **前端体验收口与文档可信**：Desktop GUI、TUI、REPL 各自补齐应有的交互闭环；`docs/frontend-matrix.md` 与 `docs/guide/acp.md` 与代码 100% 对齐。

### Non-goals（已确认的 3 条范围边界）
1. **ACP 不代理客户端 `fs/*` / `terminal/*`**：文件与命令工具继续在 ZenAgent 进程内执行，确保本地 OS Sandbox 与 `PermissionGate` 策略不被编辑器客户端绕过。（`mcpServers` 参数会纳入接入。）
2. **Headless 保持 one-shot 非交互契约**：不给 `zen -p` 增加交互式审批、`steer`/`follow_up` 或 slash 命令；`zen -p --goal` 走非交互多轮 verifier 闭环。
3. **Desktop GUI 不做视觉重构**：仅接入 4 个已就绪未接 op、Wave 3 新 wire 面，以及修复审计发现的前端小 Bug（`keep_awake`、`bwrap` 字符串、事件类型定义）。

### Anti-goals（即便技术能跑也视为失败）
- **任何面绕过 `bootstrap.prepare()` 另起装配路径**（严禁重演 TUI/automation 装配分叉）。
- **破坏既有机器契约**：破坏 `zen -p --json` 现有 7 个顶层字段兼容性，或破坏 RPC `PROTOCOL_VERSION = 4` 对现有 Desktop 客户端的后向兼容（新增字段/op 一律增量可选，不改现有字段名与语义；除修复明显漂移的未生效声明外）。
- **违反仓库架构门禁**：引入后端循环依赖、触发 `shape-gate` 超限、绕过 `test_rpc_contract.py` 检查，或破坏 `scripts/check-desktop.sh`。
- **破坏安全隔离**：`--allow-outside` 透传进 OS Sandbox 时绝不允许绕过 `_PROTECTED_HOME_DIRS` / `_PROTECTED_HOME_FILES` 凭据保护。

---

## 3. Constraints

1. **架构分层**：`zenagent/tools`（含 `sandbox.py`）禁止反向依赖 `zenagent/app` 或 `zenagent/cli`；`zenagent/agent` 禁止反向依赖 `zenagent/app`；`zenagent/app` 禁止依赖 `zenagent/cli`。所有修改必须通过 `python3 scripts/check_shape.py`（含零循环依赖检查）、`uv run ruff check .`、`uv run mypy zenagent`、`uv run python scripts/gen_rpc_ts.py --check`。
2. **RPC 协议注册与契约门禁**：所有 `RpcServer` / `RpcHost` 新增或变更的 kind/sub-op/shape 必须同步更新 `zenagent/cli/rpc/protocol/`、`desktop/src/rpc/types.ts`、`desktop/src/rpc/types-events.ts`（及 `wire.gen.ts` 若由生成器产出），并通过 `tests/test_rpc_contract.py` 与 `scripts/check-desktop.sh`。
3. **单 Wave 可独立合入**：每个 Wave 完成后主分支必须全绿（pytest + shape-gate + import_graph + desktop checks），且不依赖后续 Wave 才能正常工作。
4. **Python / TS 测试纪律**：每个修复的 Bug 必须先有复现它的失败测试（尤其是绕过内部 seam 的端到端/交互测试，例如 TUI `/settings` 走 `_activate`、automation headless 走真实 `bootstrap.prepare`）。

---

## 4. Approaches Considered

| 方案 | 组织方式 | 权衡 | 结论 |
|---|---|---|---|
| **方案 1（选定）** | **按依赖分层 + 主题内聚拆成 5 个独立 Wave**：Wave 1 止血与基线 → Wave 2 新特性与可观测拉齐 → Wave 3 跨面架构债与 Wire 层 → Wave 4 ACP 深度对齐 → Wave 5 前端体验闭环与文档 | 高危 P0 漏洞在 Wave 1 立即合入；底层事件/flag/runner/wire 先落稳再接前端，避免反复改同一批契约文件；每波体量可控、门禁风险低 | **采用** |
| 方案 2 | 按 5 个面各自单开一条线 | `--sandbox`、mid-run compaction 事件、Goal 解耦、`slash_args` 等共享底层改动被切碎，易来回返工和契约冲突 | 放弃 |
| 方案 3 | 单一大 Spec + 单一大分支串行做完 | 跨越 60+ Python/TS 文件，单次审查和回归风险极高，P0 安全修复被迫拖到最后 | 放弃 |

---

## 5. 五波全局架构蓝图与跨波依赖

```
Wave 1 (止血修 Bug + 契约修复 + --sandbox 共享 flag)
   │
   ├──► Wave 2 (Sandbox/Memory 控制面 + Mid-run Compaction 事件 + Worktree/Goal 可观测 + Session/Project 生命周期)
   │       │
   │       ├──► Wave 3 (Goal Runner 解耦 + Metrics/Rewind/SlashArgs App&RPC API + Headless Stdin)
   │       │       │
   │       │       ├──► Wave 4 (ACP 协议深度对齐：Slash/Skills、Session List/Resume/Fork、Ask/Elicitation、Diff/Usage、完整回放、Subagent、MCP)
   │       │       │
   │       │       └──► Wave 5 (GUI 补接 op + TUI Git Review + REPL 队列/流式/审批 Diff + 文档终审闭环)
```

每波均须在结束时同步更新 `docs/frontend-matrix.md` 中本波涉及的格子（不在最后一口气补）；Wave 5 做全表终审与 `docs/guide/acp.md` 全面刷新。

---

## 6. Wave 1 详细设计：止血修 Bug、契约修复与基线收口

Wave 1 的目标是**零新增复杂子系统**，集中清除 9 类实证缺陷，并打通 `--sandbox` 共享 flag 与 `assume_yes` / `allow_missing_key` 接线对称性。

### 6.1 修复 Headless Automation 只读权限绕过 & 启动失败清理（P0）
- **根因**：`zenagent/app/automation_run.py::run_headless` 构造 `RuntimeOptions(read_only=task.permission == "read-only", mode="auto")`，装配阶段 `runtime_assembly.py` 调用 `gate.set_mode("auto")`，触发 `PermissionGate.set_mode` 中 `if self.mode != "plan": self.read_only = False`，将只读任务清零为可写。
- **设计**：
  1. 在 `automation_run.py::run_headless` 中，根据 `task.permission` 决定 `mode`：`read_only = (task.permission == "read-only")`，当 `read_only=True` 时设 `mode="plan"`（否则 `mode="auto"`），并且与 `cli/rpc/automation_exec.py` 统一行为——`plan` 模式同时为模型注入只读提示段且 `gate.read_only` 恒为 `True`。同时在 `runtime_assembly.py` 保留防线：若 `options.read_only` 为 `True`，`set_mode` 后不得允许 `gate.read_only` 被装配逻辑静默抹掉（仅用户显式会话内 `/mode auto` 才解除）。
  2. **启动失败不留僵尸行**：将 `automation_run.py::run_headless` 中 `_prepare_headless(options)` 移到 `log.append(row)` / `TaskStore().update(...)` **之前**，或在 `try/except` 中若装配/会话启动前失败，立即把已落盘的 `RunRecord` 置为 `status="error"` 并释放锁（优先先装配校验再写 `running` 行，且沿用 `prepare_run_session` 的目录存在性校验）。同时在 `zenagent/cli/automationscmd.py::_run_now` 捕获 `(RunSetupError, RuntimeError, KeyError, ValueError, LookupError)` 打印友好错误到 stderr 并返回退出码 `1`，禁止裸抛 traceback。
  3. **验收测试**：新增测试走真实 `bootstrap.prepare`（仅注入 fake stream），验证 `task.permission == "read-only"` 时 `write_file`/`edit_file`/`bash`（写操作）全部被拒；验证缺 key 失败时不残留 `status="running"` 行且 `zen automations run` 返回退出码 `1` 无 traceback。

### 6.2 修复 TUI `/settings` Memory 开关无响应（P0）
- **根因**：`zenagent/cli/tui/screens/editors.py::SettingsPanel` 漏将 `"memory"` 加入 `_CHOICE_ROWS` 与 `_current_value()`。
- **设计**：
  1. 将 `"memory"` 加入 `SettingsPanel._CHOICE_ROWS`。
  2. 在 `SettingsPanel._current_value("memory")` 中返回当前项目的有效状态 token（与 `_options_for("memory")` 的 token 集合完全一致，如 `"on"` / `"off"` 或三态继承值——以 `_options_for("memory")` 现有定义为准）。
  3. 在 `tests/test_tui_settings_panel.py` 补齐通过 `_activate("memory")`（而非直接调 `_apply_choice`）驱动下拉菜单并选中切换的端到端测试。

### 6.3 修复 RPC / Desktop 坏功能与协议契约回归（P0 / P1）
1. **`keep_awake` pref 修复**：
   - 在 `zenagent/cli/rpc/ops_config.py` 将 `_BOOL_PREFS` 补为 `("goal_pause_on_session_switch", "keep_awake")`，且 `prefs` 响应返回 `keep_awake` 当前值（默认 `True`，与 `app/power.py::KeepAwake` 一致）。
   - 修改 `keep_awake` 后触发宿主 `PowerWatcher` 同步生效（若 `RpcHost` 持有 `power_watcher` 回调或每次检查 pref，确保即时生效）。
   - 检查 `desktop/src/ui/automations/AutomationsPage.tsx`：当 `set_pref` 返回 `type === "error"` 帧时回滚 UI 状态并提示错误。
2. **`ops_runs.py::_runs_root` 属性修复**：
   - 将 `getattr(self, "_active", None)` 改为 `self.active`（兼容无 `active` 属性的测试桩：`getattr(self, "active", None)`），补测多项目切换后不传 `project` 时的 `runs.list` 返回当前前台项目账本。
3. **Keyless `/model` 命令恢复横幅**：
   - `ops_config.py::_command` 处理 `result.model` 时统一复用 `_switch_model(...)`，确保无论通过 `model` op 还是 `/model` 命令切到可用模型，都会清理 `missing_api_key` 与 `chat.last_error`。
4. **Desktop `bwrap` 名称匹配修复**：
   - `desktop/src/ui/pages/SettingsPage.tsx` 中将 `sandboxBackend === 'bubblewrap'` 修正为兼容 `'bwrap'`（以 `tools/sandbox.py::BubblewrapBackend.name == "bwrap"` 为单一事实来源）。
5. **RPC 契约门禁与协议注册表清理**：
   - 将 `zenagent/cli/rpc/server.py` 的 `if kind in ("prefs", "set_pref"):` 拆为显式 `elif kind == "prefs":` / `elif kind == "set_pref":`（或升级 `test_rpc_contract.py` 的 AST 扫描使其同时识别 `in (...)` 集合匹配，建议**两者都做**，从根本上杜绝今后绕过契约检查）。
   - 在 `desktop/src/rpc/types.ts::REQUEST_KINDS` 补齐 `'prefs'`、`'set_pref'`。
   - 在 `zenagent/cli/rpc/protocol/_chat.py` 补齐 `session.rename`、`session.pin` 声明及 `session.fork` 的 `opened: bool` 返回字段；修正 `protocol/_host.py::ResidentSlot` 字段名与 `host.py::resident`（`{key, root, session}`）一致；删除 `protocol/_views.py` L445-521 残留的 77 行死代码。
   - 对齐 `desktop/src/rpc/types-events.ts::AgentEventFrame` 中 `automation_changed` 的实际字段（`reason`, `task_id`, `run_id`, `status`）及 `approval_request` 的 `agentId`/`runId`/`workItemId`/`taskId` 字段，并在 `codec.py::serialize_event` 中透传 `started_at`/`first_token_at`/`turns`（若有值）。

### 6.4 修复 REPL 实证缺陷与 Keyless 收口（P1）
1. **Keyless Startup**：`zenagent/cli/repl.py` 调用 `prepare(...)` 时传入 `allow_missing_key=True`，启动后若 `runtime.missing_api_key` 非空，打印醒目提示告知可用 `/model <provider/id>` 切换已有 key 的模型或配置环境变量（不直接退出 1）。
2. **`/model` Tab 补全修复**：`repl.py` 构建 `extra_values["/model"]` 改为使用 `f"{candidate.provider}/{candidate.id}"`（与 TUI `completion.py::argument_matches` 和 `resolve_model_ref` 一致）。
3. **`/desktop` 运行中安全与命令异常兜底**：
   - 将 `"desktop"` 加入 `zenagent/app/command_policy.py::DEFERRED_COMMANDS`（使其在 `chat.busy` 时等待空闲再改 MCP/tool 状态）。
   - 在 `repl.py::dispatch_slash` 包裹异常捕获（捕获 `RuntimeError`/`ValueError`/`OSError` 等，打印错误信息到输出而不崩溃退出 REPL），并清理 `repl.py` 内 3 个未使用的死局部函数（`set_mode`、`refresh_mcp`、`reload_runtime`）。
4. **`render_command_result` 遗漏项补齐**：补全 `secrets-manager` 对 `result.target` 的高亮/过滤处理；对 `usage-dashboard` / `mcp-add` / `search-settings` / `display-reset` 给出明确的非静默处理（其中 `display-reset` 同步重置 `_EventPrinter._builder` 卡片字典）。

### 6.5 修复 ACP 协议内高优缺陷（P1）
1. **`session/load` 返回完整状态**：`zenagent/cli/acp/agent.py::_load_session` 返回 `{"modes": {"currentModeId": prepared.runtime.mode, "availableModes": _MODES}, "configOptions": session.config_options()}`（与 `session/new` 对齐，且保留既有 replay 顺序：先发 replay updates 再回 result）。
2. **`set_mode` 与 `set_config_option("mode")` 双向同步通知**：
   - `session/set_mode` 成功后同时发送 `current_mode_update` 与 `config_option_update`；
   - `session/set_config_option("mode", ...)` 成功后同时发送 `config_option_update` 与 `current_mode_update`。
3. **`loop_detected` 语义修正与 `retry_attempt` 提示**：
   - `mapper.py::stop_reason("loop_detected")` 不再映射为 `"refusal"`，改为 `"end_turn"`（ACP v1 标准 `stopReason` 仅含 `end_turn`/`max_tokens`/`max_turn_requests`/`refusal`/`cancelled`，`"refusal"` 专指内容安全拒答），并在 `AcpSession._flush_run_failure` 中同步处理 `termination == "loop_detected"`，把 `event.detail`（含 RunawayDetector 原因）作为一条可读 `agent_message_chunk` 发出，避免静默丢细节。
   - 在 `AcpSession` 订阅 `retry_attempt` 事件，发出简短状态提示（经 `agent_thought_chunk` 或通知，不污染正文输出，具体格式由 builder 选定并在测试锁定）。

### 6.6 OS Sandbox 基线对齐：`--sandbox` 共享 Flag、`--allow-outside` 透传、`zen doctor`（P1）
1. **共享 `--sandbox` CLI Flag**：
   - 在 `zenagent/cli/flags.py::SHARED_FLAGS` 与 `add_runtime_flags` 新增 `--sandbox`（可选值 `auto | workspace-write | read-only | off`，默认 `None` 表示不覆盖）。
   - 在 `RuntimeOptions` 新增 `sandbox_mode: SandboxSetting | None = None`。
   - 优先级链路统一为：`--sandbox`（`RuntimeOptions.sandbox_mode`）> `ZENAGENT_SANDBOX` 环境变量 > `settings.json` `prefs.sandbox_mode` > 默认 `"auto"`。
   - 五个入口（TUI / REPL / Headless / `zen rpc` / `zen acp`）全部透传 `--sandbox` 至 `RuntimeOptions.sandbox_mode`，再由 `runtime_assembly` 传给 `base_tools` / `build_bash_tool` / `goal_verifier`（`tools/sandbox.py::resolve_active_policy` 接受 `setting: SandboxSetting | None = None` 与 `extra_writable: Iterable[Path] = ()`）。
   - `sandbox_status(override_setting=...)` 同步感知进程级 CLI 覆盖。
2. **`--allow-outside` 与 `[safety].allow_outside` 透传进 Sandbox**：
   - `runtime_assembly` 将最终生效的 `allow_outside` 路径集合作为 `extra_writable` 传给 `bash` 工具的 `resolve_active_policy`。
   - `tools/sandbox.py::default_policy` 在把 `extra_writable` 加入 `writable_roots` 前，**强制经过 `_is_forbidden_writable_root`** 校验（拒绝 `/`、`$HOME` 及任何覆盖 `_PROTECTED_HOME_DIRS` 的宽泛路径，确保不削弱凭据保护）。
   - `read-only` 沙箱模式下忽略 `extra_writable`（保持只读）。
3. **`zen doctor` 沙箱体检**：
   - `zenagent/cli/doctor.py::collect_checks` 新增 sandbox 检查项：展示当前 `sandbox_mode`、生效模式 `sandbox_effective`、检测到的 OS 后端（`seatbelt` / `bwrap` / 无）及 env/flag 覆盖来源；Linux 缺少 `bwrap` 时给 info/warn 提示安装方法。
4. **`--yes` 接线对称**：`cli/main.py` TUI 分支与 `cli/repl.py` 调用 `prepare(...)` 时显式透传 `assume_yes=assume_yes`（与 Headless/RPC/ACP 一致）。

### 6.7 修复 Headless 契约断层（P1 / P2）
1. **`--json` 覆盖所有 pre-run 失败**：
   - 在 `cli/main.py` 中，当 `json_output=True` 时，所有发生在 `agent.prompt()` 之前的失败（缺 key、未知/非法模型、坏 `config.toml`、无效 `--cwd`、缺失/非法 `--image`、模型不支持 vision、`SessionLeaseBusy`、`SandboxError` 等）均向 stdout 输出标准 7 字段 JSON 对象（`ok: false`, `text: ""`, `usage: {input:0, output:0, cache_read:0, cache_write:0, cost:0.0}`, `messages: 0`, `error: "<message>"`, `termination: "error"`, `detail: null`），退出码仍为 `1`。
   - 同时捕获 `ValueError`（配置校验失败），不再裸抛 traceback。
2. **Post-run compaction 阈值对齐**：`cli/main.py::run_headless` 调用 `maybe_auto_compact` 时传入 `threshold=runtime.limits.compact_threshold`。
3. **非交互拒绝提示恢复**：`PermissionBroker.before_tool_call` 在 `_confirm is None` 且处于非交互模式拒绝工具时，保留 `PermissionGate.check` 的 CLI flag 引导提示（`--yes` / `--allow-outside` / `--allow-destructive` / `--allow-protected`）。
4. **Headless `--lang` 生效**：`run_headless` 开头应用 `--lang`（若传入），使错误与警告文案遵循指定语言。

---

## 7. Wave 2 详细设计概要：新特性与可观测性五面拉齐

> Wave 1 合入后进入 Wave 2。若本波进入实施前需细化局部 UI 布局，再作微调；核心契约如下：

### 7.1 Sandbox & Memory 跨面控制面
- **TUI**：
  - `SettingsPanel` 新增 `"sandbox"` 行（选项 `auto` / `workspace-write` / `read-only` / `off`，写入 `prefs.sandbox_mode` 并热刷新状态；若存在 env/CLI 覆盖，note 清晰标示来源且说明优先级）。
  - `StatusBand` 增加可选 `sandbox` segment（受限或 `off` 时醒目提示）；`/memory` 面板标题栏展示 `memory_source`（`flag`/`pref`/`project`/`default`）并提供一键切换快捷键。
- **REPL**：
  - 新增共享 slash 命令 `/sandbox [status|auto|workspace-write|read-only|off]`（写入 `prefs.sandbox_mode`，受 env/CLI 覆盖时明确提示），同步加入 `app/slash_args.py::ARG_VALUES`；
  - 扩展共享 slash 命令 `/memory on|off`（调用 `memory_switch.set_project_enabled` + `runtime.reconcile()`），并更新 `render.py::_render_settings` 展示 `sandbox` 与 `memory` 实时状态。
- **Headless**：
  - `main.py::_PlainOutput` 对 `details.get("sandbox_denied")` 输出 `[bash: sandbox-denied]`（不再误报 `[bash: ok]`）；
  - `zen -p --json` 增量增加可选字段 `sandbox_denials: int`（默认 `0`），保持前 7 字段 100% 兼容。

### 7.2 Phase 1B 可观测性统一
- **Mid-run Compaction `AgentEvent`**：
  - 在 `zenagent/events.py` 新增 `compaction` 事件（携带 `reason: "auto_mid_run" | "manual"`, `dropped_messages: int`, `before_tokens: int`, `after_tokens: int`）。
  - `agent/loop.py::_maybe_compact_mid_run` 压缩成功后发出该事件（不依赖 `app` 层）。
  - 五端消费：RPC 经 `codec.py::serialize_event` 推送并在 Desktop transcript 显示分隔提示；TUI 实时插入 `DividerView`/`NoticeRow`；REPL 打印一行简洁压缩提示；ACP 投影为轻量状态通知；Headless plain 输出一行 stderr 提示（不污染 stdout）。
- **Subagent Worktree & Goal 硬预算展示**：
  - TUI `ToolCard` 与 `Sidebar` 在 `task` 结果含 `worktree_branch`/`worktree_path` 时明确展示分支名与改动文件数；REPL 在 `tool_execution_end` 若 `details` 含 `worktree_branch` 则追加独立一行展示分支与路径（不被 100 字首行截断吞掉）。
  - TUI `GoalHud` / `GoalPanel` 与 REPL `/goal status` 同时展示已用量与已配置的硬上限（当 `ZENAGENT_GOAL_MAX_*` 非空时）。
- **REPL 事件与刷新修复**：
  - `repl.py` 在 run 结束回调处立即刷出 notices / `last_error` / `status_line`（不再等到用户下次按回车）；`_EventPrinter` 增加 `retry_attempt` 实时提示。

### 7.3 Session & Project 生命周期对齐
- **TUI**：`SessionPicker` 新增 `a`（archive/unarchive）与切换已归档列表视图快捷键（调用 `SessionManager.set_archived`）；增加项目删除确认入口（调用 `app/projects.py::trash_project_sessions`）。
- **CLI**：`zen sessions` 新增 `archive <session>`、`unarchive <session>`、`delete <session> [--yes]`；新增 `zen projects delete <path> [--yes]`（或 `zen sessions delete-project`——具体子命令命名在 Wave 2 计划阶段最终拍板，默认推荐 `zen sessions archive/unarchive/delete` 与 `zen projects list/delete`）。
- **REPL**：`/sessions` 支持 `/sessions switch <id|index>`（或 `/resume <id>`）、`/sessions archive <id>`、`/sessions delete <id>`，告别“只列不切”。

---

## 8. Wave 3 详细设计概要：跨面架构债清零（核心 + Wire 层）

### 8.1 Goal 续跑从 `ChatController` 解耦（清 P1.5）
- **核心改动**：抽取 `zenagent/app/goal_runner.py::GoalRunner`（仅依赖 `RuntimeLike` / `agent` / `GoalController`，零 UI/Chat 依赖），封装单轮执行 → 记账 → Verifier 校验 → 硬预算判定 → 自动续跑循环，并对外提供可 await 的 `run_to_completion()` 接口供非交互（Headless）与单回合请求-响应宿主（ACP）直接驱动。
- **`ChatController` 复用 `GoalRunner`**（保持 TUI/REPL/GUI 交互行为不变，仍支持运行中暂停/插话）。
- **Headless 打通（`zen -p --goal`）**：
  - `cli/main.py` 为 headless 增加 `--goal` 与 `--goal-check <cmd>`。
  - **退出码与 `ok` 契约**：启用 `--goal` 时，仅当 `goal.status == "complete"` 返回 `ok: true` 与退出码 `0`；`budget_limited` / `blocked` / `paused` / `error` / `aborted` 均返回 `ok: false` 与退出码 `1`。`--json` 增量附带可选 `goal` 摘要对象（`status`, `turns_used`, `tokens_used`, `wall_seconds`, `reason`）。
  - **默认安全预算护栏**：headless `--goal` 未设置 `ZENAGENT_GOAL_MAX_TURNS` 时默认应用 `max_turns = 20` 防止无人值守无限烧 token；显式设置 `ZENAGENT_GOAL_MAX_TURNS`（含 `0` 表示解除上限）时以环境变量为准。`ZENAGENT_GOAL_MAX_TOKENS` / `ZENAGENT_GOAL_MAX_WALL_S` 照常生效。
  - **`--resume <id> --goal` 行为与安全边界**：支持不带 `-p` 直接续跑已加载会话的 active goal；若同时传入 `-p "<text>"` 则以新目标覆盖启动。加载历史会话中持久化的 shell `check` 命令时，**保持现有安全默认**（不自动执行历史 JSONL 里的 shell 命令，停在 `paused`；仅当用户显式传 `--goal-check` 或 `--yes` 时放行执行）。
- **ACP 准备**：`AcpSession` 不调用会自动在无 prompt 时起跑的 `on_frontend_ready()`，改为在 Wave 4 经 `GoalRunner.run_to_completion()` 在活跃 `session/prompt` 内同步驱动。

### 8.2 P0 历史硬缺口补齐（App API + RPC Wire Op）
1. **Metrics 查询面（默认采集与项目级落盘）**：
   - `runtime_assembly` 默认始终挂载内存 `MetricsSession`（供实时查询），并默认落盘至 `~/.zenagent/projects/<key>/metrics.jsonl`（与 `runs.jsonl` 同目录布局）；显式传 `--metrics PATH` 时覆盖输出路径。
   - 在 `zenagent/app/metrics.py` 提供只读查询 API（读取当前内存快照 + 项目 `metrics.jsonl` 历史汇总）。
   - 新增 RPC op `metrics`（`op: "current" | "history"`）及共享 slash 命令 `/metrics`（TUI/REPL 可查）。
2. **Checkpoint / Rewind 与文件 Restore 分离暴露**：
   - **上下文 Rewind（`zenagent/app/rewind.py`）**：保持现有单槽位上下文投影与 `records.BRANCH` 语义，补充只读查询与取消 API（`status()`, `list_branches()`, `clear_checkpoint()`）；暴露 RPC op `rewind`（`op: "status" | "branches" | "clear"`）及共享 slash 命令 `/checkpoints`。
   - **文件快照 Restore（`zenagent/app/journal.py` + `app/restore.py`）**：将现有按 run 恢复磁盘文件快照的能力暴露为独立 RPC op `restore`（`op: "list" | "apply"`，与 TUI/REPL 既有 `/restore` 语义完全一致），不与模型侧 `rewind` 混用。
3. **Slash Args 补全词表扩展与暴露**：
   - 扩充 `zenagent/app/slash_args.py::ARG_VALUES`，补齐 `/sandbox`、`/memory`、`/desktop`、`/goal`、`/sessions`、`/pin`、`/shake`、`/jobs`、`/export`、`/search` 等高频命令参数值（支持静态列表 + 动态 provider 钩子如模型/会话）。
   - 在 RPC `commands` 响应中为每条命令增量附加可选 `args?: list[str]`（后向兼容旧客户端）。

### 8.3 Headless Stdin 管道支持
- 当用户传入 `-p -` 或**未传 `-p` 但 stdin 非 TTY 且带 `--json` / 显式管道标志（或 `zen -p ""` 与 stdin 非空）**时明确支持从 stdin 读取 prompt。
- **防破坏现有 REPL 非 TTY 行为**：注意现有契约中“无 `-p` 且非 TTY”会进入 line-based `repl()`（被自动化测试和脚本依赖）。因此 stdin 读取通过 **`-p -`（显式从 stdin 读整段 prompt）** 触发，零破坏现有非 TTY REPL 契约！

---

## 9. Wave 4 详细设计概要：ACP 协议深度对齐

在严格遵守「不路由客户端 `fs/*`/`terminal/*`，工具本地执行」边界下，补齐 ACP v1 全套高价值能力：

1. **共享 Slash 命令、Skills 与 Goal 的 ACP 单回合适配**：
   - `AcpSession` 在 `session/new` 与 `session/load` 后发送 `available_commands_update`，列出 `prepared.commands` 中适用于 ACP 的共享命令与 `/skill:<name>`。
   - **会话生命周期冲突过滤（架构裁决）**：会替换底层 session 文件或退出进程的命令（`/new`、`/clear`、`/fork`、`/quit`、`/exit`）以及纯本地 UI 屏命令（`/hotkeys`、`/theme` 等）从 `available_commands_update` 过滤；若用户手动输入会话切换类命令，返回可读提示引导使用 ACP 客户端会话操作（`/undo` 原地截断当前 session 文件不改变 `sessionId`，保留可用）。
   - `AcpSession.prompt()` 先识别行首 `/` 命令与 `/skill:<name>`：普通共享命令经 `CommandRegistry` 分发并把结果作为 `agent_message_chunk` 返回 `end_turn`；`/skill:<name>` 经 `build_skill_submission` 展开后提交 `chat.submit`。
   - **Goal 单回合驱动（架构裁决）**：在 ACP 中触发 `/goal <objective>` 或 `/goal resume` 时，该次 `session/prompt` 保持挂起，通过 Wave 3 的 `GoalRunner.run_to_completion()` 同步连续驱动多轮直至 goal 终态（期间 `session/cancel` 中止整个 goal 并返回 `cancelled`）；`session/load` 加载到 active goal 时**不**在无活跃 `session/prompt` 期间自动起跑，需由后续 prompt 或 `/goal resume` 触发。
2. **会话发现、恢复与分叉**：
   - 在 `AcpAgent` 实现 `session/list`（按 `cwd` 分页/列出项目会话元数据，复用 `SessionManager`）、`session/resume`（不重放历史直接续接，对应 `agentCapabilities.sessionCapabilities.resume`）、`session/fork`（复用 `SessionManager.fork`）；在 `initialize` 的 `agentCapabilities` 准确广告上述能力。
   - 更新 `zen acp --resume` 的 stderr 提示文案，明确引导通过 ACP `session/load` / `session/resume` 加载会话（不再说“not supported yet”）。
3. **`ask` 工具桥接 `elicitation/create`**：
   - 解析并保存 `initialize` 的 `clientCapabilities`；当客户端声明支持 `elicitation` 时，`AcpSession` 挂载 `runtime.ask_handler`，将 `ask` 请求映射为 `elicitation/create` 双向 JSON-RPC 请求并支持 `session/cancel` 打断：
     - 单选题映为 `enum` 字段，自由文本补充映为可选 `<id>_custom` 字符串字段；
     - 多选题（`multi: true`）按 Wave 4 开工前实测对齐的目标客户端（Zed / Orca）实际 schema 映为字符串数组或逗号分隔字符串；
     - 客户端不支持 `elicitation` 或遇到不兼容题型时优雅降级为既有 `_NO_UI_TEXT`。
4. **工具卡片 `diff` block、回合 `usage`、完整历史回放与 Subagent 进度**：
   - `edit_file` / `write_file` 的 `tool_call_update` 在存在结构化改动时附加 ACP `diff` content block（`path`, `oldText`, `newText`）。
   - `session/prompt` 返回体增量附带 `usage` 统计（按 ACP v1 字段规范，向后兼容）。
   - `replay_messages` 扩展为回放 `user_message_chunk`、`agent_message_chunk`、`agent_thought_chunk`、`tool_call`/`tool_call_update`（历史已完成态）与图片块。
   - `AcpSession` 订阅 `runtime.subagent_observer`，将子代理进展以嵌套 `tool_call_update` 进度文本实时推送给编辑器。
5. **`mcpServers` 参数协商与 Sandbox 状态暴露**：
   - **支持范围**：支持 `stdio` 与 Streamable `http`，在 `initialize.agentCapabilities.mcpCapabilities` 声明 `{"http": true, "sse": false}`（不新增旧版 `SseTransport`，遇到 `sse` 声明记警告跳过）。
   - **信任与冲突策略**：默认信任 ACP 宿主传入的 `mcpServers`（受 `--no-mcp` 总开关限制）；仅挂载于当前 session 的 `runtime.mcp`，不污染全局配置，同名 server 以 session 参数覆盖全局配置，关闭 session 时自动清理。
   - `configOptions` 评估增加只读或可切换的 `sandbox` 选项（遵循 `ZENAGENT_SANDBOX` 与 `--sandbox` 覆盖规则，与 TUI/RPC 一致）。

---

## 10. Wave 5 详细设计概要：前端深度体验对齐 + 文档闭环

### 10.1 Desktop GUI 补接既有与新增 RPC Op
- **Runs 历史账本视图**：接入 host 级 `runs`（`list`/`get`）op，呈现项目全部 run（含手动对话、automation、subagent），不再仅限 automations 面板子集。
- **补接 3 个既有 slot op**：
  - 重试按钮改走 `session.retry` op（取代硬编码 `command: "retry"`）；
  - 用量详情弹窗/区接入 `usage` op；
  - 工具权限/清单面板接入 `tools` op。
- **接入 Wave 3 新增 wire 面**：命令栏参数补全消费 `commands` 返回的 `args`（告别硬编码）；接入 `metrics` 只读汇总、`rewind` 分支状态只读视图与 `restore` 文件快照回滚确认入口。

### 10.2 TUI 接入 Git Review 面板（Phase 1C）
- 复用 `zenagent/app/git_review.py`（纯异步/线程封装，零重复 git 逻辑），在 TUI 新增 `/review`（或 `/git`）交互屏：
  - 查看工作区变更列表（staged / unstaged / untracked）与着色 unified diff；
  - 支持单文件 `stage` / `unstage` / `discard`（带二次确认）与 `commit`（填写 commit message）；
  - 支持查看近期 `log` 与单次 commit `show`。
- 遵守 `shape-gate`：将新屏放在独立模块 `zenagent/cli/tui/screens/git_review.py`，不把逻辑堆进 `app.py`。

### 10.3 REPL 深度体验补齐
- **`follow_up` 通道与 Pending 队列管理**：
  - 增加清晰的行式命令/前缀操控运行中队列：如 `/followup <text>`（或 `/q <text>`）走 `chat.follow_up`，`/queue` 查看队列，`/queue promote <idx>`、`/queue drop <idx>`、`/queue clear`、`/queue interrupt <idx>`（复用 `ChatController` 既有方法）。
- **Subagent 实时事件流**：订阅 `runtime.subagent_observer`，在终端简洁输出子代理启动/阶段进展/完成摘要（不破坏主输出流），并支持 `/jobs logs <id>` 查看子代理转录。
- **审批前 Diff 预览**：`confirm_via_stdin` 对 `write_file` / `edit_file` 审批复用 `app`/共享 diff 生成器（与 TUI `preview_diff` 同源抽取，避免两处重复实现），在 `y/a/n` 提示前打印截断版着色 unified diff。

### 10.4 文档与测试终审闭环
- 全面刷新 `docs/frontend-matrix.md`（升级为规范 5 列矩阵：`RPC/GUI`、`CLI/TUI`、`REPL`、`Headless`、`ACP`，更新全部能力行与符号证据，清理已消化缺口）。
- 全面刷新 `docs/guide/acp.md`（同步 `session/load`、`configOptions`、slash 命令、session 列表/恢复/分叉、`elicitation`、`mcpServers` 与客户端能力说明）。
- 全套门禁验收：全量 `pytest`、`python scripts/import_graph.py`、`python scripts/shape_gate.py`、`bash scripts/check-desktop.sh`。

---

## 11. What's Left to the Builder

每个 Wave 进入 `writing-plans` 后，以下内部实现细节由 builder 自行合理裁决，无需反复回问：
- 新增辅助模块的文件切分方式（前提：满足 `import_graph` 零循环与 `shape-gate` 阈值）。
- TUI / REPL 提示文案的具体措辞与 i18n key 命名（需同步维护中/英双语 locale 文件）。
- 内部测试桩（fake stream / fake transport / tmp_path）的组织方式（前提：关键缺陷必须有覆盖真实路径的端到端回归测试）。
- Wave 4 中 `retry_attempt` / `compaction` / `subagent` 进度在 ACP `session/update` 里的文本排版细节（前提：不破坏 `agent_message_chunk` 正文连续性，且经 `test_acp*` 锁定）。
- Wave 5 中 Desktop GUI 的 `runs`/`metrics`/`rewind` 具体页面挂载位置（遵循现有 Lumen token 与组件库风格，不做视觉重构）。
