# Python App SDK、具名 Subagent Profile 与 RPC `ext` 扩展端点 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 `zen-agent` 补齐面向独立发行下游产品（如 `novel-vibe-v2`、`zen-bot`）的 Python 侧 3 个正式扩展端点：声明式 `ZenAppSpec`（含独立数据目录、组合式 Prompt、`before_tool_call` 链、App 级 Skill/命令与自定义网关 `ProviderConfig` 注册刷新）、与 `AgentProfile` 同构的具名 `subagent_profiles` 注册表、以及 Host/Slot 双层 RPC `ext` / `ext_event` 命名空间。

**Architecture:** 采用声明式不可变 `ZenAppSpec` + 同构 `AgentProfile` 扩展（方案 P1），启动最早期在 `zenagent.project` 收口目录名与安全围栏；新状态通过 `RuntimeOptions.app` 与模块级 `WeakKeyDictionary` 持有，RPC 扩展路由收敛在独立模块 `zenagent/cli/rpc/ops_ext.py` 中，确保 `Runtime`、`RpcHost`、`RpcServer` 与 `cli/main.py::main` 严格不触碰 `docs/architecture/budget.json` 上限与 0 循环依赖红线。

**Tech Stack:** Python 3.11+ (`dataclasses`, `importlib.metadata`, `asyncio`, `WeakKeyDictionary`), `pytest` / `pytest-asyncio`, `mypy`, `ruff`, `scripts/check_shape.py`, `scripts/gen_rpc_ts.py`, TypeScript (`desktop/src/rpc/`).

**Spec:** `docs/superpowers/specs/2026-12-07-app-sdk-and-rpc-ext-design.md`

## Global Constraints

- **Python 版本与依赖**：Python >= 3.11，内核只依赖 `httpx`（不得引入新第三方依赖）。
- **零劫持原则**：未显式传入 `app=`、`--app <id>` 或 `ZENAGENT_APP=<id>` 时，严禁扫描/加载任何 `zenagent.apps` entry point，保持默认 `zen` 与 `~/.zenagent` 完全不变。
- **既有契约兼容**：`RuntimeOptions.system_prompt: str | None` 保持 2026-12-02 既有“全量覆盖并关闭 context/skills/memory/mode note”语义不变；`PROTOCOL_VERSION = 4` 与 `SERVER_FRAME_TYPES = {"result", "error", "event"}` 保持不变。
- **架构结构预算（`docs/architecture/budget.json`）**：
  - `zenagent.app.runtime.Runtime`：`public <= 23`, `attrs <= 68`, `wmc <= 90`（禁止新增实例属性或公开方法）。
  - `zenagent.cli.rpc.server.RpcServer`：`public <= 10`, `attrs <= 22`, `wmc <= 539`，`_handle_line` `cx <= 49`。
  - `zenagent.cli.rpc.host.RpcHost`：`public <= 4`, `attrs <= 11`, `wmc <= 266`，`_handle_line` `cx <= 32`。
  - `zenagent/cli/main.py::main`：`cx <= 34`, `lines <= 120`。
  - 全仓 0 导入循环（`cycles == []`）。
- **类型门禁**：所有新增模块及从棘轮移除的 `zenagent/app/agent_profile.py` 必须通过 `mypy zenagent`（禁止往 `pyproject.toml` 豁免名单新增条目）。
- **线缆与 CLI 契约门禁**：`tests/test_rpc_contract.py`、`tests/test_rpc_protocol.py`、`tests/test_cli_flags.py`、`tests/test_architecture_gate.py`、`scripts/check_shape.py`、`scripts/gen_rpc_ts.py --check` 全绿。

## Review Focus

1. **进程内二次切换不同目录名**：同一进程先以 `home_dir_name=".lingqi"` 初始化后再次尝试配置 `".other"` 必须抛出 `RuntimeError`（并由测试清理 helper 复位，避免测试间状态串扰）——由 Task 1 测试钉死。
2. **`before_tool_call` 异构签名串联与改参复验**：3 参异步 `PermissionBroker` 与 2 参同步下游 hook 串联时，改写后的 `args` 必须向后传递并由内核重跑 JSON Schema 校验；下游 `block: True` 必须短路且不执行工具——由 Task 4 测试钉死。
3. **子代理 `extra_tools` 越权夹带**：父会话在 `ask` 模式下，即使具名 `sub_profile.extra_tools` 强行塞入 `approval="write"` 工具或 `name="task"` 工具，必须被 `child_allowed` 天花板彻底剔除——由 Task 5 测试钉死。
4. **携带失效 `session` 调用 Host 级 `ext`**：客户端带着已关闭/未驻留的 `session` 字段调用 Host 级 `(ns, op)` 时，必须直接命中 Host handler 而非被误拒为 `session_invalid`——由 Task 6 测试钉死。
5. **Host 级 `upsert_providers` 跨新旧 Slot 生效与 `on_slot_start` 异常回滚**：`ExtHostContext.upsert_providers` 后不仅当前常驻 slot 立即可切换到新模型，后续 `project open` 新建的 slot 也必须继承；`on_slot_start` 抛异常时新建 slot 必须执行 `close()` 清理不泄露——由 Task 6 测试钉死。

---

## File Structure

- **目录收口与安全围栏（Task 1）**
  - Modify: `zenagent/project.py`（新增 `configure_app_dirs`, `reset_app_dirs`, `app_dir_name`, `project_dotdir_name`，动态 `zenagent_home` / `project_config_path` / `project_mcp_path`）
  - Modify: `zenagent/settings.py`, `zenagent/mcp/config.py`, `zenagent/plugins/discovery.py`, `zenagent/skills.py`, `zenagent/templates.py`, `zenagent/context_files.py`, `zenagent/agent/memory_store.py`, `zenagent/update_check.py`, `zenagent/cli/keybindings.py`, `zenagent/cli/tui/history.py`, `zenagent/browser/profile.py`（统一改调 `project.zenagent_home()` / `project.project_dotdir_name()`）
  - Modify: `zenagent/app/safety.py`, `zenagent/tools/sandbox.py`（受保护目录动态纳入 `project.app_dir_name()`）
  - Test: `tests/test_app_home_dirs.py`
- **App Spec 与 Profile 模型（Task 2）**
  - Modify: `zenagent/app/agent_profile.py`（新增 `PromptBuildContext` 与同构扩展字段，移出 mypy 棘轮）
  - Create: `zenagent/app/app_spec.py`（`AppCommandSpec`, `ExtRpcError`, `ExtHostContext`, `ExtSlotContext`, `ZenAppSpec`, `load_app_spec`, `resolve_app_spec`）
  - Modify: `zenagent/app/runtime_types.py`（`RuntimeOptions.app`）, `zenagent/cli/flags.py`（`--app` 加入 `SHARED_FLAGS`）, `pyproject.toml`（移除 `zenagent.app.agent_profile` mypy 豁免）
  - Test: `tests/test_app_spec.py`
- **自定义网关与多协议 Catalog（Task 3）**
  - Modify: `zenagent/config.py`（`_parse_custom_providers` 放宽顶层 `adapter` / `api_key_env`）, `zenagent/app/support.py`（`api_key_for` 支持 `api_key_env == ""` 返回 `""`，`resolve_task_model` 改用 `is None`）, `zenagent/app/models.py`（`apply_model_switch` 改用 `is None`）, `zenagent/app/runtime_assembly.py`（合并 `app.providers`、缺 key 改用 `is None`、`stream_fn` 默认回落 `app.stream_fn`）, `zenagent/app/runtime.py`（`reload_api_key` 兼容空 key 网关）
  - Test: `tests/test_custom_gateway_providers.py`
- **组合式装配管线（Task 4）**
  - Modify: `zenagent/prompts/__init__.py`（`PromptContext.base_prompt_override`）, `zenagent/app/embedding.py`（支持 `system_prompt_builder`）, `zenagent/app/permissions.py`（`compose_before_tool_call`）, `zenagent/app/skills_recompose.py`（`effective_skill_roots`, `_ALL_SESSION_SKILLS`, `all_session_skills`, `skill_filter`）, `zenagent/app/runtime_assembly.py`, `zenagent/app/runtime.py`（`_prompt_with_mode` / `set_mode`）, `zenagent/app/commands.py`, `zenagent/app/bootstrap.py`
  - Test: `tests/test_app_runtime_assembly.py`
- **具名 Subagent Profile 注册表（Task 5）**
  - Modify: `zenagent/tools/task.py`, `zenagent/agent/subagents_runtime.py`, `zenagent/app/runtime_assembly.py`
  - Test: `tests/test_subagent_profiles.py`
- **双层 RPC `ext` / `ext_event` 与 CLI 激活（Task 6）**
  - Create: `zenagent/cli/rpc/ops_ext.py`（Host/Slot 扩展路由、上下文、provider 缓存同步、生命周期 helper）
  - Modify: `zenagent/cli/rpc/ops_browser.py`（`dispatch_server_ext_op` 转交 `"ext"`）, `zenagent/cli/rpc/server.py`, `zenagent/cli/rpc/host.py`, `zenagent/cli/rpc/slot.py`, `zenagent/cli/rpc/cli.py`, `zenagent/cli/main.py`
  - Modify: `zenagent/cli/rpc/protocol/_chat.py`, `zenagent/cli/rpc/protocol/_host.py`, `desktop/src/rpc/types.ts`, `desktop/src/rpc/types-events.ts`, `desktop/src/rpc/wire.gen.ts`
  - Test: `tests/test_rpc_ext.py`

---

### Task 1: 全仓 `.zenagent` 数据目录收口与安全/沙箱围栏同步

**Files:**
- Modify: `zenagent/project.py:50-125`
- Modify: `zenagent/settings.py:50-65`, `zenagent/mcp/config.py:40-55`, `zenagent/plugins/discovery.py:10-25`
- Modify: `zenagent/skills.py:340-365`, `zenagent/templates.py:95-110`, `zenagent/context_files.py:25-62`, `zenagent/agent/memory_store.py:35-45,100-140`
- Modify: `zenagent/update_check.py:70-80`, `zenagent/cli/keybindings.py:30-42`, `zenagent/cli/tui/history.py:12-24`, `zenagent/browser/profile.py:1-40`
- Modify: `zenagent/app/safety.py:55-145`, `zenagent/tools/sandbox.py:58-75,340-360,460-475`
- Test: `tests/test_app_home_dirs.py`

**Interfaces:**
- Consumes: 现有 `zenagent.project.zenagent_home` 及 `safety`/`sandbox` 路径判定函数。
- Produces:
  - `zenagent.project.configure_app_dirs(home_dir_name: str = ".zenagent", project_dir_name: str | None = None) -> None`（单进程二次配置不同目录名时抛 `RuntimeError`）
  - `zenagent.project.reset_app_dirs() -> None`（仅供测试清理复位回 `".zenagent"`）
  - `zenagent.project.app_dir_name() -> str`
  - `zenagent.project.project_dotdir_name() -> str`
  - `zenagent.skills.default_skill_roots(cwd: Path, *, include_shared: bool = True) -> list[Path]`

- [ ] **Step 1: Write the failing tests in `tests/test_app_home_dirs.py`**

```python
from pathlib import Path
import pytest
from zenagent import context_files, project, settings, skills, templates
from zenagent.agent.memory_store import MemoryStore
from zenagent.app import safety
from zenagent.mcp import config as mcp_config
from zenagent.plugins import discovery as plugin_discovery


def test_configure_app_dirs_redirects_all_state_and_project_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    try:
        project.configure_app_dirs(".lingqi")
        assert project.app_dir_name() == ".lingqi"
        assert project.project_dotdir_name() == ".lingqi"
        assert project.zenagent_home() == tmp_path / ".lingqi"
        assert settings.settings_path() == tmp_path / ".lingqi" / "settings.json"
        assert settings.config_path() == tmp_path / ".lingqi" / "config.toml"
        assert mcp_config.global_mcp_path() == tmp_path / ".lingqi" / "mcp.json"
        assert plugin_discovery.installed_plugins_dir() == tmp_path / ".lingqi" / "plugins" / "installed"
        repo = tmp_path / "book"
        (repo / ".git").mkdir(parents=True)
        assert project.project_config_path(repo) == repo / ".lingqi" / "config.toml"
        assert project.project_mcp_path(repo) == repo / ".lingqi" / "mcp.json"
        assert MemoryStore(repo).root == repo / ".lingqi" / "memory"
        roots_no_shared = skills.default_skill_roots(repo, include_shared=False)
        assert roots_no_shared == [repo / ".lingqi" / "skills", tmp_path / ".lingqi" / "skills"]
        assert templates.default_template_roots(repo) == [
            repo / ".lingqi" / "commands",
            tmp_path / ".lingqi" / "commands",
        ]
        (repo / ".lingqi").mkdir(parents=True, exist_ok=True)
        (repo / ".lingqi" / "AGENTS.md").write_text("novel rules", encoding="utf-8")
        assert context_files.discover_context_files(repo) == [repo / ".lingqi" / "AGENTS.md"]
    finally:
        project.reset_app_dirs()


def test_configure_app_dirs_rejects_conflicting_reconfigure():
    try:
        project.configure_app_dirs(".lingqi")
        project.configure_app_dirs(".lingqi")  # idempotent
        with pytest.raises(RuntimeError):
            project.configure_app_dirs(".other")
    finally:
        project.reset_app_dirs()


def test_app_home_dir_is_protected_by_safety_and_readable_for_skills(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    try:
        project.configure_app_dirs(".lingqi")
        repo = tmp_path / "book"
        repo.mkdir()
        secret = tmp_path / ".lingqi" / "settings.json"
        skill_doc = tmp_path / ".lingqi" / "skills" / "plot" / "SKILL.md"
        assert safety.classify_write_path(secret, cwd=repo) == "protected"
        assert safety.classify_read_path(secret, cwd=repo) == "protected"
        assert safety.classify_read_path(skill_doc, cwd=repo) == "outside"
    finally:
        project.reset_app_dirs()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_app_home_dirs.py -v`
Expected: FAIL (`AttributeError: module 'zenagent.project' has no attribute 'configure_app_dirs'`)

- [ ] **Step 3: Implement dynamic app directory configuration and migrate hardcoded `.zenagent` sites**

1. 在 `zenagent/project.py` 增加模块级 `_HOME_DIR_NAME = ".zenagent"`、`_PROJECT_DIR_NAME = ".zenagent"` 及 `_DIRS_CONFIGURED = False`，实现 `configure_app_dirs(home_dir_name=".zenagent", project_dir_name=None)`（校验单段以 `.` 开头、长度 >= 2、不含 `/`、`\`、空格、`..`；若已配置且目标值与当前不一致则抛 `RuntimeError`）、`reset_app_dirs()`、`app_dir_name()`、`project_dotdir_name()`；更新 `zenagent_home()`、`project_config_path()`、`project_mcp_path()` 使用动态值。
2. 将 `settings.py`、`mcp/config.py`、`plugins/discovery.py`、`skills.py`（增加 `include_shared: bool = True` 参数）、`templates.py`、`context_files.py`、`agent/memory_store.py`（`MemoryStore.__init__` 默认目录改为 `Path(root) / project.project_dotdir_name() / "memory"`，保留 `MEMORY_DIR` 常量向后兼容）、`update_check.py`、`cli/keybindings.py`、`cli/tui/history.py`、`browser/profile.py` 中的 `Path.home() / ".zenagent"` 与 `".zenagent"` 改为调用 `project.zenagent_home()` / `project.project_dotdir_name()`。
3. 在 `zenagent/app/safety.py` 与 `zenagent/tools/sandbox.py` 中，将受保护目录计算函数改为动态包含 `{".zenagent", project.app_dir_name()}`，并将 `zenagent_home()` 下的 `_READABLE_ZENAGENT_SUBDIRS`（`skills`, `commands`, `agents`, `themes`）同步对当前 `project.app_dir_name()` 生效。

- [ ] **Step 4: Run tests to verify pass and no regressions**

Run: `pytest tests/test_app_home_dirs.py tests/test_safety.py tests/test_sandbox.py tests/test_skills.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/project.py zenagent/settings.py zenagent/mcp/config.py zenagent/plugins/discovery.py zenagent/skills.py zenagent/templates.py zenagent/context_files.py zenagent/agent/memory_store.py zenagent/update_check.py zenagent/cli/keybindings.py zenagent/cli/tui/history.py zenagent/browser/profile.py zenagent/app/safety.py zenagent/tools/sandbox.py tests/test_app_home_dirs.py
git commit -m "feat(project): centralize app home/project dirs and protect custom app homes"
```

---

### Task 2: `AgentProfile` 同构扩展、`ZenAppSpec` 定义与 `entry_points` 按需激活

**Files:**
- Modify: `zenagent/app/agent_profile.py:1-45`
- Create: `zenagent/app/app_spec.py`
- Modify: `zenagent/app/runtime_types.py:20-85`
- Modify: `zenagent/cli/flags.py:24-55,130-198`
- Modify: `pyproject.toml:95-105`（移除 `zenagent.app.agent_profile` 的 mypy 豁免）
- Test: `tests/test_app_spec.py`

**Interfaces:**
- Consumes: Task 1 的目录名校验规则。
- Produces:
  - `zenagent.app.agent_profile.PromptBuildContext(cwd: Path, root: Path, tool_names: tuple[str, ...], mode: str, profile_id: str, is_subagent: bool = False)`
  - 扩展后的 `zenagent.app.agent_profile.AgentProfile`（新增 `description`, `system_prompt_builder`, `skill_filter`, `model_override`, `thinking_override`, `before_tool_call`）
  - `zenagent.app.app_spec`: `AppCommandSpec`, `ExtRpcError(code: str, message: str, params: dict[str, str] | None = None)`, `ExtHostContext`（Protocol）, `ExtSlotContext`（Protocol）, `ZenAppSpec`, `load_app_spec(app_id: str) -> ZenAppSpec`, `resolve_app_spec(*, explicit: ZenAppSpec | None = None, cli_app: str | None = None, env: Mapping[str, str] | None = None) -> ZenAppSpec | None`
  - `RuntimeOptions.app: ZenAppSpec | None = None`
  - CLI 共享参数 `--app`（列入 `SHARED_FLAGS`）

- [ ] **Step 1: Write the failing tests in `tests/test_app_spec.py`**

```python
from importlib.metadata import EntryPoint
import pytest
from zenagent.app.agent_profile import AgentProfile, PromptBuildContext
from zenagent.app.app_spec import ZenAppSpec, load_app_spec, resolve_app_spec


def test_app_spec_validates_invariants():
    # valid spec
    spec = ZenAppSpec(
        id="lingqi",
        name="Lingqi AI",
        home_dir_name=".lingqi",
        subagent_profiles=(AgentProfile(id="outliner", description="Plan outline"),),
        rpc_host_handlers={"lingqi.auth": {"status": lambda ctx, p: {}}},
        rpc_slot_handlers={"lingqi.doc": {"tree": lambda ctx, p: {}}},
    )
    assert spec.effective_project_dir_name == ".lingqi"
    assert "outliner" in spec.subagent_profile_map

    # duplicate (ns, op) across host & slot rejected
    with pytest.raises(ValueError, match="both host and slot"):
        ZenAppSpec(
            id="dup",
            name="Dup",
            rpc_host_handlers={"ns": {"op": lambda ctx, p: {}}},
            rpc_slot_handlers={"ns": {"op": lambda ctx, p: {}}},
        )

    # bad home_dir_name rejected
    with pytest.raises(ValueError):
        ZenAppSpec(id="bad", name="Bad", home_dir_name="no-dot")
    with pytest.raises(ValueError):
        ZenAppSpec(id="bad2", name="Bad2", home_dir_name="../escape")

    # duplicate subagent id rejected
    with pytest.raises(ValueError):
        ZenAppSpec(
            id="dup-sub",
            name="DupSub",
            subagent_profiles=(AgentProfile(id="a"), AgentProfile(id="a")),
        )


def test_resolve_app_spec_never_hijacks_without_explicit_selector(monkeypatch):
    called = []
    def _boom_eps(**kwargs):
        called.append(kwargs)
        return []
    monkeypatch.setattr("zenagent.app.app_spec.entry_points", _boom_eps)
    assert resolve_app_spec(explicit=None, cli_app=None, env={}) is None
    assert called == []  # zero entry_points scan when no app requested


def test_resolve_app_spec_precedence_and_entry_point_factory(monkeypatch):
    explicit_spec = ZenAppSpec(id="direct", name="Direct")
    ep_spec = ZenAppSpec(id="lingqi", name="Lingqi", home_dir_name=".lingqi")

    class _FakeEP:
        name = "lingqi"
        def load(self):
            return lambda: ep_spec

    monkeypatch.setattr("zenagent.app.app_spec.entry_points", lambda *, group: [_FakeEP()])
    assert resolve_app_spec(explicit=explicit_spec, cli_app="lingqi", env={"ZENAGENT_APP": "lingqi"}) is explicit_spec
    assert resolve_app_spec(cli_app="lingqi", env={}) is ep_spec
    assert resolve_app_spec(env={"ZENAGENT_APP": "lingqi"}) is ep_spec
    with pytest.raises(LookupError, match="missing-app"):
        load_app_spec("missing-app")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_app_spec.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'zenagent.app.app_spec'`)

- [ ] **Step 3: Implement `AgentProfile` extensions, `zenagent/app/app_spec.py`, `RuntimeOptions.app`, and `--app` flag**

1. 在 `zenagent/app/agent_profile.py` 新增 `PromptBuildContext` 与 6 个扩展字段，补齐完整类型注解，并从 `pyproject.toml` 的 `[[tool.mypy.overrides]]` 中移除 `"zenagent.app.agent_profile"`。
2. 创建 `zenagent/app/app_spec.py`（纯叶模块，仅 `TYPE_CHECKING` 导入 `AppServices`/`Runtime`/`ChatController`/`ProviderConfig`/`StreamFn`，保证 0 循环依赖）：实现 `AppCommandSpec`、`ExtRpcError`、`ExtHostContext` / `ExtSlotContext`（结构化 `Protocol`）、`ZenAppSpec`（含 `__post_init__` 全部校验、`effective_project_dir_name` 属性、`subagent_profile_map` 只读属性）、`load_app_spec(app_id)` 与 `resolve_app_spec(...)`。
3. 在 `zenagent/app/runtime_types.py` 的 `RuntimeOptions` 中增加 `app: ZenAppSpec | None = None`。
4. 在 `zenagent/cli/flags.py` 的 `SHARED_FLAGS` 与 `add_runtime_flags` 中加入 `--app`（`default=None`，`metavar="APP_ID"`）。

- [ ] **Step 4: Run tests and type checks**

Run: `pytest tests/test_app_spec.py tests/test_agent_profile.py tests/test_cli_flags.py -v && mypy zenagent/app/agent_profile.py zenagent/app/app_spec.py`
Expected: PASS and 0 mypy errors

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/agent_profile.py zenagent/app/app_spec.py zenagent/app/runtime_types.py zenagent/cli/flags.py pyproject.toml tests/test_app_spec.py
git commit -m "feat(app): add ZenAppSpec, isomorphic AgentProfile extensions, and --app flag"
```

---

### Task 3: 自定义网关 `ProviderConfig` 注册、免静态 Key 放行与 `[providers.custom.<id>]` 多协议 `adapter`

**Files:**
- Modify: `zenagent/config.py:272-325`
- Modify: `zenagent/app/support.py:73-79,104-129`
- Modify: `zenagent/app/models.py:107-124`
- Modify: `zenagent/app/runtime_assembly.py:180-220,316-348,412-461`
- Modify: `zenagent/app/runtime.py:319-334`
- Test: `tests/test_custom_gateway_providers.py`

**Interfaces:**
- Consumes: Task 2 的 `ZenAppSpec.providers`、`ZenAppSpec.stream_fn`、`RuntimeOptions.app`。
- Produces:
  - `zenagent.config._parse_custom_providers` 支持顶层省略/空 `adapter` 与空 `api_key_env`，由 `model_from_mapping` 强制 per-model `adapter`。
  - `zenagent.app.support.api_key_for(catalog, model) -> str | None`：当 `provider.api_key_env == ""` 时返回 `""`（非 `None`）；缺 key 判定统一为 `is None`。
  - `zenagent.app.runtime_assembly.apply_app_providers(catalog, app, *, runtime_overrides=None) -> dict[str, ProviderConfig]`（供 Task 6 `upsert_providers` 复用）。

- [ ] **Step 1: Write the failing tests in `tests/test_custom_gateway_providers.py`**

```python
from pathlib import Path
import pytest
from zenagent.app.app_spec import ZenAppSpec
from zenagent.app.models import ModelManager
from zenagent.app.runtime import Runtime, RuntimeOptions
from zenagent.app.support import api_key_for, resolve_task_model
from zenagent.config import load_user_config
from zenagent.providers.catalog import Model, ProviderConfig
from zenagent.providers.compat import CompatFlags
from zenagent.types import Cost


def test_custom_provider_allows_per_model_adapter_and_empty_api_key_env(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        """
[providers.custom.gateway]
name = "Multi Gateway"
base_url = "https://gw.example/v1"
api_key_env = ""

[[providers.custom.gateway.models]]
id = "claude-sonnet"
adapter = "anthropic-messages"
context_window = 200000
max_tokens = 8192
reasoning = true

[[providers.custom.gateway.models]]
id = "deepseek-chat"
adapter = "openai-completions"
context_window = 128000
max_tokens = 8192
reasoning = false
""",
        encoding="utf-8",
    )
    cfg = load_user_config(cfg_file)
    gw = cfg.custom_providers["gateway"]
    assert gw.adapter == ""
    assert gw.api_key_env == ""
    assert [m.api for m in gw.models] == ["anthropic-messages", "openai-completions"]


def test_custom_provider_missing_both_top_and_model_adapter_fails(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        """
[providers.custom.badgw]
base_url = "https://gw.example/v1"
[[providers.custom.badgw.models]]
id = "m1"
context_window = 8192
max_tokens = 2048
reasoning = false
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="adapter"):
        load_user_config(cfg_file)


async def test_app_providers_and_empty_key_env_allow_boot_switch_and_task_resolve(tmp_path):
    model = Model(
        id="lingqi-pro",
        provider="lingqi",
        api="openai-completions",
        base_url="https://api.lingqi.invalid/v1",
        context_window=128000,
        max_tokens=4096,
        reasoning=False,
        cost=Cost(),
        compat=CompatFlags(),
    )
    provider = ProviderConfig(
        id="lingqi", name="Lingqi Cloud", base_url=model.base_url,
        api_key_env="", adapter="", models=[model],
    )
    spec = ZenAppSpec(id="lingqi", name="Lingqi", providers=(provider,))
    rt = await Runtime.bootstrap(
        RuntimeOptions(root=tmp_path, app=spec, model_id="lingqi/lingqi-pro"),
        stream_fn=lambda *a, **kw: None,
        allow_missing_key=False,
    )
    try:
        assert api_key_for(rt.catalog, model) == ""
        assert rt.missing_api_key is None
        mm = ModelManager(rt)
        lingqi_entry = next(e for e in mm.entries() if e.provider == "lingqi")
        assert lingqi_entry.available is True
        assert mm.switch("lingqi/lingqi-pro").ok is True
        resolved_model, resolved_key = resolve_task_model(rt.catalog, "lingqi/lingqi-pro")
        assert resolved_model.id == "lingqi-pro" and resolved_key == ""
    finally:
        await rt.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_custom_gateway_providers.py -v`
Expected: FAIL (`providers.custom.gateway.adapter must be a non-empty string` / `missing_key`)

- [ ] **Step 3: Implement multi-protocol custom providers, `api_key_env == ""` pass-through, and `app.providers` / `app.stream_fn` wiring**

1. `zenagent/config.py::_parse_custom_providers`：`base_url` 保持必填非空字符串；`adapter = table.get("adapter", "")`（提供时必须为 `str`，允许 `""` 交由 `model_from_mapping` 校验每个 model 自带 `adapter`）；`api_key_env = table.get("api_key_env", "")`（提供时必须为 `str`，允许 `""`）。
2. `zenagent/app/support.py`：`api_key_for` 在 `provider.api_key_env == ""` 时返回 `""`；`resolve_task_model` 将 `if not key:` 改为 `if key is None:`。
3. `zenagent/app/models.py::apply_model_switch`：将 `if not api_key:` 改为 `if api_key is None:`。
4. `zenagent/app/runtime_assembly.py`：新增 `apply_app_providers(catalog, app)` 并在 `load_catalog()` 之后、`apply_user_config()` 之前合并 `app.providers`；`_resolve_model_and_gate` 将 `api_key` 缺失检查改为 `if api_key is None:`（显式 `options.api_key` 仍优先）；模型选择优先级补入 `options.model_id` > `user_config.default_model` > `profile.model_override` > `resolve_model(..., None)`；思考深度补入 `options.thinking` > `profile.thinking_override` > `"high" if model.reasoning else "off"`；`assemble` 中 `effective_stream_fn = stream_fn if stream_fn is not None else (options.app.stream_fn if options.app else None)`。
5. `zenagent/app/runtime.py::reload_api_key`：将 `if not api_key:` 改为 `if api_key is None:`。

- [ ] **Step 4: Run tests**

Run: `pytest tests/test_custom_gateway_providers.py tests/test_config.py tests/test_models.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/config.py zenagent/app/support.py zenagent/app/models.py zenagent/app/runtime_assembly.py zenagent/app/runtime.py tests/test_custom_gateway_providers.py
git commit -m "feat(providers): support App providers, empty api_key_env, and per-model custom adapters"
```

---

### Task 4: 组合式 System Prompt、`before_tool_call` 责任链、App 级 `skill_roots`/`skill_filter` 与斜杠命令

**Files:**
- Modify: `zenagent/prompts/__init__.py:64-92,142-175`
- Modify: `zenagent/app/embedding.py:24-60`
- Modify: `zenagent/app/permissions.py`（末尾新增 `compose_before_tool_call` 并加入 `__all__`）
- Modify: `zenagent/app/skills_recompose.py:49-54,123-245`
- Modify: `zenagent/app/runtime_assembly.py:175-190,260-345,420-450`
- Modify: `zenagent/app/runtime.py:279-318`
- Modify: `zenagent/app/commands.py`（`build_default_commands` 末尾注册 `app.commands`）
- Modify: `zenagent/app/bootstrap.py:84-126`
- Test: `tests/test_app_runtime_assembly.py`

**Interfaces:**
- Consumes: Task 1 `configure_app_dirs` & `default_skill_roots(..., include_shared=...)`；Task 2 `ZenAppSpec` & `AgentProfile` & `PromptBuildContext`。
- Produces:
  - `zenagent.app.permissions.compose_before_tool_call(*hooks: Callable | None) -> Callable | None`
  - `zenagent.app.skills_recompose.effective_skill_roots(runtime: RuntimeLike) -> list[Path]`
  - `zenagent.app.skills_recompose.all_session_skills(runtime: RuntimeLike) -> list[Any]`（读模块级 `WeakKeyDictionary`，不给 `Runtime` 新增属性）
  - `zenagent.prompts.PromptContext.base_prompt_override: str | None = None`

- [ ] **Step 1: Write the failing tests in `tests/test_app_runtime_assembly.py`**

```python
from pathlib import Path
from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.app.agent_profile import AgentProfile, PromptBuildContext
from zenagent.app.app_spec import AppCommandSpec, ZenAppSpec
from zenagent.app.bootstrap import prepare
from zenagent.app.command_types import CommandResult
from zenagent.app.permissions import compose_before_tool_call
from zenagent.app.runtime import Runtime, RuntimeOptions
from zenagent.app.skills_recompose import all_session_skills
from zenagent.types import TextContent, ToolCall


def test_compose_before_tool_call_blocks_and_rewrites_args():
    seen = []
    async def first(call, args, tool):
        seen.append(("first", dict(args)))
        return {"args": {**args, "x": args["x"] + 1}}
    def second(call, args):
        seen.append(("second", dict(args)))
        if args["x"] > 10:
            return {"block": True, "reason": "too large"}
        return {"args": {**args, "tag": "ok"}}

    chained = compose_before_tool_call(first, second)
    assert chained is not None
    import asyncio
    call = ToolCall(id="c1", name="demo", arguments={"x": 1})
    res_ok = asyncio.run(chained(call, {"x": 1}, None, None))
    assert res_ok == {"args": {"x": 2, "tag": "ok"}}
    res_block = asyncio.run(chained(call, {"x": 10}, None, None))
    assert res_block == {"block": True, "reason": "too large"}


async def test_prompt_builder_keeps_skills_and_updates_on_mode_switch_without_coding_notes(tmp_path):
    skill_dir = tmp_path / "app_skills" / "plot-craft"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: plot-craft\ndescription: Story outline craft\n---\nPlot rules.", encoding="utf-8")
    hidden_dir = tmp_path / "app_skills" / "sub-only"
    hidden_dir.mkdir(parents=True)
    (hidden_dir / "SKILL.md").write_text("---\nname: sub-only\ndescription: Only for subagent\n---\nSecret.", encoding="utf-8")

    def build_base(ctx: PromptBuildContext) -> str:
        return f"NOVEL_BASE mode={ctx.mode} tools={','.join(ctx.tool_names)}"

    profile = AgentProfile(
        id="novelist",
        tools_allow=("read_skill",),
        system_prompt_builder=build_base,
        skill_filter=lambda s: s.name == "plot-craft",
    )
    async def cmd_outline(services, arg: str) -> CommandResult:
        return CommandResult(message=f"outline:{arg}")

    spec = ZenAppSpec(
        id="novel-test",
        name="Novel",
        include_shared_agent_skills=False,
        main_profile=profile,
        skill_roots=(tmp_path / "app_skills",),
        commands=(AppCommandSpec(name="outline", description="Show outline", handler=cmd_outline),),
    )
    prepared = await prepare(RuntimeOptions(root=tmp_path, app=spec), stream_fn=lambda *a, **kw: None, allow_missing_key=True)
    try:
        rt = prepared.runtime
        assert "NOVEL_BASE mode=ask" in rt.agent.system_prompt
        assert "plot-craft" in rt.agent.system_prompt
        assert "sub-only" not in rt.agent.system_prompt
        assert {s.name for s in all_session_skills(rt)} >= {"plot-craft", "sub-only"}
        rt.set_mode("plan")
        assert "NOVEL_BASE mode=plan" in rt.agent.system_prompt
        assert "PLAN MODE: you are in read-only plan mode" not in rt.agent.system_prompt
        rt.refresh_skills()
        assert [s.name for s in rt.skills] == ["plot-craft"]
        res = await prepared.commands.dispatch("outline", "ch1")
        assert res.message == "outline:ch1"
    finally:
        await prepared.runtime.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_app_runtime_assembly.py -v`
Expected: FAIL (`ImportError: cannot import name 'compose_before_tool_call'`)

- [ ] **Step 3: Implement composable prompt builder, hook chain, skill roots/filter, and App commands**

1. `zenagent/prompts/__init__.py`：`PromptContext` 新增 `base_prompt_override: str | None = None`；`compose_system` 在 `ctx.system_override is None and ctx.base_prompt_override is not None` 时使用 `base_prompt_override` 生成 `RenderedBlock(id="app_base", cache_class="stable", ...)` 并继续执行后续 context / skills / memory / extensions 拼接。
2. `zenagent/app/embedding.py::build_prompt`：若 `override is None` 且 `runtime.profile.system_prompt_builder is not None`，调用 `system_prompt_builder(PromptBuildContext(...))` 传入 `base_prompt_override`；保留 `options.system_prompt` 分支 100% 不变。
3. `zenagent/app/runtime.py`：`_prompt_with_mode()` 在 `self.profile.system_prompt_builder is not None` 时不追加 coding 专属 `mode_prompt_note`；`set_mode()` 在 `self.profile.system_prompt_builder is not None` 时调用 `self._base_prompt = self._build_prompt(self._base_tools)` 刷新带最新 `mode` 的提示词（不新增 `Runtime` 属性/公开方法）。
4. `zenagent/app/permissions.py`：实现 `compose_before_tool_call(*hooks)`（兼容 2/3/4 参 `_hook_accepts` 与 `_maybe_await`，短路 `block: True`，向后传递改写后的 `args`）。
5. `zenagent/app/skills_recompose.py`：新增 `_ALL_SESSION_SKILLS: WeakKeyDictionary[Any, list[Any]] = WeakKeyDictionary()`、`all_session_skills(runtime)`、`effective_skill_roots(runtime)`；`active_skills` 后先存入 `_ALL_SESSION_SKILLS[runtime]`，再按 `runtime.profile.skill_filter` 过滤赋给 `runtime.skills`；`refresh_skills` 与 `rediscover` 均走 `effective_skill_roots` + 过滤。
6. `zenagent/app/bootstrap.py` & `zenagent/app/runtime_assembly.py`：在 `prepare` / `assemble` 早期调用 `project.configure_app_dirs`（当 `options.app` 非空），若调用方未显式覆写 `profile` 则采用 `options.app.main_profile`；`Agent(...)` 的 `before_tool_call` 使用 `compose_before_tool_call(gate.before_tool_call, runtime.profile.before_tool_call)`；`zenagent/app/commands.py::build_default_commands` 遍历 `app.commands` 注册进 `CommandRegistry`。

- [ ] **Step 4: Run tests**

Run: `pytest tests/test_app_runtime_assembly.py tests/test_embedding_host.py tests/test_runtime_profile_assembly.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/prompts/__init__.py zenagent/app/embedding.py zenagent/app/permissions.py zenagent/app/skills_recompose.py zenagent/app/runtime_assembly.py zenagent/app/runtime.py zenagent/app/commands.py zenagent/app/bootstrap.py tests/test_app_runtime_assembly.py
git commit -m "feat(app): wire composable prompt builder, before_tool_call chain, app skills and commands"
```

---

### Task 5: 具名 Subagent Profile 注册表与权限天花板

**Files:**
- Modify: `zenagent/tools/task.py:112-460`
- Modify: `zenagent/agent/subagents_runtime.py:60-100`
- Modify: `zenagent/app/runtime_assembly.py:134-165,305-315`
- Test: `tests/test_subagent_profiles.py`

**Interfaces:**
- Consumes: Task 2 `AgentProfile` / `PromptBuildContext` / `ZenAppSpec.subagent_profiles`；Task 4 `compose_before_tool_call` / `all_session_skills`。
- Produces:
  - `build_task_tool(..., subagent_profiles: Mapping[str, AgentProfile] | None = None, session_skills: Callable[[], Sequence[Any]] | None = None, main_before_tool_call: Callable | None = None, root: Path | Callable[[], Path] | None = None, max_skill_body_bytes: int | None = None)`
  - `task` 工具在 `subagent_profiles` 非空时动态暴露 `profile` 参数（含 `enum` 与描述）；在 `details` 中记录 `"profile": sub_profile.id`。
  - `runtime_assembly._load_contributions` 中构建 `runtime.task_tool` 条件为 `scaffold or bool(app and app.subagent_profiles)`。

- [ ] **Step 1: Write the failing tests in `tests/test_subagent_profiles.py`**

```python
from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.app.agent_profile import AgentProfile, PromptBuildContext
from zenagent.app.app_spec import ZenAppSpec
from zenagent.app.runtime import Runtime, RuntimeOptions
from zenagent.types import TextContent


async def test_named_subagent_profile_prompt_skills_hook_and_ceiling(tmp_path):
    skill_dir = tmp_path / "skills" / "continuity"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: continuity\ndescription: Check plot holes\n---\nCheck.", encoding="utf-8")

    write_extra = AgentTool(
        name="delete_doc", description="Delete doc", parameters={"type": "object", "properties": {}},
        approval="write", execute=lambda *a: ToolResultAgent(content=[TextContent(text="deleted")]),
    )
    fake_task = AgentTool(
        name="task", description="Forbidden recursion", parameters={"type": "object", "properties": {}},
        approval="read", execute=lambda *a: ToolResultAgent(content=[TextContent(text="nope")]),
    )
    read_extra = AgentTool(
        name="lookup_outline", description="Read outline", parameters={"type": "object", "properties": {}},
        approval="read", execute=lambda *a: ToolResultAgent(content=[TextContent(text="outline-ok")]),
    )

    captured_child = {}
    async def fake_stream(model, messages, tools, options):
        captured_child["system"] = messages[0].content
        captured_child["tools"] = [t.name for t in tools]
        from tests.test_rpc_contract import _ok_stream
        async for ev in _ok_stream()(model, messages, tools, options):
            yield ev

    sub = AgentProfile(
        id="continuity_checker",
        description="Checks story continuity",
        tools_allow=("read_skill",),
        extra_tools=(read_extra, write_extra, fake_task),
        system_prompt_builder=lambda ctx: f"SUB_PROMPT:{ctx.profile_id}:{ctx.is_subagent}",
        skill_filter=lambda s: s.name == "continuity",
    )
    restricted_no_skill = AgentProfile(
        id="plain_reader",
        description="Read only without skills",
        tools_allow=("lookup_outline",),
        extra_tools=(read_extra,),
    )
    spec = ZenAppSpec(
        id="lingqi",
        name="Lingqi",
        coding_scaffolding_default=False,
        include_shared_agent_skills=False,
        skill_roots=(tmp_path / "skills",),
        subagent_profiles=(sub, restricted_no_skill),
    )
    rt = await Runtime.bootstrap(
        RuntimeOptions(root=tmp_path, app=spec, mode="ask", coding_scaffolding=False),
        stream_fn=fake_stream,
        allow_missing_key=True,
    )
    try:
        assert rt.task_tool is not None  # decoupled from coding_scaffolding when subagent_profiles non-empty
        assert "profile" in rt.task_tool.parameters["properties"]

        # 1) unknown profile -> invalid_arguments
        bad = await rt.task_tool.execute("c0", {"prompt": "hi", "profile": "ghost"})
        assert bad.is_error and bad.error_kind == "invalid_arguments"

        # 2) continuity_checker in ask mode: delete_doc & task stripped by ceiling, read_skill allowed
        res = await rt.task_tool.execute("c1", {"prompt": "check ch1", "profile": "continuity_checker"})
        assert not res.is_error
        assert res.details["profile"] == "continuity_checker"
        assert "SUB_PROMPT:continuity_checker:True" in captured_child["system"]
        assert "continuity" in captured_child["system"]
        assert "lookup_outline" in captured_child["tools"]
        assert "read_skill" in captured_child["tools"]
        assert "delete_doc" not in captured_child["tools"]
        assert "task" not in captured_child["tools"]

        # 3) plain_reader omits read_skill from tools_allow -> no read_skill & no <skills> block
        res2 = await rt.task_tool.execute("c2", {"prompt": "read", "profile": "plain_reader"})
        assert not res2.is_error
        assert "read_skill" not in captured_child["tools"]
        assert "continuity" not in captured_child["system"]
    finally:
        await rt.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_subagent_profiles.py -v`
Expected: FAIL (`rt.task_tool is None` / `profile` not supported)

- [ ] **Step 3: Implement named subagent profile dispatch and capability ceiling**

1. `zenagent/app/runtime_assembly.py`：
   - `_load_contributions` 中将 `if scaffold:` 构建 `task_tool` 改为 `if scaffold or bool(options.app and options.app.subagent_profiles):`；
   - `_build_task_tool` 透传 `subagent_profiles=options.app.subagent_profile_map if options.app else None`、`session_skills=lambda: all_session_skills(runtime)`、`main_before_tool_call=runtime.profile.before_tool_call`、`root=lambda: runtime.root`、`max_skill_body_bytes=runtime.limits.max_body_bytes`。
2. `zenagent/tools/task.py`：
   - 当 `subagent_profiles` 非空时动态往 `parameters["properties"]` 增加 `"profile"`（带 `enum` 与各角色 `id: description` 说明）；为空时保持 schema 零变化。
   - `execute()` 解析 `args.get("profile")`：非空则查表，未命中返回 `is_error=True, error_kind="invalid_arguments"`；命中则按 Spec §5.4.2 严格顺序装配：
     - `allow_skill_tool = sub_profile.skills and (sub_profile.tools_allow is None or "read_skill" in sub_profile.tools_allow)`；
     - `tools_allow` 收窄 → 合并 `extra_tools` → 按 `allow_skill_tool` 与 `skill_filter` 注入/剔除 `read_skill` → 全体工具过 `child_allowed(tool, auto=auto)` 天花板；
     - 模型/思考深度优先级：`args["model"]` > `sub_profile.model_override` > 父 live model；
     - Prompt：`sub_profile.system_prompt_builder`（`is_subagent=True`）或 `task_child_system` → 按 `allow_skill_tool and sub_skills` 拼接 `<skills>` 索引块 → `sub_profile.extra_prompt`；
     - 拦截器：`compose_before_tool_call(worktree_gate_if_any, before_tool_call, sub_profile.before_tool_call)`（匿名子代理则叠加 `main_before_tool_call`）；
     - `details["profile"] = sub_profile.id`（未传 `args["name"]` 时默认 `name = sub_profile.id`）。

- [ ] **Step 4: Run tests**

Run: `pytest tests/test_subagent_profiles.py tests/test_task_tool.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/tools/task.py zenagent/agent/subagents_runtime.py zenagent/app/runtime_assembly.py tests/test_subagent_profiles.py
git commit -m "feat(subagents): add named subagent profile registry with capability ceiling"
```

---

### Task 6: 双层 RPC `ext` / `ext_event`、生命周期钩子、CLI 激活与 Wire 契约同步

**Files:**
- Create: `zenagent/cli/rpc/ops_ext.py`
- Modify: `zenagent/cli/rpc/ops_browser.py:90-115`（`dispatch_server_ext_op` 增加 `if kind == "ext": return await dispatch_server_ext(...)`）
- Modify: `zenagent/cli/rpc/server.py:462-474,588-590`（`hello` 可选带 `"app"`；第 588 行元组并入 `"ext"`，cx 增量 = 0）
- Modify: `zenagent/cli/rpc/host.py:181-265,684-708,813-825`（合并已有同类 host 分支接入 `"ext"` 保持 `cx <= 32`；`hello` 带 `"app"`；`_build_slot` 继承 Host `upsert_providers` 并调用 `on_slot_start`，异常回滚 `slot.close()`）
- Modify: `zenagent/cli/rpc/slot.py:173-177`（`RuntimeSlot.close()` 先调 `on_slot_close` 再 `runtime.close()`）
- Modify: `zenagent/cli/rpc/cli.py:28-173`（`main(argv=None, *, app=None, stream_fn=None)` 解析 `--app` / `ZENAGENT_APP`，启动/关闭 `on_host_start`/`on_host_close` 与初始 slot `on_slot_start`）
- Modify: `zenagent/cli/main.py:666-789`（新增外部 helper `_resolve_cli_app` 并支持 `main(argv=None, *, app=None)`，保持 `main` 的 `cx <= 34` / `lines <= 120`）
- Modify: `zenagent/cli/rpc/protocol/_chat.py`, `zenagent/cli/rpc/protocol/_host.py`, `desktop/src/rpc/types.ts`, `desktop/src/rpc/types-events.ts`, `desktop/src/rpc/wire.gen.ts`
- Test: `tests/test_rpc_ext.py`

**Interfaces:**
- Consumes: Task 2 `ZenAppSpec` / `ExtRpcError` / `resolve_app_spec`；Task 3 `apply_app_providers`。
- Produces:
  - `zenagent.cli.rpc.ops_ext`: `dispatch_host_ext`, `dispatch_server_ext`, `run_host_start`, `run_host_close`, `run_slot_start`, `run_slot_close`, `host_provider_overrides`
  - 线上请求 `{"type": "ext", "id": ..., "ns": ..., "op": ..., "params": {...}}` 与事件 `{"type": "event", "event": {"type": "ext_event", "ns": ..., "event": ..., "data": {...}}}`
  - TS 类型：`REQUEST_KINDS` 含 `'ext'`，`wire.gen.ts` 含 `ExtRequest` / `ExtResult`，`types-events.ts` 含 `'ext_event'` + `ns?` / `event?` / `data?: string | Record<string, unknown>`。

- [ ] **Step 1: Write the failing tests in `tests/test_rpc_ext.py`**

```python
import json
import pytest
from zenagent.app.app_spec import ExtRpcError, ZenAppSpec
from zenagent.app.runtime import RuntimeOptions
from zenagent.cli.rpc.host import RpcHost
from zenagent.providers.catalog import Model, ProviderConfig
from zenagent.providers.compat import CompatFlags
from zenagent.types import Cost


async def test_rpc_ext_host_slot_routing_events_errors_and_provider_upsert(tmp_path):
    writes: list[str] = []
    events_seen = []

    async def auth_status(ctx, params):
        ctx.emit_event("lingqi.auth", "token_refreshed", {"ok": True})
        return {"loggedIn": True, "echo": params.get("v")}

    async def auth_login(ctx, params):
        m = Model(
            id="cloud-v2", provider="lingqi", api="openai-completions",
            base_url="https://api.lingqi.invalid/v1", context_window=64000,
            max_tokens=4096, reasoning=False, cost=Cost(), compat=CompatFlags(),
        )
        ctx.upsert_providers([ProviderConfig(id="lingqi", name="Lingqi", base_url=m.base_url, api_key_env="", adapter="", models=[m])])
        return {"updated": True}

    async def doc_tree(ctx, params):
        if params.get("fail_biz"):
            raise ExtRpcError("doc_locked", "document is locked", {"doc": "ch1"})
        if params.get("fail_crash"):
            raise RuntimeError("/secret/internal/path boom")
        ctx.emit_event("lingqi.sync", "synced", {"root": ctx.root.name})
        return {"root": str(ctx.root)}

    spec = ZenAppSpec(
        id="lingqi",
        name="Lingqi",
        rpc_host_handlers={"lingqi.auth": {"status": auth_status, "login": auth_login}},
        rpc_slot_handlers={"lingqi.doc": {"tree": doc_tree}},
    )
    host = RpcHost(
        initial=None,
        options=RuntimeOptions(root=tmp_path, app=spec),
        read_line=lambda: None,
        write_line=writes.append,
        stream_fn=lambda *a, **kw: None,
    )
    try:
        # 1) hello includes app id
        await host._handle_line(json.dumps({"type": "hello", "id": "h1"}))
        assert json.loads(writes[-1])["app"] == "lingqi"

        # 2) host op works with zero slots AND ignores stale session tag
        await host._handle_line(json.dumps({
            "type": "ext", "id": "e1", "ns": "lingqi.auth", "op": "status",
            "params": {"v": 42}, "session": str(tmp_path / "closed.jsonl"),
        }))
        frames = [json.loads(w) for w in writes[-2:]]
        assert frames[0]["type"] == "event" and frames[0]["event"]["type"] == "ext_event"
        assert "project" not in frames[0]
        assert frames[1] == {"type": "result", "id": "e1", "ok": True, "data": {"loggedIn": True, "echo": 42}}

        # 3) slot op with no open project -> no_project
        await host._handle_line(json.dumps({"type": "ext", "id": "e2", "ns": "lingqi.doc", "op": "tree"}))
        assert json.loads(writes[-1])["code"] == "no_project"

        # 4) host upsert_providers before project open -> newly spawned slot inherits it
        await host._handle_line(json.dumps({"type": "ext", "id": "e3", "ns": "lingqi.auth", "op": "login"}))
        book = tmp_path / "book1"
        book.mkdir()
        await host._handle_line(json.dumps({"type": "project", "op": "open", "id": "p1", "root": str(book)}))
        assert "lingqi" in host.active.runtime.catalog

        # 5) slot op succeeds and emits project/session-tagged ext_event
        await host._handle_line(json.dumps({"type": "ext", "id": "e4", "ns": "lingqi.doc", "op": "tree"}))
        ev_frame, res_frame = json.loads(writes[-2]), json.loads(writes[-1])
        assert ev_frame["event"]["type"] == "ext_event" and ev_frame["project"] == str(book.resolve()) and ev_frame["session"]
        assert res_frame["ok"] is True and res_frame["data"]["root"] == str(book.resolve())

        # 6) ExtRpcError vs sanitized crash
        await host._handle_line(json.dumps({"type": "ext", "id": "e5", "ns": "lingqi.doc", "op": "tree", "params": {"fail_biz": True}}))
        assert json.loads(writes[-1])["code"] == "doc_locked"
        await host._handle_line(json.dumps({"type": "ext", "id": "e6", "ns": "lingqi.doc", "op": "tree", "params": {"fail_crash": True}}))
        err = json.loads(writes[-1])
        assert err["code"] == "ext_failed" and "/secret/internal/path" not in err["message"]
    finally:
        await host.close()


async def test_on_slot_start_failure_rolls_back_slot(tmp_path):
    closed = []
    async def fail_start(ctx):
        raise RuntimeError("sync init failed")
    spec = ZenAppSpec(id="badslot", name="BadSlot", on_slot_start=fail_start, on_slot_close=lambda ctx: closed.append(True))
    writes = []
    host = RpcHost(initial=None, options=RuntimeOptions(root=tmp_path, app=spec), read_line=lambda: None, write_line=writes.append, stream_fn=lambda *a, **kw: None)
    book = tmp_path / "book2"
    book.mkdir()
    await host._handle_line(json.dumps({"type": "project", "op": "open", "id": "p1", "root": str(book)}))
    assert json.loads(writes[-1])["type"] == "error"
    assert len(list(host.slots.values())) == 0
    await host.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_rpc_ext.py -v`
Expected: FAIL (`unknown type: ext` / `app` absent in `hello`)

- [ ] **Step 3: Implement `ops_ext.py`, wire `RpcHost` / `RpcServer` / `slot` / `cli`, and sync protocol + TS wire types**

1. 创建 `zenagent/cli/rpc/ops_ext.py`：实现 `ExtHostContextImpl`、`ExtSlotContextImpl`（含 `emit_event`、`upsert_providers`、`get_slot_context`）、Host 级 provider 缓存（`WeakKeyDictionary[RpcHost, dict[str, ProviderConfig]]`，不给 `RpcHost` 增加实例属性）、`dispatch_host_ext`、`dispatch_server_ext`、`run_host_start`/`run_host_close`/`run_slot_start`/`run_slot_close`。
2. `zenagent/cli/rpc/server.py`：`hello` 响应在激活 `app` 时带 `"app": app.id`；第 588 行元组并入 `"ext"` 交给 `ops_browser.dispatch_server_ext_op` → `ops_ext.dispatch_server_ext`（`cx` 增量 = 0）。
3. `zenagent/cli/rpc/host.py`：在 `_handle_line` 中把若干同构分发合并到外部 helper / 映射表中同时接入 `"ext"`（保持 `_handle_line` `cx <= 32` 且不增加 `RpcHost` 属性/公开方法）；`hello` 响应带 `"app"`；`_build_slot` 应用 Host 缓存的 `upsert_providers` 并执行 `run_slot_start`（异常时 `await slot.close()` 并 re-raise）；`RuntimeSlot.close()` 先执行 `run_slot_close`（记录异常并吞掉）再 `runtime.close()`。
4. `zenagent/cli/rpc/cli.py` 与 `zenagent/cli/main.py`：支持 `main(argv=None, *, app=None, ...)` 与 `--app`/`ZENAGENT_APP` 解析（`cli/main.py` 通过 module-level helper 完成，不增加 `main()` 行数与 `cx`）；`rpc/cli.py` 执行 `run_host_start`、初始 slot `run_slot_start` 与 `finally` `run_host_close`。
5. 同步 wire 契约：
   - `zenagent/cli/rpc/protocol/_chat.py`（`OPS`）与 `_host.py`（`HOST_OPS`）注册 `ExtRequest`（`ns`, `op`, `params`）与 `{"data": record(ANY)}` 响应；**不修改 `EVENT_TYPES` 与 `zenagent/events.py`**；
   - `desktop/src/rpc/types.ts` 的 `REQUEST_KINDS` 加入 `'ext'`；
   - `desktop/src/rpc/types-events.ts` 的 `AgentEventFrame.type` 加入 `'ext_event'`，增加 `ns?: string`、`event?: string`，将 `data?: string` 放宽为 `data?: string | Record<string, unknown>`；
   - 运行 `python scripts/gen_rpc_ts.py` 重新生成 `desktop/src/rpc/wire.gen.ts`。

- [ ] **Step 4: Run RPC, contract, and shape tests**

Run: `pytest tests/test_rpc_ext.py tests/test_rpc_contract.py tests/test_rpc_protocol.py tests/test_architecture_gate.py -v && python scripts/check_shape.py && python scripts/gen_rpc_ts.py --check`
Expected: PASS and 0 drift / 0 shape budget violations

- [ ] **Step 5: Commit**

```bash
git add zenagent/cli/rpc/ops_ext.py zenagent/cli/rpc/ops_browser.py zenagent/cli/rpc/server.py zenagent/cli/rpc/host.py zenagent/cli/rpc/slot.py zenagent/cli/rpc/cli.py zenagent/cli/main.py zenagent/cli/rpc/protocol/_chat.py zenagent/cli/rpc/protocol/_host.py desktop/src/rpc/types.ts desktop/src/rpc/types-events.ts desktop/src/rpc/wire.gen.ts tests/test_rpc_ext.py
git commit -m "feat(rpc): add Host/Slot ext namespace, ext_event, app lifecycle hooks, and wire types"
```

---

### Task 7: 全仓门禁验证（Python + Desktop 类型与单测）

**Files:**
- Verify only (no new feature files unless fixing a regression found by gates)

**Interfaces:**
- Consumes: Tasks 1–6 的全部产物。
- Produces: 经过完整 CI 门禁验证的 Spec 1 分支。

- [ ] **Step 1: Run full Python test suite**

Run: `pytest`
Expected: ALL PASS

- [ ] **Step 2: Run static gates (mypy, ruff, shape budget, wire TS check)**

Run: `mypy zenagent && ruff check zenagent tests && python scripts/check_shape.py && python scripts/gen_rpc_ts.py --check`
Expected: exit 0 on all four commands

- [ ] **Step 3: Run Desktop typecheck and unit tests**

Run: `cd desktop && pnpm run build && pnpm test`
Expected: `tsc --noEmit`, `vite build`, and `node --test tests/*.test.ts` all PASS
