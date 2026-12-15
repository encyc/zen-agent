# `zenagent/app/` 子包整理设计文档

- **日期**：2026-12-15
- **状态**：已实现（2026-12-15）
- **范围**：纯结构重构（零运行时行为变更）

## 1. 背景与动机

目前 `zenagent/app/` 目录下平铺了 **75 个 `.py` 文件（约 18,800 行，含刚合并进 `main` 的安全加固模块 `shell_parse.py`）**，外加一个仅剩 `__pycache__` 的空目录 `zenagent/app/swarm/` 残留。随着功能持续演进，在 `app/` 下定位模块、判断归属、新增文件时的浏览成本越来越高。

前一天 `zenagent/subagent/` 已提级为顶层子系统，本次整理**不以提级为目标**，而是将 `app/` 内天然成组的模块收拢为清晰的子包，降低日常导航成本，并顺手清理早期 `automations` 提级后遗留的 4 个 re-export 垫片文件。

> **为什么不顺带提级其他模块？**
> - `automations` 的核心逻辑已经位于顶层包 `zenagent/automations/`，`app/` 中仅剩依赖 `Runtime` 的执行与迁移胶水。
> - `goal` 强依赖 `app` 层的 `RuntimeLike`、`views`、`ChatController`，属于应用层编排，留在 `app/goal/` 最合理。

## 2. 目标、非目标与反目标

### 目标（Goals）
1. 在 `zenagent/app/` 下建立 **5 个内聚子包**：`commands/`、`goal/`、`automation/`、`runtime/`、`sessions/`。
2. 将 `zenagent/app/` 根目录的 `.py` 文件从 **75 个精简到 28 个**（含 `__init__.py`），保留高频独立模块与杂项。
3. 删除 4 个历史 re-export 垫片（`automation_due.py`、`automation_schedule.py`、`automation_store.py`、`file_lock.py`），将调用方改为直接 import `zenagent.automations.*`。
4. 清理空目录残留 `zenagent/app/swarm/`（本地仅含未跟踪的 `__pycache__`）。
5. 保持 `zenagent.app` 顶层懒加载门面（`zenagent/app/__init__.py` 原 14 个公开符号）100% 向后兼容，并将下游 App SDK 常用公开符号（`ZenAppSpec`、`AppCommandSpec`、`ExtRpcError`、`AgentProfile`、`CommandResult`、`prepare`）一并补入顶层懒加载门面；下游旧模块路径直接切换（不留过渡垫片），同步更新文档与 `examples/`。
6. 保持架构门禁全绿：0 个模块级循环依赖、`tests/test_layering.py` 扩展覆盖所有新子包、`scripts/check_shape.py` 与 `scripts/check_dist.py` 通过。

### 非目标（Non-Goals）
- 不将任何模块提级到 `zenagent/` 顶层。
- 不拆解 `Runtime`（68 attrs）或 `ChatController`（43 public methods）的内部逻辑与对象宽度（仍按 `docs/architecture/budget.json` 棘轮约束，留作独立工程）。
- 不修改任何业务行为、事件契约、RPC 协议或 CLI 交互。
- 不为被迁移的 `app` 内部模块保留永久性的 re-export 兼容壳（避免重演 `automation_*` 垫片堆积的问题）。

### 反目标（Anti-Goals）
- 在任何新建子包的 `__init__.py` 中引入 eager re-export，导致模块级循环依赖或拉起无关子系统。
- 遗漏字符串字面量形式的模块路径（如 `sys.modules.get(...)`、`monkeypatch.setattr("zenagent.app....")`、`scripts/check_dist.py`、`docs/architecture/budget.json`）。
- 破坏 `zenagent/app/__init__.py` 原有 14 个 `__all__` 导出符号或打破外部宿主通过 `from zenagent.app import Runtime, ...` 的用法。

## 3. 方案对比与选型

讨论中评估了三种方案：

| 方案 | 做法 | 优点 | 缺点 / 取舍 |
|---|---|---|---|
| **方案 A：核心集群子包化（已选定）** | 将 5 个内聚集群收进 `commands/`、`goal/`、`automation/`、`runtime/`、`sessions/`，根目录保留 27 个独立模块；清理 `automation_*` 垫片与 `app/swarm/` | 结构一步到位；不会为了硬凑分类制造 `misc/` 垃圾桶；根目录一眼扫完 | 需同步更新全仓 import、测试 monkeypatch 字符串路径及 `budget.json` |
| 方案 B：分两批渐进 | 第一批只收 `commands/`、`goal/`、`automation/`，暂不动 `runtime/` 和 `sessions/` | 首轮 diff 较小、回归风险低 | 第一轮完成后 `runtime*`/`*_wiring` 仍散落根目录，需二次重构 |
| 方案 C：全量领域子包化 | 全部 74 个文件归入 7~8 个子包，根目录只留 `__init__.py` | 目录树绝对扁平清零 | 改动面最大（几乎覆盖全部 ~1,487 处引用），`clipboard`/`power`/`links`/`support` 等零碎模块强行归包反而增加记忆成本 |

**选定方案 A**：一次解决目录导航痛点，同时避免过度归类。

## 4. 精确文件映射（全量 75 个 `.py` 文件闭合清单）

> 命名原则（设计决策）：沿用 `zenagent/subagent/`、`zenagent/automations/`、`zenagent/cli/rpc/` 的惯例——进入子包后去掉与包名重复的前缀，并避免 `pkg.pkg` 叠词（如 `runtime/core.py`、`commands/registry.py`、`goal/state.py`、`sessions/manager.py`）。

### 4.1 `zenagent/app/commands/`（14 个文件）
所有 slash 命令注册表、策略、参数补全与单命令实现体集中于此：

| 原路径（`zenagent/app/`） | 新路径（`zenagent/app/commands/`） | 说明 |
|---|---|---|
| `commands.py` | `registry.py` | `CommandRegistry`、`AppServices`、`build_default_commands` |
| `command_policy.py` | `policy.py` | 命令执行时机策略 |
| `command_types.py` | `types.py` | 命令结果等叶子类型 |
| `slash_args.py` | `slash_args.py` | slash 命令参数补全提示 |
| `background_commands.py` | `background.py` | `/jobs` 命令体 |
| `desktop_commands.py` | `desktop.py` | `/desktop` 命令体 |
| `goal_commands.py` | `goal.py` | `/goal` 命令体 |
| `skill_commands.py` | `skill.py` | `/skill:<name>` 解析与执行 |
| `subagent_commands.py` | `subagent.py` | `/subagents` 命令体 |
| `btw.py` | `btw.py` | `/btw` 旁路提问 |
| `compact.py` | `compact.py` | `/compact` 上下文压缩 |
| `restore.py` | `restore.py` | `/restore` 快照恢复 |
| `rewind.py` | `rewind.py` | checkpoint / rewind 工具与逻辑 |
| `shake.py` | `shake.py` | `/shake` 轻量化裁剪 |

### 4.2 `zenagent/app/goal/`（4 个文件）
Goal 多轮自主执行子系统的状态、调度与验证：

| 原路径（`zenagent/app/`） | 新路径（`zenagent/app/goal/`） | 说明 |
|---|---|---|
| `goal.py` | `state.py` | Goal 状态、参数解析与预算词表 |
| `goal_chat.py` | `chat.py` | `ChatController` 的 goal 循环胶水 |
| `goal_runner.py` | `runner.py` | 前端无关的多轮 Goal 执行器 |
| `goal_verifier.py` | `verifier.py` | Goal 完成度校验器 |

### 4.3 `zenagent/app/automation/`（2 个文件 + 删除 4 个历史垫片）
应用层定时任务执行与迁移胶水；底层定义统一直连 `zenagent.automations.*`：

| 原路径（`zenagent/app/`） | 新路径 / 处理方式 | 说明 |
|---|---|---|
| `automation_run.py` | `automation/run.py` | 单轮定时任务执行与会话管理 |
| `automation_migrate.py` | `automation/migrate.py` | v1 → v2 一次性迁移 |
| `automation_due.py` | **删除** | 调用方改用 `zenagent.automations.due` |
| `automation_schedule.py` | **删除** | 调用方改用 `zenagent.automations.schedule` |
| `automation_store.py` | **删除** | 调用方改用 `zenagent.automations.store` |
| `file_lock.py` | **删除** | 调用方改用 `zenagent.automations.file_lock` |

### 4.4 `zenagent/app/runtime/`（14 个文件）
Runtime 核心装配、宿主集成、槽位管理与子系统接线：

| 原路径（`zenagent/app/`） | 新路径（`zenagent/app/runtime/`） | 说明 |
|---|---|---|
| `runtime.py` | `core.py` | `Runtime`、`RuntimeOptions` |
| `runtime_assembly.py` | `assembly.py` | `assemble()` 装配逻辑 |
| `runtime_types.py` | `types.py` | 跨模块协议与叶子类型（如 `RuntimeLike`） |
| `bootstrap.py` | `bootstrap.py` | 各前端唯一装配入口 `prepare()` |
| `app_spec.py` | `app_spec.py` | 声明式应用规格 `ZenAppSpec` |
| `agent_profile.py` | `agent_profile.py` | 运行时 Agent 身份定义 |
| `embedding.py` | `embedding.py` | 宿主嵌入接缝（自定义 prompt / 固定 session） |
| `slot_registry.py` | `slot_registry.py` | 常驻槽位路由、LRU 与回收 |
| `browser_wiring.py` | `browser_wiring.py` | 内置浏览器挂载 |
| `plugin_wiring.py` | `plugin_wiring.py` | 插件贡献装配 |
| `run_wiring.py` | `run_wiring.py` | 运行账本接线 |
| `skills_recompose.py` | `skills_recompose.py` | Skill/模板/扩展发现与工具列表重建 |
| `limits_apply.py` | `limits_apply.py` | 会话级预算覆盖生效 |
| `memory_switch.py` | `memory_switch.py` | 记忆开关优先级解析 |

### 4.5 `zenagent/app/sessions/`（9 个文件）
会话浏览、单写租约、旁路记录、运行账本与快照日志：

| 原路径（`zenagent/app/`） | 新路径（`zenagent/app/sessions/`） | 说明 |
|---|---|---|
| `sessions.py` | `manager.py` | `SessionManager` 与已保存会话生命周期 |
| `session_lease.py` | `lease.py` | 单 writer 会话租约 |
| `session_meta.py` | `meta.py` | 会话旁路元记录 |
| `records.py` | `records.py` | 会话旁路记录词表 |
| `runs.py` | `runs.py` | 项目级只追加运行账本 `RunLedger` |
| `transcript_tail.py` | `transcript_tail.py` | 未落盘对话尾部追踪 |
| `journal.py` | `journal.py` | 写类工具快照日志 |
| `title.py` | `title.py` | 会话自动标题生成 |
| `metrics.py` | `metrics.py` | 单次运行指标记录 |

### 4.6 留在 `zenagent/app/` 根目录的文件（28 个文件）
- 包门面：`__init__.py`
- 对话与视图：`chat.py`、`compaction_chat.py`、`pending.py`、`retry.py`、`views.py`、`attachments_state.py`、`error_notice.py`、`appearance.py`、`context.py`
- 子代理视图与账本胶水：`subagent_tracker.py`、`subagent_runs.py`
- 权限与安全：`permissions.py`、`safety.py`、`shell_parse.py`、`modes.py`、`approval_router.py`、`diff_preview.py`
- 工作区与环境集成：`git.py`、`git_review.py`、`workspace.py`、`models.py`、`clipboard.py`、`power.py`、`probes.py`、`links.py`、`projects.py`、`support.py`

> 合计：`14 + 4 + (2 + 4 删) + 14 + 9 + 28 = 75`，覆盖全部现有文件，无遗漏。

## 5. 架构约束与已知联动点

1. **子包 `__init__.py` 纪律（零循环依赖）**
   - 5 个新子包的 `__init__.py` **只放模块 docstring，不做任何 eager import / re-export**。
   - 外部和内部模块均直接 import 具体子模块（如 `from zenagent.app.runtime.bootstrap import prepare`）。
   - `tests/test_layering.py::test_app_pkg_has_no_eager_reexport` 需扩展为扫描 `zenagent/app/**/__init__.py`，永久钉住此不变量。

2. **顶层公共门面与下游 App SDK 切换策略（已确认：直接切换）**
   - `zenagent/app/__init__.py` 原有 14 个 `__all__` 符号**保持兼容**，更新 `_LAZY` 映射目标：
     - `CommandRegistry` → `"zenagent.app.commands.registry"`
     - `Runtime` / `RuntimeOptions` → `"zenagent.app.runtime.core"`
     - `SessionManager` → `"zenagent.app.sessions.manager"`
     - 其余 10 个符号仍在 `chat`/`models`/`permissions`/`views`，路径不变。
   - 同时将下游 App SDK 常用的 6 个公开符号一并加入 `zenagent/app/__init__.py` 的 `_LAZY` 与 `__all__`（总计 20 个，全懒加载）：
     - `AgentProfile` → `"zenagent.app.runtime.agent_profile"`
     - `AppCommandSpec` / `ExtRpcError` / `ZenAppSpec` → `"zenagent.app.runtime.app_spec"`
     - `CommandResult` → `"zenagent.app.commands.types"`
     - `prepare` → `"zenagent.app.runtime.bootstrap"`
   - 下游旧子模块路径（如 `zenagent.app.app_spec`、`zenagent.app.bootstrap`、`zenagent.app.runtime` 直接导入 `Runtime`）**直接切换、不留垫片**；同步更新 `docs/guide/downstream-apps.md`、`docs/guide/rpc-sdk.md`、`examples/embed.py`、`examples/unattended_bot.py` 等文档与示例。

3. **必须同步更新的非 import 硬编码引用与配置**
   - `zenagent/app/runtime/skills_recompose.py`（原 `skills_recompose.py:89`）：`sys.modules.get("zenagent.app.runtime_assembly")` → `"zenagent.app.runtime.assembly"`。
   - `docs/architecture/budget.json`：`"zenagent.app.runtime.Runtime"` → `"zenagent.app.runtime.core.Runtime"`（含 `_notes` 对应键，数值阈值不放宽）。
   - `pyproject.toml`：`[[tool.mypy.overrides]]` 中的 3 条旧模块路径（`zenagent.app.btw`、`zenagent.app.journal`、`zenagent.app.skills_recompose`）同步更新为新子包路径。
   - `scripts/check_dist.py:31`：`"zenagent/app/runtime.py"` → `"zenagent/app/runtime/core.py"`。
   - `tests/test_layering.py`：
     - `test_from_app_import_still_works` 中的子模块抽查路径更新（如 `runtime.plugin_wiring`、`sessions.records`）。
     - `test_runtime_does_not_import_zen` 的读取路径从 `APP_DIR / "runtime.py"` 更新为 `APP_DIR / "runtime" / "core.py"`。
   - `tests/test_release_artifacts.py`、`tests/test_docs_commands.py`、`tests/test_prompts_sources.py` 以及约 31 个测试文件中的字符串路径（`monkeypatch.setattr("zenagent.app.xxx...")`、`patch("zenagent.app.xxx...")`、`importlib.import_module(...)` 等）需逐一同步。
   - `docs/architecture.md`、`docs/guide/downstream-apps.md`、`docs/guide/rpc-sdk.md`、`examples/*.py` 中引用到的旧路径同步更新。

4. **空目录清理**
   - 移除本地残留的 `zenagent/app/swarm/` 目录（如存在）。

## 6. 留给实施者（Builder）决定的事项

以下实现细节由实施者在制定计划时自行决定：
- 迁移的批次拆分顺序（例如先清理 4 个 `automation_*` 垫片，再按 `automation/` → `goal/` → `sessions/` → `commands/` → `runtime/` 的低扇入到高扇入顺序分步提交，或一次性原子迁移）。
- 批量改写 import 与字符串路径所用的脚本/工具方式（AST / 正则 + 人工复核）。
- 是否同步更新 `docs/architecture/` 下的架构图元数据（若 `check.sh` 或 `arch-gov` 门禁涉及，应一并保持一致）。
- 分段验证命令组合（至少涵盖：`pytest` 全量单测、`tests/test_layering.py`、`scripts/check_shape.py`、`scripts/import_graph.py --runtime`、`scripts/check_dist.py`）。


## 7. 实施记录（2026-12-15）

- 起点 75 个 `.py`（含 `shell_parse.py`）→ 迁移后根目录 28 个（含 `__init__.py`），新增 5 个子包 `__init__.py` 后全树 76 个（75 − 4 垫片 + 5 `__init__.py`）。
- 顶层 `zenagent/app/__init__.py` 原有 14 个公开符号保持兼容；并按 §5.2 将 `AgentProfile`、`AppCommandSpec`、`ExtRpcError`、`ZenAppSpec`、`CommandResult`、`prepare` 6 个 App SDK 符号加入 `_LAZY` 与 `__all__`（共 20 个，全懒加载）。`docs/guide/downstream-apps.md`、`docs/guide/rpc-sdk.md`、`examples/embed.py`、`examples/unattended_bot.py` 的导入改用顶层门面。
- 一次性 AST/正则 codemod 完成模块移动与全仓引用更新（dotted 路径、`from zenagent.app import <module>` 别名、路径字符串、`pyproject.toml` mypy overrides、`docs/architecture/budget.json`、`scripts/check_dist.py`）；living docs 同步，`CHANGELOG.md` 与历史快照保留当年路径。另将 `docs/guide`、`docs/frontend-matrix.md` 纳入 `tests/test_docs_paths.py`，并增加无 `.py` 后缀的 `path.symbol` 文档引用门禁。
- 验证：`pytest -q` → 3975 passed；`ruff check .` → clean；`mypy zenagent` → Success（342 source files）；`scripts/check_shape.py` → ok；`scripts/import_graph.py --runtime` → cycle groups 0。
