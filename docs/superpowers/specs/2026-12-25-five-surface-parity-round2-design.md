# 五面能力对齐 Round 2 总设计（RPC / CLI-TUI / REPL / Headless / ACP）

- **日期**：2026-12-25
- **基线版本**：v0.22.5（HEAD `6ce45a6e`）
- **上次全面对齐基线**：v0.19.2（2026-12-06，[2026-12-06-five-surface-parity-design.md](2026-12-06-five-surface-parity-design.md)）
- **状态**：Approved（用户已审批，按 Wave 1 → Wave 3 顺序实施）

---

## 1. Intent & Why

自 2026-12-06 完成首轮五面功能对齐（Wave 1–5）以来，ZenAgent 在三周内演进至 `v0.22.5`：RPC 协议升级至 v5（`REQUEST_KINDS` 66 项）、共享斜杠命令增至 62 条、CLI 顶层子命令增至 10 个，并陆续落地了 Built-in Browser、Desktop Chart Tool、Core Usage Ledger（`JsonlUsageLedger`）、Background Job Wakeup、Custom Providers & 热重载、Bot 工作台、Coding Swarm（`/swarm`）、Provider Router、SSH 主机管理与专用工具、MCP 项目级作用域与开关等重要特性。

因为多数新特性优先在 Desktop / RPC 侧验证落地，五个面（**RPC/GUI**、**CLI/TUI**、**REPL**、**Headless**、**ACP**）再次出现两类漂移：

1. **可控的跨面能力断层**：
   - **MCP 项目级开关与作用域**：底层 `zenagent/mcp/config.py` 已完整支持 `load_mcp_layers` / `set_project_enabled` / `move_mcp_server`，但目前仅 RPC `ops_skills.py` 接入；CLI `zen mcp`（`zenagent/cli/mcpcmd.py`）和共享 `/mcp` 命令仍不支持项目级 server 启停与作用域切换。
   - **Usage 统计双口径**：新 `JsonlUsageLedger`（`~/.zenagent/usage/YYYY-MM.jsonl`，支持 `backfill_if_needed` + `summarize(days=...)`）仅接了 `RpcHost` 的 `usage_stats`；CLI `zen usage`（`zenagent/cli/usagecmd.py`）、TUI `/usage` 与 REPL 仍停在旧的 session 文件扫描统计。
   - **SSH 会话内入口缺失**：`ssh_exec`/`ssh_transfer` 工具五面共享，但主机查看与连通性测试仅在 Desktop（`ops_ssh.py`）和 CLI `zen ssh`（`cli/sshcmd.py`），TUI / REPL / ACP 缺少会话内 `/ssh` 入口。
   - **Provider Router TUI 入口不全**：共享命令 `/router` 已跨面通畅，但 TUI `/settings`（`cli/tui/screens/editors.py`）尚未暴露 Router 开关行。
   - **命令解析多套实现**：`templates` 与 `extension_commands` 未进入共享命令解析层——TUI（`app_parts/drafts.py`）与 REPL（`repl.py`）各自解析，RPC（`ops_config.py`）仅把名字传作 `reserved_names` 却不展开模板/不执行扩展命令，ACP（`acp/commands.py`）完全不识别两者。
2. **文档与边界事实源滞后**：
   - `docs/frontend-matrix.md` 仍停留在 2026-12-06，未记录上述 10+ 项新能力与 RPC Op 变化（如 `ssh`、`providers.router_get/router_save`）；
   - 部分刻意保留的跨面边界尚未在代码和测试中锁死（如 ACP 未过滤 `/swarm`、Headless 与 ACP 不触发 Background Job Wakeup）。

本设计以 **3 个可独立验证、独立合入的 Wave** 完成本轮五面对齐，并把 `docs/frontend-matrix.md` 同步为可信的单一事实源。

---

## 2. Goals, Non-goals & Anti-goals

### Goals
1. **文档与边界先锁盘**：刷新 `docs/frontend-matrix.md` 到 2026-12-25 真实基线；在代码与测试中显式锁定 ACP `/swarm` 过滤与 Headless/ACP 非唤醒边界。
2. **App / CLI 共享控制面补齐**：将 MCP 项目级开关、Usage Ledger 统计、会话内 `/ssh` 只读/测试、TUI `/settings` Router 开关全部通过 `zenagent/app/` 与 `zenagent/cli/` 共享路径拉齐。
3. **命令解析唯一入口**：抽取共享 slash 解析与分发入口，将共享命令、`/skill:<name>`、prompt `templates`、`extension_commands` 收口到同一套优先级与语义，供 TUI / REPL / RPC / ACP 四端统一复用。

### Non-goals（已与用户确认的刻意边界）
1. **Custom Providers CRUD 不在 TUI / REPL 复刻**：增删改自定义 Provider 保持“Desktop 表单 + `config.toml`”；TUI / REPL 仅保留查看、选模型、配置 API Key 与 `/reload`。
2. **Coding Swarm 不在终端/编辑器复刻多栏看板**：TUI / REPL 保持现有 `/swarm` 文本命令与简洁状态输出；**ACP 显式过滤 `/swarm`**（避免无消息板盲跑）。
3. **Background Job Wakeup 不扩展到 Headless 与 ACP**：明确界定为交互式会话前端能力（TUI / REPL / RPC）；Headless（one-shot / `--goal`）与 ACP 不做后台异步唤醒。
4. **Desktop 专属能力维持原边界**：`render_chart` 双门控（仅 `zen rpc --desktop-charts`）、Built-in Browser 实时推流与接管（`browser_*` 7 op）、Bot 工作台、Context Panel、Unified Pending Card 与 Lumen II 视觉/动效维持桌面专属。
5. **Relay Remote Nodes 不纳入本轮**：仅存在设计文档，代码尚未落地。

### Anti-goals（即便技术能跑也视为失败）
- **绕过分层规则**：`app/` 禁止 import `cli/`、`textual`、`rich`、`prompt_toolkit`；`mcp/`、`ssh/`、`usage_ledger` 禁止反向依赖 `app/` 或 `cli/`。
- **破坏既有机器/线协议契约**：`zen usage --json` 既有 JSON 字段不得破坏性删除；RPC `PROTOCOL_VERSION = 5` 保持完全后向兼容（新增字段增量可选，所有契约同步 `desktop/src/rpc/types.ts`、`gen_rpc_ts.py --check` 与 `tests/test_rpc_contract.py`）。
- **破坏现有仓库门禁**：新增模块必须 100% 通过 `uv run mypy zenagent`（严禁往 `pyproject.toml` `ignore_errors` 加新条目）、`python3 scripts/check_shape.py`、`python3 scripts/import_graph.py --runtime`（0 环）、`bash scripts/check.sh` 与 `bash scripts/check-desktop.sh`。
- **破坏非交互或安全边界**：`/ssh` 不得在命令输出中回显私钥/凭据内容；MCP 项目级开关不得绕过 `untrusted_project_servers` 信任门槛。

---

## 3. Constraints

1. **严格分层**：`cli/ -> bot/ -> app/ -> tools/ -> agent/ -> providers/ -> types.py / events.py`，`mcp/` 只依赖 `agent.protocol`。
2. **单 Wave 独立可合入**：每个 Wave 完成后必须全绿通过 `bash scripts/check.sh`（涉及 `desktop/` 或 RPC 协议时加跑 `bash scripts/check-desktop.sh`），且同步更新 `docs/frontend-matrix.md` 中本波涉及的行。
3. **i18n 键对称**：任何新增的 TUI / 命令文案键必须同步添加到 `zenagent/i18n/en.py` 与 `zenagent/i18n/zh.py`（通过 `tests/test_i18n.py`）。
4. **Shape Gate 预算控制**：新增命令实现一律放独立子模块（如 `zenagent/app/commands/mcp.py`、`zenagent/app/commands/ssh.py`、`zenagent/app/commands/dispatch.py`），避免把逻辑塞进已有超大文件（`registry.py`、`repl.py`、`tui/app.py`）。
5. **全离线测试**：新增测试严禁真实网络/真实 SSH 连接，全部使用 tmp 目录、monkeypatch 与 fake runner/stream。

---

## 4. Approaches Considered

| 方案 | 组织方式 | 权衡 | 结论 |
|---|---|---|---|
| **方案 A（选定）** | **按依赖与风险拆为 3 个独立 Wave**：Wave 1 基线刷新与边界锁盘 → Wave 2 App/CLI 共享控制面补齐（MCP / Usage / SSH / Router） → Wave 3 命令解析唯一入口收口（Templates & Extension Commands） | 低风险的 4 项功能补齐不会被高风险的跨四端命令解析重构阻塞；每波体量清晰、独立过门禁；延续 2026-12-06 成功的分波模式 | **采用** |
| 方案 B | 按前端面拆分（CLI/TUI → REPL → RPC/ACP） | 本轮 4 项能力与命令解析均属于“底层 `app/` 改一次、多面共享”的垂直链路，按面切会反复修改 `registry.py` 与测试 | 放弃 |
| 方案 C | 单分支一次性做完所有 6 项 | 跨越 8+ 子包，单次 diff 过大，命令解析回归会卡住全部合入并放大 `shape-gate` / `mypy` 排查成本 | 放弃 |

---

## 5. 三波全局架构蓝图

```
Wave 1 (基线与边界锁盘)
  ├─ 刷新 docs/frontend-matrix.md 到 v0.22.5 真实状态
  ├─ ACP 显式过滤 /swarm（acp/commands.py）
  └─ 锁定 Headless / ACP 非后台唤醒边界测试
        │
        ▼
Wave 2 (App / CLI 共享控制面补齐 — 4 项可并行开发)
  ├─ 2.1 MCP 项目级开关与作用域（app/commands/mcp.py + cli/mcpcmd.py）
  ├─ 2.2 Usage Ledger 统计统一（cli/usagecmd.py + TUI /usage + REPL）
  ├─ 2.3 会话内 /ssh 只读与测试命令（app/commands/ssh.py）
  └─ 2.4 TUI /settings 补齐 Provider Router 行 + 契约核对
        │
        ▼
Wave 3 (命令解析唯一入口收口)
  ├─ 抽取 app/commands/dispatch.py（统一 /skill:、Registry、Templates、Extension Commands）
  ├─ TUI / REPL / RPC / ACP 四端接入唯一解析入口
  └─ 清理重复解析代码与 REPL 抢先拦截分叉 + 终审 docs/frontend-matrix.md
```

---

## 6. Wave 1 详细设计：基线刷新与边界锁盘

### 6.1 刷新 `docs/frontend-matrix.md` 到 2026-12-25 基线
- 将盘点日期更新为 `2026-12-25`（基线 `v0.22.5`，协议 `v5`，`62` 条共享斜杠命令，`66` 个 RPC `REQUEST_KINDS`）。
- 能力矩阵补齐以下新行（如实标注当前现状，待 Wave 2/3 落地后逐行升级）：
  - MCP 项目级作用域与开关
  - SSH 专用工具与主机管理
  - Model Provider 自定义与热重载
  - Provider Router（fast / balanced / strong）
  - Core Usage Ledger（`JsonlUsageLedger` / `usage_stats`）
  - Background Job Wakeup
  - Built-in Browser（MCP 工具 vs 桌面实时接管）
  - Desktop Chart Tool（`render_chart`）
  - Subagent v2 架构与 Profile
- 补全底部 RPC Op 清单：补上 `ssh`，注明 `providers` 下挂 `router_get` / `router_save`，确保与 `desktop/src/rpc/types.ts::REQUEST_KINDS` 100% 一致。
- 在「刻意保留的设计边界」中正式写明本轮确认的 4 条边界（Custom Providers CRUD、Swarm 看板与 ACP 过滤、Wakeup 仅限交互前端、Desktop 专属能力）。

### 6.2 ACP 显式过滤 `/swarm`
- 在 `zenagent/cli/acp/commands.py` 中新增/归类 `"swarm"` 到 `_FILTERED_COMMANDS`（放入 `LOCAL_UI_COMMANDS` 或单独的 `UNSUPPORTED_ACP_COMMANDS = frozenset({"swarm"})` 并入 `_FILTERED_COMMANDS`）。
- 行为契约：
  - `available_commands()` 不向编辑器广告 `/swarm`；
  - 若用户在编辑器手动输入 `/swarm ...`，`handle_slash_prompt()` 拦截并返回一条可读的 `agent_message_chunk` 说明 `/swarm` 需要本地编队面板，建议在 Desktop / TUI / REPL 中使用，随后返回 `stopReason: "end_turn"`（不触发后台建队、不透传给 LLM）。
- **验收测试**：在 `tests/test_wave4_acp_parity.py`（或新建 `tests/test_acp_round2_boundaries.py`）验证 `available_commands` 不含 `swarm`，且手动发送 `/swarm status` / `/swarm do x` 返回友好提示而非启动 swarm 或转发模型。

### 6.3 锁定 Background Job Wakeup 的 Headless / ACP 边界
- **Headless 边界**：`zenagent/app/runtime/bootstrap.py::prepare(..., views=False)` 返回 `chat=None`，Headless（`zen -p`）保持 one-shot 语义，不启动 `ChatController` 的后台完成自动唤醒循环。
- **ACP 边界（实证修复）**：经代码核查，`zenagent/cli/acp/session.py` 使用 `prepare(..., views=True)` 创建 `ChatController`，而 `ChatController.__init__` 目前无条件调用 `_subscribe_wake_hooks(self)`（`zenagent/app/chat.py`），导致 ACP 在空闲态收到后台作业完成时会触发无主 `_wake_run`。
  - **裁决（架构默认）**：为 `ChatController` 与 `bootstrap.prepare()` 新增参数 `background_wakeup: bool = True`；`zenagent/cli/acp/agent.py` 装配 ACP 会话时显式传入 `background_wakeup=False`，**仅跳过空闲态无主唤醒订阅（`_subscribe_wake_hooks`）**，保留活跃 `session/prompt` 回合尾部对本回合已完成后台作业的消化语义（不破坏单次 prompt 内使用后台工具的正常流程）。
- **验收测试**：新增回归测试显式断言：
  1. `prepare(..., views=False)` 下后台任务完成不会触发额外 LLM 回合；
  2. `AcpSession` 在空闲态收到后台作业完成通知不会主动发起无主 LLM 回合。

---

## 7. Wave 2 详细设计：App / CLI 共享控制面补齐

### 7.1 MCP 项目级开关与作用域对齐
**底层单一事实源**：完全复用 `zenagent/mcp/config.py` 现有 API（`load_mcp_layers`, `load_project_disabled`, `set_project_enabled`, `move_mcp_server`, `trust_project_server`, `untrusted_project_servers`）与 `zenagent/mcp/builtin.py`（`BUILTIN_SERVERS`, `builtin_row`, `set_builtin_enabled`）。

1. **共享 `/mcp` 命令抽取至 `zenagent/app/commands/mcp.py`**（由 `registry.py` 委托调用，保持 `registry.py` 精简）：
   - `/mcp`（无参）：展示当前项目可见的全部 MCP server（分组或带标签标注 `global` / `project` / `builtin`）、当前启用状态（`enabled` / `disabled (project)` / `untrusted`）及连接状态；若非 streaming 则保留既有 `refresh_mcp()` 逻辑。
   - `/mcp add` / `/mcp wizard`：保持既有 `screen="mcp-add"` 行为。
   - `/mcp enable <name>` / `/mcp disable <name>`：
     - 若 `<name>` 在 `BUILTIN_SERVERS` 中，调用 `set_builtin_enabled(name, enabled)`；
     - 否则校验 `<name>` 存在于 `load_mcp_layers(cwd)`（含 global 或 project 层），调用 `set_project_enabled(name, enabled, cwd=cwd)`；未知名称返回明确错误提示。
     - 若当前非 streaming，自动调用 `await runtime.refresh_mcp()` 立即生效；若正在 streaming，写入配置并提示将在当前轮次结束后/下次 `/mcp` 时生效。
   - `/mcp scope <name> global|project`：校验 server 存在且目标层合法，调用 `move_mcp_server(name, target_layer, cwd=cwd)`，非 streaming 时 `refresh_mcp()`。
   - `/mcp trust <name>`：调用 `trust_project_server(name, cwd=cwd)`（**安全约束**：仅信任当前 cwd 下的未信任项目 server，不绕过 `untrusted_project_servers` 校验），非 streaming 时 `refresh_mcp()`。
   - `/mcp retry`：显式调用 `await runtime.refresh_mcp()`（重连失败 server），返回最新状态。
   - 同步更新 `zenagent/app/commands/slash_args.py::ARG_VALUES["mcp"]`（加入 `enable`, `disable`, `scope`, `trust`, `retry`, `add`）。
2. **CLI `zen mcp`（`zenagent/cli/mcpcmd.py`）对齐**：
   - `zen mcp` / `zen mcp list`：列出 global 层、project 层（含 `untrusted` 与 `disabled` 标记）以及 builtin 层的全部 MCP server。
   - `zen mcp enable <name>` / `zen mcp disable <name>`：若 `<name>` 属于 `BUILTIN_SERVERS`，维持 `set_builtin_enabled`；否则在 `load_mcp_layers(Path.cwd())` 中查找并调用 `set_project_enabled(name, enabled, cwd=Path.cwd())`（未知名称返回退出码 `2` 并列出已知名称）。
   - `zen mcp scope <name> global|project`：调用 `move_mcp_server(name, target, cwd=Path.cwd())`，处理 `KeyError`/`ValueError` 并返回退出码 `2`。
   - 保留 `zen mcp trust <name>` 既有行为与退出码。

### 7.2 Usage Ledger 统计统一（CLI / TUI / REPL）
**底层单一事实源**：`zenagent/usage_ledger.py::JsonlUsageLedger`。

1. **账本窗口聚合扩展（保持现有 Desktop `usage_stats` 零变动）**：
   - 经代码核查，现有 `JsonlUsageLedger.summarize(days=N)` 的 `overview`/`models` 为全量历史聚合且不含 `cost`/`provider`；为保护 Desktop `usage_stats` 现有契约，**不修改 `summarize()` 语义**。
   - 在 `JsonlUsageLedger` 新增只读窗口聚合方法 `summarize_window(days: int | None = None, *, since_ms: int | None = None) -> dict`：严格按窗口过滤 `UsageRecord`（`days` 或 `since_ms`），聚合并返回 `calls`、token 分项、`cost_total` 以及按 `model`（含 `provider`、`calls`、tokens、`cost`）分组的明细（调用前自动执行 `backfill_if_needed()`）。
   - 在 `zenagent/usage.py` 中新增共享格式化辅助函数 `render_ledger_summary(stats: dict, *, days: int | None = None) -> str`，供 CLI / TUI / REPL 统一渲染人类可读报表（含费用列）。
2. **CLI `zen usage`（`zenagent/cli/usagecmd.py`）与既有契约兼容**：
   - 新增 `--days <N>` 参数（默认 `30`），在 `cli/main.py` 透传；保留 `--since <YYYY-MM-DD|7d>`（转为 `since_ms` 传给 `summarize_window`，非法格式仍返回退出码 `1`）。
   - **后向兼容裁决**：`zen usage --json` 与文本输出以 `JsonlUsageLedger.summarize_window(...)` 为 token/calls/cost 单一事实源，同时保留轻量 `sessions` 计数（统计匹配窗口的 session 文件数）与既有按模型名索引的 `models` dict 结构，确保既有 `tests/test_usage.py` 断言 100% 无破坏性回归。
3. **共享 `/usage` 命令与 TUI / REPL**：
   - 共享 `/usage [days]`：默认（无参取 30 天或指定天数如 `/usage 7`）在当前会话用量摘要之外，一并展示来自 `JsonlUsageLedger.summarize_window(days=days)` 的跨会话周期汇总（通过 `asyncio.to_thread` 执行，不阻塞事件循环）。
   - TUI `usage-dashboard` / `open_usage` 与 REPL `render_command_result("usage-dashboard")` 同步展示“当前会话 + 近期账本汇总”两段信息。

### 7.3 会话内 `/ssh` 只读与测试命令
**底层单一事实源**：`zenagent/ssh/store.py`（`load_ssh_store`, `get_ssh_host`）与 `zenagent/ssh/runner.py`（`test_ssh_host`）。

1. **独立模块 `zenagent/app/commands/ssh.py::run_ssh_command`**：
   - `/ssh` 或 `/ssh list`：列出已配置 SSH 主机（`alias`、`user@host:port`、`enabled` 状态、分组/说明；**绝不输出私钥内容或密码**），无主机时提示可用 `zen ssh add` 或 Desktop 设置添加。
   - `/ssh show <alias>`：展示该主机的非敏感配置详情（host、port、user、identity_file 路径、jump_host、timeout、enabled）。
   - `/ssh test <alias>`：调用 `await test_ssh_host(host)` 执行连通性测试并输出耗时与结果（成功/失败原因分类）。
   - 其他写操作（如 `/ssh add` / `/ssh remove`）返回明确引导：请使用终端 `zen ssh <subcmd>` 或 Desktop 设置管理主机配置。
2. **注册与补全**：
   - 在 `zenagent/app/commands/registry.py` 注册 `"ssh"` 命令（命令总数由 62 增至 63）；
   - 在 `zenagent/app/commands/slash_args.py` 注册 `ARG_VALUES["ssh"] = ("list", "show", "test")`；
   - TUI / REPL / RPC / ACP 自动继承 `/ssh`（ACP 下 `/ssh` 为纯只读/测试文本输出，无需过滤）。

### 7.4 TUI `/settings` 补齐 Provider Router 行 & 契约核对
1. **TUI `SettingsPanel`（`zenagent/cli/tui/screens/editors.py`）**：
   - 新增 `"router"` 行，加入 `_CHOICE_ROWS`，选项为 `on` / `off`（并在行副标题/note 中展示当前 `fast` / `balanced` / `strong` 目标摘要，复用 `RouterConfig`）；
   - 切换时复用 `zenagent/providers/config_store.py::upsert_router_config` 写入全局 `config.toml` 并调用 `reload_providers(runtime)` 立即生效（与 `/router on|off` 和 `ops_router.py` 行为 100% 一致）；
   - 若用户尚未配置任何 tier 目标而尝试开启 `on`，给出清晰提示引导使用 `/router` 或 Desktop 配置 tier。
   - 补齐 `tests/test_tui_settings_panel.py` 端到端测试（走 `_activate("router")`）。
2. **RPC Router 契约核对**：
   - 已核实 `ops_router.py` 经 `ops_providers.py` 挂载为 `providers` op 的 `router_get` / `router_save` 子 op，并已在 `protocol/_chat.py` 注册。在 Wave 2 中核对 `test_rpc_contract.py` 与 `docs/frontend-matrix.md` 对该子 op 的覆盖，确认无遗漏。

---

## 8. Wave 3 详细设计：命令解析唯一入口收口

### 8.1 现状问题
当前用户输入以 `/` 开头的文本时，四个交互面存在四套分叉实现：
- **TUI**（`zenagent/cli/tui/app_parts/drafts.py`）：先判 `/skill:`（传 `reserved_names={*templates, *extension_commands}`），再查 `templates`（展开提交），再查 `extension_commands`（调 `_run_extension_command`），最后查 `commands.dispatch`。
- **REPL**（`zenagent/cli/repl.py`）：在 `dispatch_slash` 与主循环两处分散判断 `template_by_name`、`extension_commands` 和 `commands.dispatch`。
- **RPC**（`zenagent/cli/rpc/ops_config.py`）：仅在 `prompt` 时传了 `reserved_names`，但 `command` op 直接调 `commands.dispatch`，**不识别 `templates` 也不执行 `extension_commands`**。
- **ACP**（`zenagent/cli/acp/commands.py`）：仅识别 `commands` 与 `/skill:`，**完全不识别 `templates` 与 `extension_commands`**。

### 8.2 共享唯一入口设计：`zenagent/app/commands/dispatch.py`
在 `zenagent/app/commands/` 新增纯 UI 无关的共享解析与执行模块 `dispatch.py`：

1. **数据结构**：
   ```python
   @dataclass(frozen=True)
   class SlashResolution:
       kind: Literal["none", "prompt", "command", "extension", "blocked"]
       prompt_text: str = ""                 # kind == "prompt"（普通文本、/skill: 展开、或 template 展开）
       command_name: str = ""                # kind in ("command", "extension", "blocked")
       argument: str = ""
       command_result: CommandResult | None = None
       extension_command: Any = None         # kind == "extension" 时返回解析到的 ExtensionCommand 对象
       message: str = ""                     # kind == "blocked" 或快捷提示
   ```
2. **确定解析优先级（四端严格一致，保留句中 `/skill:<name>` 契约）**：
   1. **句中或行首 `/skill:<name>` 展开（最先执行，不要求行首 `/`）**：调用 `build_skill_submission(...)`（传入 `reserved_names={*command_names, *templates, *extension_commands}` 防止误吞同名命令），命中则直接返回 `kind="prompt"` + 展开后的 `prompt_text`（保持 `tests/test_skill_commands.py` 既有句中嵌入契约并同步带给 RPC / ACP）。
   2. 若未命中 skill 且文本非 `/` 开头 → `kind="none"`（交由前端作为普通 prompt）。
   3. 解析行首首词 `name` 与余下 `argument`：
      - 若 `name` 在前端传入的 `blocked_names`（如 ACP 的 `_FILTERED_COMMANDS`）中 → `kind="blocked"`（携带友好原因，不再落入模型）。
      - 若 `name` 在共享 `CommandRegistry` 中 → 执行 `await commands.dispatch(name, argument)` 返回 `kind="command"` + `command_result`。
      - 若 `name` 在 `runtime.templates` 中 → 调用 `zenagent.templates.expand(tpl.body, argument)` 返回 `kind="prompt"` + 展开后的 `prompt_text`。
      - 若 `name` 在 `runtime.extension_commands` 中 → 由统一 helper `execute_extension_command(ext_cmd, argument, runtime)` 执行并返回 `kind="extension"` + 统一文本/错误结果（避免各前端重复写 `try/except` 与同步/异步适配）。
      - 均未命中 → `kind="none"`（未识别的 `/foo` 由前端按各自约定报错或透传，禁止静默丢弃）。

3. **四端接入与线协议契约（明确无歧义）**：
   - **TUI**（`app_parts/drafts.py` + `app_parts/commands.py`）：删去手写 `templates`/`extension_commands` 分支，直接调用 `resolve_slash_input(...)`；根据 `kind` 分发给 `chat.submit`、`_handle_command_result` 或扩展命令输出。
   - **REPL**（`repl.py`）：统一收口到 `resolve_slash_input(...)`，移除主循环与 `dispatch_slash` 之间的重复模板/扩展判断。
   - **RPC**（`ops_config.py` / `server.py` / `protocol/_chat.py`，遵循 `PROTOCOL_VERSION = 5` 后向兼容）：
     - **`prompt` op**：仅执行 **prompt 展开子集**（`/skill:` 句中/行首展开 + 行首 `template` 展开为 `prompt_text` 后继续正常提交）；**不**在 `prompt` op 中拦截内置斜杠命令或 `extension_commands`，确保 `prompt` 严格维持原有 `text`/`usage`/`termination` 线契约。
     - **`command` op**：走完整 `resolve_slash_input`——命中内置命令走原有返回；命中 `extension_commands` 执行并返回 `ok: True, message: ...`；命中 `template` 时与现有 `_skill_command` 保持一致，在服务端展开并经 `chat.submit` 提交、返回 `ok: True, submitted: True`（运行中忙则沿用现有排队/拒绝契约）；未知命令一律走 `errors.py::failure_frame` 返回带稳定 `code` 的错误帧。
     - **`commands` op**：增量包含当前可用的 `templates` 与 `extension_commands`，并为每条命令附加可选 `source: "builtin" | "template" | "extension"` 字段（同步更新 `protocol/_chat.py` 并运行 `uv run python scripts/gen_rpc_ts.py` 更新 `wire.gen.ts`）。
   - **ACP**（`acp/commands.py`）：`handle_slash_prompt` 改为委托 `resolve_slash_input(..., blocked_names=_FILTERED_COMMANDS)`，原生获得句中/行首 `/skill:`、行首 `templates` 展开与 `extension_commands` 执行能力，并在 `available_commands()` 中同步列出模板与扩展命令（排除被过滤名）。

4. **全量终审**：
   - 更新 `docs/frontend-matrix.md` 中 Wave 2 与 Wave 3 全部已升级的能力行，确保与代码、测试 100% 对齐。
   - 跑通全量门禁：`bash scripts/check.sh`、`bash scripts/check-desktop.sh`。

---

## 9. What's Left to the Builder

以下实现细节由 builder 在 `writing-plans` 与实施阶段自行裁决，无需再回问：
- `zenagent/app/commands/mcp.py`、`ssh.py`、`dispatch.py` 的内部私有辅助函数切分与格式化排版细节（前提：满足 `check_shape.py` 复杂度与类表面积预算，且通过 `mypy` 严格检查）。
- 新增 i18n key 的具体命名与中英文措辞（前提：`en.py` / `zh.py` 键完全对称，不超过字典条目上限）。
- `zen usage --json` 与旧测试的精确字段兼容策略（前提：所有既有 `tests/test_usage*.py` 无回归，且新 `--days` 与账本聚合有明确单测覆盖）。
- `execute_extension_command` 在 RPC / ACP 下对 extension command 仅输出文本 vs 触发 UI 副作用的降级文案细节（前提：永不崩溃、异常转为可读错误）。
- 测试文件的具体组织方式（合并到现有 `test_wave*` / `test_mcp*` / `test_ssh*` 还是新建 `test_parity_round2_*.py`）。
