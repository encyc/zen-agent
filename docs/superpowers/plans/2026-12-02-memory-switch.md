# 项目记忆开关（Memory Switch）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让项目记忆默认关闭、由项目自己（或单次 flag / 本机 pref）显式开启；关闭时模型完全看不见 memory 工具与 `## Project memory` prompt 块，而人可以继续查看整理。

**Architecture:** 三层真相：`--memory/--no-memory`（单次）> `prefs.memory[project_key]`（机器本地，应用可写）> `<root>/.zenagent/config.toml` 的 `[memory] enabled`（可提交）> 默认 `False`。bootstrap 在装配工具前把结果算进 `Runtime.memory_enabled` / `Runtime.memory_source`，`recompose()` 与 `build_prompt()` 只读它，绝不各自重算。

**Tech Stack:** Python 3.11+（stdlib `tomllib`）、pytest、Textual（TUI）、React + TypeScript（desktop）、node --test。

**Spec:** `docs/superpowers/specs/2026-12-02-memory-switch-design.md`

## Global Constraints

- 默认值必须是 **False**：不开 = 不注册 `memory`/`memory_write`、不注入 `## Project memory`。
- 优先级一字不差：flag > pref > 项目 config > 默认关。任何一处实现反了都是 bug。
- `runtime.memory_store` **始终构建**（UI 依赖），只有工具与 prompt 块受开关控制。
- `prefs.memory` 是 `dict[str, bool]`，键为 `zenagent.project.project_key(root)`；location 在 `~/.zenagent/settings.json` 的 `prefs` 下。
- 不得新增依赖；`config.py` / `memory_store.py` 保持 stdlib-only（kernel 被 `agent/` 导入）。
- 行数硬门禁：新文件 ≤800 行；`allowlist.json` 里的文件**只能缩短**（`zenagent/app/runtime.py` 现 836，上限 863；`app/commands.py` 现 901，上限 920）。
- 改 wire 注册表必须重跑 `uv run python scripts/gen_rpc_ts.py`（`--check` 在 `scripts/check.sh` 里）。
- 改 prompt 块内容必须 bump `PROMPT_VERSION` 并在 `zenagent/prompts/CHANGELOG.md` 记一条；只改装配条件（不动块文本）则不必。
- i18n：TUI 键加进 `zenagent/i18n/{en,zh}.py` 两处（`tests/test_i18n.py` 钉住键集与占位符一致）；桌面键加进 `desktop/src/i18n/messages-settings.ts` 两段（`desktop/tests/i18nKeys.test.ts` 钉住调用点）。
- 每条命令用仓库现有 venv：`/Users/mac/zen-agent/.venv/bin/python -m pytest`（worktree 里也一样）。

## Review Focus

- **存量项目静默失联**：本机四个项目已有记忆库（zen-agent 22 条、zen-bot、zhizu-auto、risk-graph-v2）。默认关之后它们必须有可发现的提示，否则用户会以为记忆丢了。
- **pref 与项目 config 打架**：项目写 `enabled=true`、本机 pref 写 `false` 时以 pref 为准，UI 必须显示来源，不能把开关渲染成"项目没开"。
- **脏数据韧性**：`prefs.memory` 被手改成 list/字符串/null 时，读取必须降级成 `{}` 而不是抛异常（对齐 `plugins/state.py`、`mcp/builtin.py` 的既有做法）。
- **装配顺序**：`runtime.memory_enabled` 必须在 `recompose()` 之前算好，否则首轮 prompt 与工具面不一致。
- **前端遗漏**：五个前端（headless/REPL/TUI/RPC/ACP）任一忘了透传 `args.memory`，同一仓库在不同前端行为就会不同。

---

## File Structure

**Create**
- `zenagent/app/memory_switch.py` — 开关解析与 pref 读写的唯一实现（约 70 行）。
- `tests/test_memory_switch.py` — 优先级四路径 + 脏数据 + pref 三态。
- `desktop/src/ui/pages/MemorySettings.tsx` — 桌面设置页的开关面板。

**Modify（后端）**
- `zenagent/config.py:310-350, 470-515` — `UserConfig.memory_enabled` + `[memory]` 段 + 合并规则。
- `zenagent/app/runtime.py:104-148, 250-262` — `RuntimeOptions.memory`、`memory_enabled`/`memory_source` 槽位。
- `zenagent/app/bootstrap.py:108-118` — 装配前解析开关。
- `zenagent/app/skills_recompose.py:155-165` — 条件注册两个 memory 工具。
- `zenagent/app/embedding.py:37-40` — 关闭时不计算索引。
- `zenagent/cli/flags.py:20-47, 160-178` — `--memory/--no-memory`。
- `zenagent/cli/main.py:140, 181-188, 520-527, 585-640` — headless/REPL/TUI 透传。
- `zenagent/cli/repl.py:230-245` — `memory` 形参进 `RuntimeOptions`。
- `zenagent/cli/rpc/cli.py:44-56`、`zenagent/cli/acp/main.py:24-40` — 透传。
- `zenagent/cli/rpc/protocol/_chat.py` + `_views.py` — `memory_state`/`memory_set`。
- `zenagent/cli/rpc/ops_config.py ¶_prefs` 邻近 + `server.py:545` — 两个新 op 的分发。
- `zenagent/cli/tui/screens/editors.py:113-150, 326-430` — settings 面板一行开关。
- `zenagent/app/commands.py:553-582` — `/memory` 关闭态提示。
- `zenagent/i18n/{en,zh}.py` — TUI 文案。

**Modify（桌面）**
- `desktop/src/ui/pages/settingsNav.tsx` — 新增 `memory` 目的地。
- `desktop/src/ui/pages/SettingsPage.tsx` — 渲染新面板。
- `desktop/src/ui/rightbar/MemoryPanel.tsx` — 关闭态提示条。
- `desktop/src/state/*` 或 `rpc` types — `memoryState()`/`setMemory()` 调用。
- `desktop/src/i18n/messages-settings.ts`、`messages-panes.ts` — 文案。

**Modify（文档 / 门禁）**
- `docs/guide/config.md`、`docs/guide/tools-permissions.md`、`docs/feature-map.md`。
- `tests/test_cli_flags.py` — `SHARED_FLAGS` 同步。
- `tests/test_runtime_memory.py`、`tests/test_headless_parity.py`、`tests/test_app_runtime.py` — 改成显式开启。
- `tests/golden/prompts/*` — 重新生成（默认关后 memory 块消失）。

---

### Task 1: 配置层 `[memory] enabled`

**Files:**
- Modify: `zenagent/config.py:310-350`（`UserConfig`）、`:400-470`（`_load_config_file` 的 `global_only` 与返回值）、`:484-515`（`_merge_user_configs`）
- Test: `tests/test_config.py`（追加）

**Interfaces:**
- Produces: `UserConfig.memory_enabled: bool | None`（`None` = 未声明）。
- Produces: `[memory]` 段，键 `enabled`（bool）；出现在项目层**不报错**。

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_config.py
def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_memory_section_parses_in_the_global_layer(tmp_path):
    path = _write(tmp_path / "config.toml", "[memory]\nenabled = true\n")
    assert load_user_config(path).memory_enabled is True


def test_memory_section_is_absent_by_default(tmp_path):
    path = _write(tmp_path / "config.toml", "")
    assert load_user_config(path).memory_enabled is None


def test_memory_section_must_be_boolean(tmp_path):
    path = _write(tmp_path / "config.toml", '[memory]\nenabled = "yes"\n')
    with pytest.raises(ValueError, match=r"memory\.enabled must be a boolean"):
        load_user_config(path)


def test_project_layer_may_set_memory(tmp_path, monkeypatch):
    """与 [safety] 相反：项目自己决定要不要记忆，正是本需求的核心。"""
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write(home / ".zenagent" / "config.toml", "[memory]\nenabled = false\n")
    _write(repo / ".zenagent" / "config.toml", "[memory]\nenabled = true\n")
    monkeypatch.setenv("HOME", str(home))
    config = load_user_config(cwd=repo)
    assert config.memory_enabled is True  # 项目层覆盖全局层


def test_project_layer_can_also_close_memory(tmp_path, monkeypatch):
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    _write(home / ".zenagent" / "config.toml", "[memory]\nenabled = true\n")
    _write(repo / ".zenagent" / "config.toml", "[memory]\nenabled = false\n")
    monkeypatch.setenv("HOME", str(home))
    assert load_user_config(cwd=repo).memory_enabled is False
```

- [ ] **Step 2: 跑测试确认失败**

Run: `/Users/mac/zen-agent/.venv/bin/python -m pytest tests/test_config.py -k memory -v`
Expected: FAIL（`AttributeError: 'UserConfig' object has no attribute 'memory_enabled'`）

- [ ] **Step 3: 实现**

`UserConfig` 加字段（放在 `tool_deny` 之后，与其它 policy 字段相邻）：

```python
    #: ``[memory]``: project memory on? ``None`` = not declared anywhere.
    memory_enabled: bool | None = None
```

`_load_config_file` 里：把 `"memory"` **排除**在 `global_only` 之外（现在的列表是
`("safety", "backup", "task", "limits")`，保持不变即可——只需不把 memory 加进去），
然后解析：

```python
    memory_table = _section_table(data, "memory", target)
    _unknown_section_keys(memory_table, frozenset({"enabled"}), "memory", target)
    memory_enabled: bool | None = None
    if "enabled" in memory_table:
        memory_enabled = _bool_value(memory_table, "enabled", False, "memory", target)
```

返回值里加 `memory_enabled=memory_enabled`。

`_merge_user_configs` 里（注意：**不能**跟 global-only 字段一起取 `base.`）：

```python
        memory_enabled=(
            override.memory_enabled
            if override.memory_enabled is not None
            else base.memory_enabled
        ),
```

- [ ] **Step 4: 跑测试确认通过**

Run: `/Users/mac/zen-agent/.venv/bin/python -m pytest tests/test_config.py -v`
Expected: 全 PASS，且既有 config 测试不回归。

- [ ] **Step 5: Commit**

```bash
git add zenagent/config.py tests/test_config.py
git commit -m "feat(config): [memory] enabled section, project layer wins"
```

---

### Task 2: `memory_switch` 解析模块

**Files:**
- Create: `zenagent/app/memory_switch.py`
- Test: `tests/test_memory_switch.py`

**Interfaces:**
- Consumes: `zenagent.project.project_key(root) -> str`、`zenagent.settings.get_pref/set_pref`。
- Produces: `MEMORY_PREF: str = "memory"`
- Produces: `pref_map() -> dict[str, bool]`
- Produces: `project_pref(root: Path) -> bool | None`（`None` = 本机没表态）
- Produces: `set_project_enabled(root: Path, enabled: bool | None) -> None`（`None` 删键）
- Produces: `resolve(*, flag: bool | None, config_value: bool | None, root: Path) -> tuple[bool, str]`，第二项是来源：`"flag" | "pref" | "project" | "default"`
- Produces: `describe(root: Path, *, config_value: bool | None, source: str) -> dict`（`{"enabled": bool, "source": str, "entries": int}`）

- [ ] **Step 1: 写失败的测试**

```python
"""The memory switch: flag > pref > project config > default off."""

from pathlib import Path

import pytest

from zenagent import settings
from zenagent.app import memory_switch


@pytest.fixture(autouse=True)
def _isolated_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    settings.clear_cache()


def test_default_is_off(tmp_path):
    assert memory_switch.resolve(flag=None, config_value=None, root=tmp_path) == (
        False,
        "default",
    )


def test_project_config_turns_it_on(tmp_path):
    assert memory_switch.resolve(flag=None, config_value=True, root=tmp_path) == (
        True,
        "project",
    )


def test_pref_beats_project_config(tmp_path):
    memory_switch.set_project_enabled(tmp_path, False)
    assert memory_switch.resolve(flag=None, config_value=True, root=tmp_path) == (
        False,
        "pref",
    )


def test_flag_beats_everything(tmp_path):
    memory_switch.set_project_enabled(tmp_path, False)
    assert memory_switch.resolve(flag=True, config_value=False, root=tmp_path) == (
        True,
        "flag",
    )
    assert memory_switch.resolve(flag=False, config_value=True, root=tmp_path) == (
        False,
        "flag",
    )


def test_unset_pref_falls_back_to_config(tmp_path):
    memory_switch.set_project_enabled(tmp_path, True)
    memory_switch.set_project_enabled(tmp_path, None)  # 删键 = 重新表态
    assert memory_switch.resolve(flag=None, config_value=True, root=tmp_path) == (
        True,
        "project",
    )


def test_prefs_are_keyed_per_project(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    memory_switch.set_project_enabled(a, True)
    assert memory_switch.resolve(flag=None, config_value=None, root=a)[0] is True
    assert memory_switch.resolve(flag=None, config_value=None, root=b)[0] is False


@pytest.mark.parametrize("junk", [["a"], "yes", 7, None])
def test_dirty_pref_value_reads_as_empty(tmp_path, junk):
    settings.set_pref(memory_switch.MEMORY_PREF, junk)
    settings.clear_cache()
    assert memory_switch.pref_map() == {}
    assert memory_switch.resolve(flag=None, config_value=True, root=tmp_path) == (
        True,
        "project",
    )


def test_non_bool_entries_are_dropped(tmp_path):
    settings.set_pref(memory_switch.MEMORY_PREF, {"x-1111": "on", "y-2222": True})
    settings.clear_cache()
    assert memory_switch.pref_map() == {"y-2222": True}
```

- [ ] **Step 2: 跑测试确认失败**

Run: `/Users/mac/zen-agent/.venv/bin/python -m pytest tests/test_memory_switch.py -v`
Expected: FAIL（`ModuleNotFoundError: zenagent.app.memory_switch`）

- [ ] **Step 3: 实现 `zenagent/app/memory_switch.py`**

模块 docstring 说明优先级与三态语义。实现要点：`pref_map()` 读 `settings.get_pref(MEMORY_PREF, {})`，
非 dict 返回 `{}`，丢弃非 bool 值；`set_project_enabled(root, None)` 删键（空 map 写回 `None`，
与 `settings.set_disabled_skills` 的写法一致）；`resolve` 按 flag → pref → config → `(False,"default")` 顺序；
`describe` 用 `MemoryStore(root).list_entries()` 数条数（关闭态也能数）。

- [ ] **Step 4: 跑测试确认通过**

Run: `/Users/mac/zen-agent/.venv/bin/python -m pytest tests/test_memory_switch.py -v`
Expected: 全 PASS。

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/memory_switch.py tests/test_memory_switch.py
git commit -m "feat(memory): switch resolution, flag > pref > project > default off"
```

---

### Task 3: Runtime 接线（工具面 + prompt 块）

**Files:**
- Modify: `zenagent/app/runtime.py:104-148`（`RuntimeOptions`）、`:250-262`（槽位）
- Modify: `zenagent/app/bootstrap.py:108-118`
- Modify: `zenagent/app/skills_recompose.py:155-165`
- Modify: `zenagent/app/embedding.py:37-40`
- Test: `tests/test_runtime_memory.py`（改写 + 追加）

**Interfaces:**
- Consumes: `memory_switch.resolve(...) -> tuple[bool, str]`
- Produces: `RuntimeOptions.memory: bool | None = None`
- Produces: `Runtime.memory_enabled: bool = False`、`Runtime.memory_source: str = "default"`

- [ ] **Step 1: 改写既有测试 + 写新测试**

`tests/test_runtime_memory.py` 现状是"默认装配就带 memory"，现在必须改成显式开启。
把 `runtime_factory` 调用改成 `await runtime_factory(memory=True)`（Task 4 会把这个
关键字接到 `RuntimeOptions` 上；本任务里先直接构造 `RuntimeOptions(memory=True)`），
并追加：

```python
async def test_memory_is_off_by_default(runtime_factory, app_env, monkeypatch):
    monkeypatch.chdir(app_env)
    runtime = await runtime_factory()
    assert runtime.memory_enabled is False
    assert runtime.memory_source == "default"
    assert "memory" not in {tool.name for tool in runtime.agent.tools}
    assert "memory_write" not in {tool.name for tool in runtime.agent.tools}
    assert "## Project memory" not in runtime.agent.system_prompt
    # 存储层仍在：UI 要能看
    assert runtime.memory_store is not None


async def test_off_project_hides_entries_it_still_holds(runtime_factory, app_env, monkeypatch):
    """存量条目在关闭态既不能进 prompt，也不能消失。"""
    from zenagent.agent.memory_store import MemoryStore

    monkeypatch.chdir(app_env)
    root = project.find_project_root(Path.cwd())
    MemoryStore(root).write_entry(title="旧条目", body="正文", source="test")
    runtime = await runtime_factory()
    assert runtime.memory_enabled is False
    assert "旧条目" not in runtime.agent.system_prompt
    assert len(runtime.memory_store.list_entries()) == 1


async def test_reconcile_after_switch_on_adds_tools(runtime_factory, app_env, monkeypatch):
    monkeypatch.chdir(app_env)
    runtime = await runtime_factory()
    assert "memory" not in {tool.name for tool in runtime.agent.tools}
    runtime.memory_enabled = True
    runtime.reconcile()
    names = {tool.name for tool in runtime.agent.tools}
    assert {"memory", "memory_write"} <= names
```

- [ ] **Step 2: 跑测试确认失败**

Run: `/Users/mac/zen-agent/.venv/bin/python -m pytest tests/test_runtime_memory.py -v`
Expected: FAIL（`AttributeError: 'Runtime' object has no attribute 'memory_enabled'`）

- [ ] **Step 3: 实现**

`runtime.py` — `RuntimeOptions` 在 `system_prompt` 之后加：

```python
    #: Project memory for this run. ``None`` defers to the pref / project
    #: config chain (``zenagent.app.memory_switch``); the resolved value and
    #: its provenance land on the Runtime so the prompt and the tool list
    #: cannot disagree.
    memory: bool | None = None
```

`Runtime.__init__` 槽位（挨着 `memory_store`）：

```python
        #: Resolved by bootstrap from flag/pref/project config; read by
        #: ``recompose`` (tools) and ``build_prompt`` (index block).
        self.memory_enabled = False
        self.memory_source = "default"
```

`bootstrap.py` — 紧接 `runtime.user_config = load_user_config(cwd=runtime.root)` 之后：

```python
    enabled, source = memory_switch.resolve(
        flag=options.memory,
        config_value=runtime.user_config.memory_enabled,
        root=runtime.root,
    )
    runtime.memory_enabled = enabled
    runtime.memory_source = source
```

（装配顺序关键：必须在 `recompose()` 之前，否则首轮 prompt 与工具面不一致。）

`skills_recompose.py` — 替换那段"always registered"：

```python
    # Project memory: the store is always built (the UI reads it), but the
    # tools only reach the model when the project (or a flag/pref) switches
    # memory on. Off means the model cannot read, write or even see it.
    runtime.memory_store = MemoryStore(runtime.root)
    if runtime.memory_enabled:
        tools.append(build_memory_tool(runtime.memory_store))
        tools.append(build_memory_write_tool(runtime.memory_store))
```

`embedding.py` — `memory_index` 计算加条件：

```python
    memory_index = (
        format_memory_index(runtime.memory_store)
        if runtime.memory_store is not None and runtime.memory_enabled
        else ""
    )
```

- [ ] **Step 4: 跑测试确认通过**

Run: `/Users/mac/zen-agent/.venv/bin/python -m pytest tests/test_runtime_memory.py tests/test_app_runtime.py -v`
Expected: 全 PASS（`test_app_runtime.py` 里 `runtime.memory_store is not None` 的断言仍然成立）。

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/runtime.py zenagent/app/bootstrap.py zenagent/app/skills_recompose.py zenagent/app/embedding.py tests/test_runtime_memory.py
git commit -m "feat(memory): default off at the runtime layer, store stays built"
```

---

### Task 4: `--memory` / `--no-memory` 与五前端透传

**Files:**
- Modify: `zenagent/cli/flags.py:20-47`（`SHARED_FLAGS`）、`:160-178`
- Modify: `zenagent/cli/main.py:140, 181-188, 520-527, 585-640`
- Modify: `zenagent/cli/repl.py:230-245`
- Modify: `zenagent/cli/rpc/cli.py:44-56`、`zenagent/cli/acp/main.py:24-40`
- Test: `tests/test_cli_flags.py`、`tests/test_headless_parity.py`

**Interfaces:**
- Produces: CLI dest `args.memory: bool | None`（`--memory` → True，`--no-memory` → False，都不给 → `None`）。
- Produces: `run_headless(..., memory: bool | None = None)`、`repl(..., memory: bool | None = None)`。
- Consumes: `RuntimeOptions.memory`（Task 3）。

- [ ] **Step 1: 写失败的测试**

`tests/test_cli_flags.py`：把 `--memory`、`--no-memory` 加进 `SHARED_FLAGS` 列表（该测试
按 dest 去重比较，见 `_decls` 的实现；两个 flag 共用 `dest="memory"`，所以列表里两条，
`_decls` 只会记一条——用 `option_strings[-1]` 做键，`--no-memory` 是最后声明的那条）。

追加一个三态断言：

```python
def test_memory_flag_is_tri_state(tmp_path):
    parser = argparse.ArgumentParser()
    add_runtime_flags(parser)
    assert parser.parse_args([]).memory is None
    assert parser.parse_args(["--memory"]).memory is True
    assert parser.parse_args(["--no-memory"]).memory is False
```

`tests/test_headless_parity.py` 追加：

```python
async def test_headless_off_by_default_has_no_memory_tools(
    monkeypatch, tmp_path, app_env, isolated_home
):
    monkeypatch.chdir(tmp_path)
    captured: dict = {}
    _record_real_runtime(monkeypatch, captured)
    assert await _run_headless() == 0
    assert "memory" not in captured["tools"]
    assert "memory_write" not in captured["tools"]
    assert "## Project memory" not in captured["agent"].system_prompt
```

- [ ] **Step 2: 跑测试确认失败**

Run: `/Users/mac/zen-agent/.venv/bin/python -m pytest tests/test_cli_flags.py tests/test_headless_parity.py -v`
Expected: FAIL（`--memory` 不被识别 / memory 工具仍在）。

- [ ] **Step 3: 实现**

`flags.py` — `add_runtime_flags` 里 `--no-context-files` 之后：

```python
    parser.add_argument(
        "--memory",
        dest="memory",
        action="store_true",
        default=None,
        help="enable project memory for this run (overrides config and prefs)",
    )
    parser.add_argument(
        "--no-memory",
        dest="memory",
        action="store_false",
        help="disable project memory for this run",
    )
```

`SHARED_FLAGS` 里加 `"--memory"`、`"--no-memory"`（放在 `"--no-context-files"` 之后）。

五个前端各加 `memory=args.memory`：`run_headless` 的 `RuntimeOptions(...)`、
TUI 的 `RuntimeOptions(...)`、`repl(memory=args.memory)`、`zen rpc` 的
`RuntimeOptions(...)`、`zen acp` 的 `_options(...)`。`repl()` 与 `run_headless()`
各加形参 `memory: bool | None = None` 并传进去。

- [ ] **Step 4: 跑测试确认通过**

Run: `/Users/mac/zen-agent/.venv/bin/python -m pytest tests/test_cli_flags.py tests/test_headless_parity.py tests/test_cli.py -v`
Expected: 全 PASS。

- [ ] **Step 5: Commit**

```bash
git add zenagent/cli/flags.py zenagent/cli/main.py zenagent/cli/repl.py zenagent/cli/rpc/cli.py zenagent/cli/acp/main.py tests/test_cli_flags.py tests/test_headless_parity.py
git commit -m "feat(cli): --memory/--no-memory, threaded through every frontend"
```

---

### Task 5: RPC `memory_state` / `memory_set`

**Files:**
- Modify: `zenagent/cli/rpc/protocol/_chat.py`（`MemorySetRequest` + `OPS`）
- Modify: `zenagent/cli/rpc/server.py:540-550`（分发）
- Modify: `zenagent/cli/rpc/ops_config.py`（handler）
- Regenerate: `desktop/src/rpc/wire.gen.ts`
- Test: `tests/test_rpc_v2.py`（追加）

**Interfaces:**
- Produces: op `memory_state`（`NoFields`）→ `{enabled: bool, source: str, entries: int}`
- Produces: op `memory_set`（`MemorySetRequest{enabled: BOOL required}`）→ 同上
- Consumes: `memory_switch.pref_map/set_project_enabled/describe`

- [ ] **Step 1: 写失败的测试**

```python
async def test_memory_state_reports_off_by_default(rpc_client, app_env):
    frame = await rpc_client.request({"type": "memory_state"})
    assert frame["ok"] is True
    assert frame["enabled"] is False
    assert frame["source"] == "default"
    assert frame["entries"] == 0


async def test_memory_set_turns_it_on_and_reconciles(rpc_client, app_env):
    frame = await rpc_client.request({"type": "memory_set", "enabled": True})
    assert frame["ok"] is True and frame["enabled"] is True
    assert frame["source"] == "pref"
    names = {tool.name for tool in rpc_client.server.runtime.agent.tools}
    assert {"memory", "memory_write"} <= names
    again = await rpc_client.request({"type": "memory_state"})
    assert again["enabled"] is True


async def test_memory_set_needs_a_boolean(rpc_client):
    frame = await rpc_client.request({"type": "memory_set", "enabled": "yes"})
    assert frame["type"] == "error"
```

（`rpc_client`/`app_env` 用 `tests/test_rpc_v2.py` 现成的 fixture；若命名不同，按该文件
既有 helper 改写，断言内容不变。）

- [ ] **Step 2: 跑测试确认失败**

Run: `/Users/mac/zen-agent/.venv/bin/python -m pytest tests/test_rpc_v2.py -k memory -v`
Expected: FAIL（unknown op）。

- [ ] **Step 3: 实现**

`_chat.py`：`MemoryDeleteRequest` 之后加

```python
class MemorySetRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"enabled": Field(BOOL, required=True)}
```

`OPS` 里 `"memory"` 之后加两条：

```python
    "memory_state": OpSpec("memory_state", NoFields, {
        "enabled": Field(BOOL),
        "source": Field(STRING),
        "entries": Field(INT),
    }),
    "memory_set": OpSpec("memory_set", MemorySetRequest, {
        "enabled": Field(BOOL),
        "source": Field(STRING),
        "entries": Field(INT),
    }),
```

`server.py` 的 `kind == "memory"` 分支旁加 `memory_state` / `memory_set` 分派到
`self._memory_switch(request, request_id, op)`。

`ops_config.py` 新增方法：读 `memory_switch`，`memory_set` 时写 pref、
`self.runtime.memory_enabled/source = resolve(...)`，然后 `self.runtime.reconcile()`
（同步版，RPC 已有先例），最后回同一结果形状。runtime 为 `None` 时回
`{enabled: False, source: "default", entries: 0}`。

重新生成 wire：

```bash
cd /Users/mac/zen-agent/.worktrees/memory-switch && uv run python scripts/gen_rpc_ts.py
```

- [ ] **Step 4: 跑测试确认通过**

Run: `/Users/mac/zen-agent/.venv/bin/python -m pytest tests/test_rpc_v2.py tests/test_rpc_protocol.py -v && uv run python scripts/gen_rpc_ts.py --check`
Expected: 全 PASS，wire 无漂移。

- [ ] **Step 5: Commit**

```bash
git add zenagent/cli/rpc/protocol/_chat.py zenagent/cli/rpc/server.py zenagent/cli/rpc/ops_config.py desktop/src/rpc/wire.gen.ts tests/test_rpc_v2.py
git commit -m "feat(rpc): memory_state / memory_set with live reconcile"
```

---

### Task 6: TUI 设置行 + `/memory` 关闭态提示

**Files:**
- Modify: `zenagent/cli/tui/screens/editors.py:113-150`（`SECTIONS`）、`:155-190`（`_live_note`）、`:326-330`（`_current_value`）、`:390-395`（`_options_for`）、`:397-430`（`_apply_choice`）
- Modify: `zenagent/app/commands.py:553-582`（`_memory`）
- Modify: `zenagent/i18n/en.py`、`zenagent/i18n/zh.py`
- Test: `tests/test_tui_memory.py`、`tests/test_app_commands.py`

**Interfaces:**
- Consumes: `memory_switch.pref_map/set_project_enabled`、`runtime.memory_enabled`。
- Produces: settings `SECTIONS` 的 `session` 段新增 row 值 `"memory"`。

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_tui_memory.py
async def test_settings_memory_row_toggles_the_pref(fake_runtime, tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    from zenagent import settings
    from zenagent.app import memory_switch

    settings.clear_cache()
    app = ZenAgentApp(fake_runtime)
    async with app.run_test(size=(120, 40)) as pilot:
        screen = app._open_settings()  # 现有 helper；按 app 实际入口改写
        await pilot.pause()
        assert screen._current_value("memory") == "off"
        await screen._apply_choice("memory", "on")
        await pilot.pause()
    assert memory_switch.project_pref(app.runtime.root) is True


# tests/test_app_commands.py
async def test_memory_command_explains_off_state(fake_services):
    result = await _memory(fake_services, "")
    assert "未启用" in result.message or "not enabled" in result.message
```

- [ ] **Step 2: 跑测试确认失败**

Run: `/Users/mac/zen-agent/.venv/bin/python -m pytest tests/test_tui_memory.py tests/test_app_commands.py -k memory -v`
Expected: FAIL（`"memory"` 不是已知 row 值）。

- [ ] **Step 3: 实现**

`editors.py`：`SECTIONS` 的 `session` 段元组里加 `("memory", "tui.settings.memory")`；
`_live_note` / `_current_value` 返回 `t("tui.settings.memory_on"/"_off")`（依据
`runtime.memory_enabled`）；`_options_for` 返回 on/off 两行；`_apply_choice` 写 pref、
重算 `runtime.memory_enabled/source`、`app.runtime.reconcile()`、notify。

`commands.py` 的 `_memory`：无参数且 `runtime.memory_enabled is False` 时，
`CommandResult(message=t("cmdmsg.memory_disabled", count=N, source=...))`——
同时仍允许 `/memory add|edit|rm|<id>` 照旧工作（人操作不受开关限制）。

i18n 两个文件同时加键（键集必须一致）：
`tui.settings.memory`、`tui.settings.memory_on`、`tui.settings.memory_off`、
`tui.settings.memory_set`、`cmdmsg.memory_disabled`。

- [ ] **Step 4: 跑测试确认通过**

Run: `/Users/mac/zen-agent/.venv/bin/python -m pytest tests/test_tui_memory.py tests/test_app_commands.py tests/test_i18n.py -v`
Expected: 全 PASS，i18n 键集一致。

- [ ] **Step 5: Commit**

```bash
git add zenagent/cli/tui/screens/editors.py zenagent/app/commands.py zenagent/i18n/en.py zenagent/i18n/zh.py tests/test_tui_memory.py tests/test_app_commands.py
git commit -m "feat(tui): memory switch row and a discoverable off-state hint"
```

---

### Task 7: 桌面设置页开关 + 记忆面板提示

**Files:**
- Create: `desktop/src/ui/pages/MemorySettings.tsx`（+ `.module.css`）
- Modify: `desktop/src/ui/pages/settingsNav.tsx`、`SettingsPage.tsx`
- Modify: `desktop/src/ui/rightbar/MemoryPanel.tsx`
- Modify: `desktop/src/i18n/messages-settings.ts`、`messages-panes.ts`
- Test: `desktop/tests/memorySwitch.test.ts`

**Interfaces:**
- Consumes: RPC `memory_state` / `memory_set`（Task 5）、`wire.gen.ts` 生成类型。
- Produces: `memoryState()`、`setProjectMemory(enabled: boolean)` 的 client 调用（放进现有 store 层，与 `toggleSkill` 同处）。

- [ ] **Step 1: 写失败的测试**

```ts
/** The memory switch, GUI side: the panel reflects the server's state
 * including its provenance, and the off state is explained rather than
 * silently empty (existing libraries keep their entries). */
import test from 'node:test'
import assert from 'node:assert/strict'
import { describeMemoryState } from '../src/state/memory.ts'

test('a project config that enables memory reads as on with config provenance', () => {
  const view = describeMemoryState({ enabled: true, source: 'project', entries: 3 })
  assert.equal(view.on, true)
  assert.equal(view.sourceKey, 'settings.memorySource.project')
  assert.equal(view.entries, 3)
})

test('a local override is labelled as such, not as the project default', () => {
  const view = describeMemoryState({ enabled: false, source: 'pref', entries: 22 })
  assert.equal(view.on, false)
  assert.equal(view.sourceKey, 'settings.memorySource.pref')
  assert.equal(view.notice, 'settings.memoryOffWithEntries')
})
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd desktop && node --test tests/memorySwitch.test.ts`
Expected: FAIL（`describeMemoryState` 未导出）。

- [ ] **Step 3: 实现**

`state/memory.ts` 加纯函数 `describeMemoryState(state)`（返回 `{on, sourceKey, entries, notice}`，
`notice` 仅在 `enabled === false && entries > 0` 时为 `'settings.memoryOffWithEntries'`）；
`MemorySettings.tsx` 一个 `Row` + `Switch`，读 `memory_state`、写 `memory_set`，
下方显示来源说明；`settingsNav.tsx` 加 `memory` 目的地（group `resources`）；
`SettingsPage.tsx` 懒加载并渲染；`MemoryPanel.tsx` 顶部按 `describeMemoryState` 渲染提示条。
i18n 两段同加：`settings.memory`、`settings.memoryHint`、`settings.memorySource.project|pref|flag|default`、
`settings.memoryOffWithEntries`、`panel.memory.offNotice`。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd desktop && node --test tests/memorySwitch.test.ts tests/memory.test.ts tests/i18nKeys.test.ts && npx tsc --noEmit`
Expected: 全 PASS，类型无错。

- [ ] **Step 5: Commit**

```bash
git add desktop/src/ui/pages/MemorySettings.tsx desktop/src/ui/pages/MemorySettings.module.css desktop/src/ui/pages/settingsNav.tsx desktop/src/ui/pages/SettingsPage.tsx desktop/src/ui/rightbar/MemoryPanel.tsx desktop/src/state/memory.ts desktop/src/i18n/messages-settings.ts desktop/src/i18n/messages-panes.ts desktop/tests/memorySwitch.test.ts
git commit -m "feat(desktop): memory switch panel and off-state notice"
```

---

### Task 8: 文档、golden 与门禁收尾

**Files:**
- Modify: `docs/guide/config.md`、`docs/guide/tools-permissions.md`、`docs/feature-map.md`
- Modify: `tests/golden/prompts/*`（重新生成）
- Test: 全量

- [ ] **Step 1: 更新文档**

`docs/guide/config.md`：目录布局与 `config.toml` 小节加 `[memory] enabled`
（默认关；项目层可写；优先级 flag > `prefs.memory` > 项目 `[memory]`）；
`prefs` 示例加 `"memory": {"zen-agent-a1b2c3d4": true}`。
`docs/guide/tools-permissions.md`：`memory`/`memory_write` 两行标注"需项目开启记忆"。
`docs/feature-map.md:118`：加"默认关，需项目开启"。

- [ ] **Step 2: 重新生成 prompt golden**

Run: `uv run python scripts/prompt_goldens.py --write`
Expected: `tests/golden/prompts/*.txt` 里 memory 块消失；`git diff` 只含预期的块删除。

- [ ] **Step 3: 全量门禁**

Run: `bash scripts/check.sh`
Expected: lint / mypy / architecture / wire / worktree / pytest 全绿。
若 architecture 报 `runtime.py` 超 863 或 `commands.py` 超 920，先拆函数再继续
（两者都只允许缩短）。

- [ ] **Step 4: Commit**

```bash
git add docs/guide/config.md docs/guide/tools-permissions.md docs/feature-map.md tests/golden/prompts
git commit -m "docs(memory): document the switch, refresh prompt goldens"
```

---

## Self-Review

**1. Spec 覆盖**：§2 目标 1（默认关）→ Task 3；目标 2（三途径与优先级）→ Task 1/2/4/5；
目标 3（存量可读）→ Task 3 的 `test_off_project_hides_entries_it_still_holds`；
目标 4（可发现提示）→ Task 6/7；§4.1 配置层 → Task 1；§4.2 运行时 → Task 2/3；
§4.3 前端与 RPC → Task 4/5/6；§4.4 UI → Task 6/7；§5 兼容 → Task 8 的 golden 说明；
§6 测试策略 → 各任务的 Step 1。

**2. Step 扫描**：每个 Step 都有可检查的结果（命令 + 期望），无 "TBD"/"适当处理"。

**3. 类型一致性**：`memory_enabled`（Runtime/UserConfig）、`memory_source`（Runtime）、
`memory`（RuntimeOptions/CLI dest）、`MEMORY_PREF`/`pref_map`/`set_project_enabled`/
`project_pref`/`resolve`/`describe`（memory_switch）在各任务间一致；
RPC 结果键 `enabled/source/entries` 在 Task 5 与 Task 7 一致。

**4. Review Focus 的测试归属**：
- 存量静默失联 → Task 3（`test_off_project_hides_entries_it_still_holds`）、Task 6、Task 7。
- pref 与 config 打架 → Task 2（`test_pref_beats_project_config`）、Task 7（来源标签）。
- 脏数据韧性 → Task 2（两个 param 测试）。
- 装配顺序 → Task 3（关闭态首轮 prompt 断言）。
- 前端遗漏 → Task 4（三态 + headless 默认关）。

**5. 比例**：计划约 400 行，实现改动估计 600-700 行（含测试），比例正常。
