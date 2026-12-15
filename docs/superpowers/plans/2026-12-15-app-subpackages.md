# `zenagent/app/` 子包整理 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把平铺的 75 个 `zenagent/app/*.py` 按内聚领域收拢进 5 个子包，删除 4 个历史 re-export 垫片，并让全仓 import、字符串路径与门禁同步到新布局；零行为变更。

**Architecture:** 按 `docs/superpowers/specs/2026-12-15-app-subpackages-design.md` 的精确映射，新建 `commands/`、`goal/`、`automation/`、`runtime/`、`sessions/` 五个纯命名空间子包（`__init__.py` 只含 docstring、零 import），根目录保留独立模块。`zenagent/app/__init__.py` 的 14 个懒加载门面符号不变，只改 `_LAZY` 目标。所有调用方直接 import 新叶子模块；不保留旧路径兼容壳。

**Tech Stack:** Python 3.11+、pytest、ruff、mypy、仓库内置 AST 门禁（`scripts/check_shape.py`、`scripts/import_graph.py`、`scripts/check_dist.py`）。

**Spec:** `docs/superpowers/specs/2026-12-15-app-subpackages-design.md`

## Global Constraints

- 只做结构重构：不改任何业务逻辑、事件契约、RPC 协议、CLI 文案。
- 5 个子包的 `__init__.py` 只放 docstring，禁止任何 eager import / re-export。
- `zenagent/app/__init__.py` 的 `__all__` 14 个符号与顺序不变；`_LAZY` 只改目标模块。
- 4 个垫片（`automation_due.py`、`automation_schedule.py`、`automation_store.py`、`file_lock.py`）删除，调用方直达 `zenagent.automations.*`。
- 不留旧路径兼容模块（`commands.py` 等一律不保留）。
- 项目指令：无 `AGENTS.md`；commit 前跑基线门禁。
- **Spec 更新（main 0ffc07d3）**：起点 75 个 `.py`（含 `shell_parse.py`）；迁移后根目录 28 个（含 `__init__.py`），全树 76 个（75 − 4 删除 + 5 个新子包 `__init__.py`）。更新后的 §5.2 还要求把 6 个 App SDK 公开符号（`AgentProfile`、`AppCommandSpec`、`ExtRpcError`、`ZenAppSpec`、`CommandResult`、`prepare`）加入顶层 `_LAZY`/`__all__`（共 20 个）。
- 不改写历史快照：`CHANGELOG.md`、`docs/superpowers/**`（本计划/spec 除外）、`docs/arch-gov/**`、`docs/reviews/**`、`docs/research/**`、`docs/public/**` 保留当年路径。living docs（architecture/testing/feature-map/frontend-matrix/guide/internals/reference）与 examples 同步。
- 验证命令：`/Users/mac/zen-agent/.venv/bin/python -m pytest -q`（worktree 无 .venv，借用主 checkout 的 venv；cwd 在 worktree，import 解析为 worktree 源码）。

## File Structure

| 子包 | 文件（新路径，省略 `zenagent/app/` 前缀） |
|---|---|
| 新建 `commands/` | `__init__.py`, `registry.py`, `policy.py`, `types.py`, `slash_args.py`, `background.py`, `desktop.py`, `goal.py`, `skill.py`, `subagent.py`, `btw.py`, `compact.py`, `restore.py`, `rewind.py`, `shake.py` |
| 新建 `goal/` | `__init__.py`, `state.py`, `chat.py`, `runner.py`, `verifier.py` |
| 新建 `automation/` | `__init__.py`, `run.py`, `migrate.py` |
| 新建 `runtime/` | `__init__.py`, `core.py`, `assembly.py`, `types.py`, `bootstrap.py`, `app_spec.py`, `agent_profile.py`, `embedding.py`, `slot_registry.py`, `browser_wiring.py`, `plugin_wiring.py`, `run_wiring.py`, `skills_recompose.py`, `limits_apply.py`, `memory_switch.py` |
| 新建 `sessions/` | `__init__.py`, `manager.py`, `lease.py`, `meta.py`, `records.py`, `runs.py`, `transcript_tail.py`, `journal.py`, `title.py`, `metrics.py` |
| 留根 28 | `__init__.py`, `chat.py`, `compaction_chat.py`, `pending.py`, `retry.py`, `views.py`, `attachments_state.py`, `error_notice.py`, `appearance.py`, `context.py`, `subagent_tracker.py`, `subagent_runs.py`, `permissions.py`, `safety.py`, `shell_parse.py`, `modes.py`, `approval_router.py`, `diff_preview.py`, `git.py`, `git_review.py`, `workspace.py`, `models.py`, `clipboard.py`, `power.py`, `probes.py`, `links.py`, `projects.py`, `support.py` |
| 删除 | `automation_due.py`, `automation_schedule.py`, `automation_store.py`, `file_lock.py` |

旧→新映射即上表原路径→新路径（spec §4 的映射；注意 `commands.py → commands/registry.py`、`runtime.py → runtime/core.py`、`sessions.py → sessions/manager.py`、`goal.py → goal/state.py`，`sessions/records.py` 原名不变）。垫片的调用方映射：`zenagent.app.automation_due → zenagent.automations.due`、`automation_schedule → zenagent.automations.schedule`、`automation_store → zenagent.automations.store`、`file_lock → zenagent.automations.file_lock`。

## Review Focus

- `from zenagent.app import <old_module>`：新建同名 `commands`/`runtime`/`sessions`/`goal` 包后，这种写法会静默绑到空包（无属性）而不是原模块——必须把每个此类导入改成叶子模块导入并保留原局部名（alias）。`tests/test_layering.py` 的结构契约之外，用全仓 grep 复查。
- 字符串形式的模块路径：`monkeypatch.setattr("zenagent.app.xxx...")`、`patch(...)`、`sys.modules.get(...)`、`importlib.import_module`、`pyproject` mypy overrides、`budget.json` key、`scripts/check_dist.py` 的 required 表。
- 不做历史文档/生成快照的机械替换（避免把 2026-11 的架构快照伪装成当前事实）；但 living docs 必须全部换成存在的新路径，否则 `tests/test_docs_paths.py` 红。
- 循环依赖：新包 `__init__.py` 不得有 import；`scripts/import_graph.py --runtime` 必须仍报 0 cycle。
- `.py` 路径拼接：`Path(...) / "zenagent" / "app" / "commands.py"` 这类不写 `app/` 字面量的路径（`tests/test_tui_screen_registry.py`、`tests/test_prompts_compact.py`、`tests/test_layering.py`）不能只靠正则。

---

### Task 1: 用结构契约锁住目标布局（RED）

**Files:**
- Modify: `tests/test_layering.py`
- Modify: `tests/test_docs_commands.py`, `tests/test_prompts_sources.py`, `tests/test_prompts_compact.py`, `tests/test_tui_screen_registry.py`, `tests/test_release_artifacts.py`（路径改为已存在的未来路径）

**Interfaces:**
- Produces: `tests/test_layering.py` 内 `EXPECTED_APP_FILES: set[str]`、`APP_SUBPACKAGES = ("commands", "goal", "automation", "runtime", "sessions")`。

- [ ] 在 `tests/test_layering.py` 加入完整期望文件集合（相对 `zenagent/app` 的 posix 路径）：5 个子包各 15/5/3/15/10 个文件（含 `__init__.py`）+ 根 28 个；`test_app_subpackage_layout_is_exact` 断言 `set(p.relative_to(APP_DIR).as_posix() for p in APP_DIR.rglob("*.py")) == EXPECTED_APP_FILES`，并用 `assert not (APP_DIR / "commands.py").exists()` 等逐条钉住 4 个垫片与原模块同名文件消失。
- [ ] `test_app_pkg_has_no_eager_reexport` 改为遍历 `APP_DIR.rglob("__init__.py")`，每个都 `_imported_modules(...) == []`（零 import）；并断言每个子包 `__init__.py` 含非空 docstring。这样新包若写 eager re-export 立刻红。
- [ ] `test_from_app_import_still_works` 的子模块抽查路径改为新路径：`runtime.plugin_wiring`、`sessions.records`、`subagent_runs`、`clipboard`；`test_runtime_does_not_import_zen` 读 `APP_DIR / "runtime" / "core.py"`。
- [ ] 把上述 5 个测试文件中的旧路径字面量改为新路径（如 `zenagent/app/commands/registry.py`、`.../commands/compact.py`）。 同步 `tests/test_layering.py:66` 的 `runtime.py` 与 `tests/test_tui_screen_registry.py` 的 Path 分段拼接（`"runtime"` → `"core.py"` 同级目录）。
- [ ] Run: `python -m pytest tests/test_layering.py -q` → Expected: FAIL（`commands/registry.py` 等新路径不存在；这是目标 RED）。
- [ ] Commit: `test(app): lock the target app subpackage layout`。

### Task 2: 原子迁移与全仓引用改写

**Files:**
- Create: 5 × `zenagent/app/<pkg>/__init__.py`（仅 docstring）
- Move: 43 个有映射的模块 → spec §4 的新路径；删除 4 个垫片
- Modify: 所有引用旧模块点的 source / tests / scripts / examples / pyproject / budget / check_dist（见 Global Constraints）

- [ ] 一次性写入临时脚本 `.superpowers/sdd/2026-12-15-app-subpackages/migrate.py`（不入库）：
  1. `git mv` 43 个模块到新路径；新建 5 个 `__init__.py` docstring；`git rm` 4 个垫片。
  2. 对 tracked 文本文件（排除历史快照目录与 `CHANGELOG.md`）做**最长匹配** dotted 替换：`zenagent.app.<old>` → 新 dotted 路径；垫片替换为 `zenagent.automations.<leaf>`。必须用 `(?!\w)` 边界，避免 `runtime` 吞掉 `runtime_types`。
  3. 用 `ast` 重写 `from zenagent.app import ...`：只处理 alias 中属于旧模块名的名字；按新叶子模块分组并保留 locals：`from zenagent.app.goal import chat as goal_chat`；多名字拆成多条 import；非模块的 14 个门面名保持 `from zenagent.app import ...` 原样但不重排。
  4. `app/__init__.py` 的 `_LAZY` 变为：`CommandRegistry → zenagent.app.commands.registry`、`Runtime`/`RuntimeOptions → zenagent.app.runtime.core`、`SessionManager → zenagent.app.sessions.manager`，其余 10 个不变。
  5. 更新 `zenagent/app/skills_recompose.py` 的 `sys.modules.get("zenagent.app.runtime_assembly")` → `"zenagent.app.runtime.assembly"`；`docs/architecture/budget.json` 的 `zenagent.app.runtime.Runtime` → `zenagent.app.runtime.core.Runtime`（含 `_notes`）；`scripts/check_dist.py` required `zenagent/app/runtime/core.py`；`pyproject.toml` mypy overrides 的 3 个迁移模块路径；`tests/test_layering.py` 的字符串路径手工项。
  6. 处理不在正则覆盖的路径拼接：`tests/test_tui_screen_registry.py`（`app/commands/registry.py`）、`tests/test_prompts_compact.py`（`app/commands/compact.py`）、`tests/test_prompts_sources.py` 的 ALLOWLIST（`zenagent/app/commands/compact.py`）。
  7. living docs 路径替换：`zenagent/app/<old>.py` → 新路径，以及 dotted 路径。
- [ ] 迁移后自检：`python scripts/import_graph.py --runtime`（stdout 含 `cycles: 0`；或调用其 API 断言 `cycles_seen == []`）；`grep -rnE 'zenagent\.app\.(runtime|sessions|commands|goal|records|bootstrap)(?![\w.]|_)' zenagent tests scripts` 无旧引用；`from zenagent.app import ...` 的所有别名均能 import。
- [ ] Run: `python -m pytest tests/test_layering.py tests/test_docs_paths.py tests/test_docs_commands.py tests/test_prompts_sources.py tests/test_prompts_compact.py tests/test_tui_screen_registry.py tests/test_release_artifacts.py -q` → Expected: PASS。
- [ ] Commit: `refactor(app): split flat app modules into five subpackages`。

### Task 3: 全量门禁与对齐验证

**Files:** 视失败而定（预期只碰测试/文档/配置）

- [ ] Run: `python -m pytest -q` → Expected: 3971+ passed（基线 3971；新增结构测试后增加）。
- [ ] Run: `python -m ruff check .` → Expected: 0 errors。
- [ ] Run: `python -m mypy zenagent` → Expected: Success（mypy overrides 路径更新后）。
- [ ] Run: `python3 scripts/check_shape.py` → Expected: exit 0（Runtime 等类按新路径仍匹配 budget）。
- [ ] Run: `python3 -m pytest tests/test_release_artifacts.py tests/test_architecture_gate.py tests/test_check_shape.py tests/test_import_graph.py -q` → PASS；`scripts/check_dist.py` 相关测试通过。
- [ ] 全仓复查：新子包 `__init__.py` 无任何 import；`zenagent/app` 根 28 个；无 4 垫片；无旧 dotted 引用留在可运行代码。
- [ ] 清理 worktree 本地残留（若存在 `zenagent/app/swarm/` 仅含 `__pycache__` 则删）；更新 spec 状态为已实现。
- [ ] Commit: `docs(app): record subpackage layout and verification`；发 fresh-context 子 agent 对 merge-base..HEAD 做最终 review，Critical/Important 修复后复核。

## Verification Evidence

- Baseline: `pytest -q` 的基线日志在 `.superpowers/sdd/2026-12-15-app-subpackages/baseline-tests.log`；最终日志 `final-tests.log`。
- 结论写入 `.superpowers/sdd/2026-12-15-app-subpackages/progress.md`（ledger，不入库）。


### Task 4: 合入 main 更新后的 App SDK 门面要求（2026-12-15 追加）

- [x] 新增 `tests/test_layering.py::test_app_facade_exposes_app_sdk_entry_points`：断言 `__all__` 恰好为原 14 + 新 6 = 20 个符号，且 6 个懒加载符号与叶子定义同一对象（RED：`Extra items` 6 个）。
- [x] `zenagent/app/__init__.py` 的 `_LAZY`/`__all__` 追加 6 个 SDK 符号，原 14 个不变；`docs/guide/downstream-apps.md`、`docs/guide/rpc-sdk.md`、`examples/embed.py`、`examples/unattended_bot.py` 改用 `from zenagent.app import ...` 顶层门面。
- [x] 全绿：`pytest -q` → 3975 passed；`ruff check .` clean；`mypy zenagent` Success；`check_shape.py` ok；`import_graph.py --runtime` cycles 0。
- [x] 合并方式：`git merge --no-ff app-subpackages` 合入 main。
