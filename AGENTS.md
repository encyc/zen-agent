# AGENTS.md

ZenAgent（PyPI `zenagent-py`，包名 `zenagent`）是一个单运行时依赖（`httpx`）的纯 Python 编码 Agent 内核，驱动五个交互面（TUI、REPL、headless `-p/--json`、JSONL RPC、ACP）以及复用同一 `zen rpc` 运行时的 Tauri 桌面端（`desktop/`）。

> 这是参考手册：按当前改动查阅相关小节即可，不必在开工前逐条核对全部门禁。

---

## 目录速览

- `zenagent/`：Python 内核、工具、应用层、子代理/Swarm、Bot 网关、CLI/TUI/RPC/ACP 前端。
- `desktop/`：Tauri + React + TypeScript 桌面端（`src/` 前端、`src-tauri/` Rust 壳、`tests/` 单测、`e2e/` Playwright）。
- `tests/`：Python 单元与集成测试（全离线）。
- `evals/`：真实模型行为评测用例（`evals/cases/*.json`），不进主门禁。
- `scripts/`：CI 门禁、结构预算、RPC TS 代码生成、样式检查、发版校验等脚本。
- `docs/`：架构、契约、指南与开发文档。

---

## 常用命令与门禁

```bash
# 1. 初始化 / 同步 Python 环境（kernel + cli + bot + dev）
uv sync --extra cli --extra bot --dev

# 2. Python 唯一主门禁（与 CI 100% 一致，提交前必跑）
# 包含：uv sync -> ruff -> mypy ratchet -> check_shape -> gen_rpc_ts --check -> check_worktrees -> pytest
bash scripts/check.sh

# 3. 定向运行单个 Python 测试
uv run pytest tests/test_loop.py -q

# 4. Desktop 门禁（改 desktop/ 或 RPC 协议时必跑）
# 包含：7 项 style guards -> eslint (--max-warnings=0) -> unit tests -> tsc & vite build
bash scripts/check-desktop.sh
bash scripts/check-desktop.sh --with-e2e --with-rust

# 5. 打包与发版前本地验证（不联网、不上传）
bash scripts/release-check.sh

# 6. 行为评测（需真实 API Key 且花钱，按需运行）
./scripts/eval.sh --list
./scripts/eval.sh --model deepseek/deepseek-flash --filter <name>
```

工具链说明：
- 包声明 `requires-python = ">=3.11"`，仓库 `.python-version` 为 `3.15`（仅开发环境 pin）。代码必须兼容 Python 3.11+。
- 内核默认依赖只有 `httpx`。`textual` / `rich` / `prompt_toolkit` 仅属于 `[cli]` extra，`pyyaml` / `pydantic` / `lark-oapi` / `dingtalk-stream` / `aiohttp` 仅属于 `[bot]` extra，绝不可泄漏到内核默认导入路径。

---

## 架构分层与依赖铁律

由 `tests/test_layering.py` 强制守护，**只能自上而下 import，禁止反向**：

```text
cli/  ->  bot/  ->  app/  ->  tools/  ->  agent/  ->  providers/  ->  types.py / events.py
cli/  ->  app/                            (五个前端直接用 app，不经过 bot)
app/  ->  swarm/  ->  subagent/           (不占层，位于 agent/ 之上、与 tools/ 并列)
```

关键边界：
- **`app/` 必须 UI 无关**：禁止 import `zenagent.cli`、`argparse`、`textual`、`rich`、`prompt_toolkit`。
- **统一装配入口**：所有前端（REPL / headless / TUI / RPC / ACP）的装配统一走 `zenagent/app/runtime/bootstrap.py::prepare`，不要在前端各自复制装配逻辑。
- **工具协议唯一入口**：`AgentTool`、`ToolContext`、`ToolResultAgent` 只从 `zenagent/agent/protocol.py` 导入，禁止从 `agent/loop.py` 导入。
- **不占层包的隔离**：`zenagent/swarm/` 和 `zenagent/subagent/` 严禁 import `app/` 或 `cli/`；`zenagent/mcp/` 只依赖 `agent.protocol`，不依赖 `agent` 运行时。
- **扩展旁路接线**：MCP、skills、templates、extensions、RPC、ACP、export、telemetry 等均在 `agent/` 之上或旁路接线，不修改 `agent/loop.py` 核心循环。
- **运行时无环**：`python3 scripts/import_graph.py --runtime` 的模块级 import 图保持 0 环。
- **懒加载前端包**：`cli/tui`、`cli/rpc` 包级 re-export 采用 PEP 562 懒加载，import 叶子模块不得拉起整个前端或 `[cli]` 依赖。

---

## 核心不变量（Contracts）

修改内核、工具、会话或协议前，必须遵守 `docs/reference/contracts.md` 中的约定：

1. **`StreamFn` 永不抛异常**：provider 适配器的所有错误通过 `providers/registry.py::safe_stream()` 转为终局 `AssistantEvent(type="error", reason=...)`；仅透传 `asyncio.CancelledError`。
2. **取消是协议内状态**：使用 `AbortToken` 与 `Aborted(Exception)` 中断当前 LLM 请求，不要用 `asyncio.CancelledError` 充当业务取消信号。
3. **工具永远返回结果**：参数解析失败、schema 校验失败、权限门拒绝、超时或工具抛异常，均降级为 `ToolResultAgent(is_error=True)`（`zenagent/agent/tool_exec.py` 是唯一 `try/except` 边界）。`content` 发给模型，`details` 仅给 UI/日志。
4. **消息配对与顺序**：每个 `ToolCall.id` 必须有且仅有一个对应的 `ToolResultMessage`（即使 `stop_reason="length"` 截断也要合成错误结果），并行执行结果按请求顺序写回。
5. **`StopReason` 不被护栏篡改**：`max_turns` / `max_cost` 等策略性终止记录在 `AgentState.termination` / `Agent.termination`，不改写 assistant 消息的原始 `stop_reason`。
6. **会话文件只追加**：JSONL 会话文件只追加；压缩、`/undo`、`/fork` 等不可逆操作写新文件，保持旧文件字节不变。
7. **配置与密钥安全**：API Key 仅从环境变量读取（见 `zenagent/catalog.yaml` 的 `api_key_env`），不得内联到 `config.toml`，绝不写入 `doctor --report` / metrics / crash log。`[limits]` 与 `[subagent]` 只有唯一写路径 `zenagent/limits.py::write_managed`。
8. **RPC 线协议纪律**：`zen rpc` 的 `stdout` 只写一行一个 JSON 对象，日志全部走 `stderr`；未知请求或坏 JSON 返回 error，不崩溃退出。

---

## 常见门禁与易踩坑规则

- **架构形状预算（`scripts/check_shape.py` + `docs/architecture/budget.json`）**：
  - 四把尺子：① Python 类表面积（含本包内基类闭包，`public >= 40` / `attrs >= 40` / `wmc >= 250`——拆 mixin 无法绕过）；② Python 函数复杂度 `cx > 30`；③ TS 文件导出数 `> 25`（不含 `*.gen.ts`）；④ import SCC 循环依赖。
  - 预算表中的登记值**只许降、不许涨**，且余量不得超过 10。重构缩减指标后，运行 `python3 scripts/check_shape.py --update` 收紧基线；不要轻易新增超阈条目。
- **Mypy 棘轮（`pyproject.toml` `[tool.mypy.overrides]`）**：
  - 严禁向 `ignore_errors` 列表添加新模块。所有新增模块必须通过 `uv run mypy zenagent`；修改旧模块时尽量顺手清零类型错误并移除其条目。
- **RPC 线类型生成（单一事实源）**：
  - `zenagent/cli/rpc/protocol.py` 是 RPC 契约的唯一事实源。修改后必须运行 `uv run python scripts/gen_rpc_ts.py` 更新 `desktop/src/rpc/wire.gen.ts`（禁止手改 `.gen.ts`），并确认 `tests/test_rpc_contract.py` 通过。
- **Desktop 样式与 i18n 守卫**：
  - `desktop/` 的 CSS/TS 需通过全部 7 项 `lint:*` 脚本（`tokens`、`motion`、`elevation`、`radius`、`mix`、`refs`、`scales`）以及 `eslint --max-warnings=0`。
  - TUI（`zenagent/i18n/{en,zh}.py`）与 Desktop（`desktop/src/i18n/`）的文案目录需保持中英文键一致（由 `tests/test_i18n.py`、`desktop/tests/i18nKeys.test.ts` 守护）；文案目录按条目数计量（上限 800），不要往字典文件里塞逻辑代码。
- **版本锁定**：
  - `pyproject.toml`、`zenagent/__init__.py` 与 `desktop/` 清单（`package.json`、`tauri.conf.json`、`Cargo.*`）版本必须一致。改版本号后运行 `python3 scripts/sync-desktop-version.py`。
- **Pytest 协程警告视为错误**：
  - `pyproject.toml` 将 `coroutine was never awaited` 设为 error，测试中的 async helper 必须正确 `await`。
- **Worktree 卫生**：
  - `scripts/check_worktrees.py` 会在存在“已合并且干净”的残留 worktree 时让 `check.sh` 失败，可用 `python3 scripts/check_worktrees.py --apply` 清理。

---

## 测试与发版规范

- **单元测试全离线**：provider 测试用 `httpx.MockTransport` + SSE fixture 回放；agent 测试用 fake `StreamFn`。依赖 `conftest.py` 隔离 `~/.zenagent`，不读取开发者本机配置。
- **断言行为而非实现**：优先断言事件序列、输出内容与磁盘文件状态。
- **发版顺序（不可跳步）**：
  1. 本地跑通 `bash scripts/check.sh` 与 `bash scripts/release-check.sh`（如改桌面端则加跑 `bash scripts/check-desktop.sh`）。
  2. 先推送到 `main`，等待 GitHub Actions 全部矩阵（Ubuntu / macOS / Windows、Python 3.11–3.14、desktop、cold-start）**全绿**。
  3. 再打轻量 tag `vX.Y.Z` 并推送触发 PyPI 发布；发版提交仅包含版本号同步与 `CHANGELOG.md` 更新（`chore: release X.Y.Z`）。

---

## 参考文档

- [架构总览](docs/architecture.md)
- [核心契约速查](docs/reference/contracts.md)
- [开发与发版](docs/development.md)
- [测试策略](docs/testing.md)
- [Desktop 说明](desktop/README.md)
