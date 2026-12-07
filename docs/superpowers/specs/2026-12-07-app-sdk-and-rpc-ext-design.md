# 上游 App SDK、具名 Subagent Profile 与 RPC `ext` 扩展端点设计（Spec 1）

日期：2026-12-07
状态：待审批（Spec 1 / 2；Desktop Shell 与 UI 槽位另见 Spec 2）
关联方：`novel-vibe-v2`（灵器 AI）、`zen-bot`

## 1. 意图与为什么

`zen-agent` 目前已经具备可导入的内核（`Agent` / `agent_loop`）、装配型 `RuntimeOptions` / `AgentProfile`、单文件外挂 `ExtensionAPI`、以及 `PROTOCOL_VERSION = 4` 的双向 RPC 契约（见 [2026-12-02-embedding-host-sdk-gaps-design.md](./2026-12-02-embedding-host-sdk-gaps-design.md)）。

但面向 **各自独立发行的下游产品**（如面向网文作者的 `novel-vibe-v2` 灵器 AI、企业 IM 形态的 `zen-bot`）时，构建期依赖 `zen-agent` 仍存在三处结构性缺口：

1. **缺少正式的 App 装配契约与数据目录隔离**：下游要么只能通过单文件 `~/.zenagent/extensions/*.py` 追加工具/片段，要么被迫绕过 `Runtime` 或复制装配代码；所有机器状态与工程目录都硬编码在 `~/.zenagent` 与 `<root>/.zenagent` 下；`RuntimeOptions.system_prompt` 是“全有或全无”的纯文本替换（会连带关掉 skills、context files 与 extension sections）；`before_tool_call` 只支持单个函数，无法在保留上游 `PermissionBroker` 安全兜底的同时叠加领域拦截规则。
2. **Subagent 只有通用的 `task` 角色**：`zenagent/tools/task.py` 硬编码了单一的 `task_child_system` 模板与全量读取过滤，下游无法注册具名的领域子代理（例如网文场景的“场记/伏笔审校/大纲规划”子代理），也无法为子代理指定独立的 Prompt、工具子集、Skill 过滤、模型偏好或工具拦截器。
3. **RPC 没有受控的下游扩展命名空间**：`tests/test_rpc_contract.py` 将 Python 分发与 `desktop/src/rpc/types.ts` 的 `REQUEST_KINDS` 严格双向锁死。下游无法在不修改上游 `REQUEST_KINDS` 契约的前提下注册自己的业务 RPC（既包含全局账号/积分/云端项目列表等 Host 级操作，也包含绑定当前工程/会话的大纲/文档同步/结构化表单等 Slot 级操作）与后端主动推送事件。

**目标**：在不污染 `zen-agent` 通用编码代理默认行为、不引入任何具体业务词汇的前提下，为下游产品补齐 Python 侧 3 个克制、强类型、可组合的正式扩展端点（端点 1–3）；Desktop React Shell 壳包与 UI 槽位（端点 4）作为配套 **Spec 2** 紧随其后，复用本文档锁定的线缆契约。

---

## 2. 目标 / 非目标 / 反目标

### 目标（Goals）
1. **声明式 `ZenAppSpec` 与按需显式激活**：下游通过 `ZenAppSpec` 声明独立状态目录（如 `~/.lingqi`）、主 `AgentProfile`、具名 `subagent_profiles`、内置 `skill_roots`、斜杠命令、自定义网关/模型目录（`providers` / `stream_fn`）、Host/Slot 级 RPC 处理器与生命周期钩子；支持代码直传（下游自有入口/sidecar）与 `entry_points(group="zenagent.apps")` + `--app <id>` / `ZENAGENT_APP` 按需激活；同时支持运行期向 `runtime.catalog` 动态刷新 `ProviderConfig`，并放宽 `config.toml` `[providers.custom.<id>]` 为支持多协议聚合网关按模型配置 `adapter`。
2. **全仓路径收口与安全围栏对齐**：将散布在各模块中的 `~/.zenagent` 与 `<root>/.zenagent` 硬编码收口到 `zenagent.project`，并使下游独立状态目录自动纳入 `app/safety.py` 与 `tools/sandbox.py` 的受保护目录与只读可读白名单。
3. **组合式装配管线**：
   - 新增 `AgentProfile.system_prompt_builder`，可替换基础 coding-agent system blocks，同时保留 `context_files` / `skills` / `memory` / `extension_sections` / `extra_prompt` 的既定装配管线；
   - 建立 `before_tool_call` 责任链（上游 `PermissionBroker` 始终在底层兜底，Profile 钩子叠加其上，任一层 `block: True` 短路）；
   - 打通 `ZenAppSpec.skill_roots` 到 `skills_recompose` 刷新链路，并支持基于 `AgentProfile.skill_filter` 的按角色过滤与 `include_shared_agent_skills` 隔离开关。
4. **同构具名 Subagent 注册表**：与主 `AgentProfile` 共用同一份类型定义，通过 `task(..., profile="<name>")` 派生具名子代理，同时严格守住现有子代理权限红线（禁递归 `task`、禁越过父级权限模式、禁写父 session 共享状态）。
5. **受控双层 RPC 扩展命名空间**：保持 `PROTOCOL_VERSION = 4` 与 `SERVER_FRAME_TYPES = {"result", "error", "event"}` 不变，新增固定请求类型 `type: "ext"`（载荷 `ns` / `op` / `params`）与固定事件类型 `event.type: "ext_event"`（载荷 `ns` / `event` / `data`），完整覆盖 Host 级与 Slot 级，且保持 `test_rpc_contract.py` 与 `scripts/gen_rpc_ts.py` 全绿。

### 非目标（Non-Goals）
- **Desktop React Shell 壳包与前端 UI 槽位**（`startupGate`、`topbarRight`、`sidebarFooter`、`sidebarBody`、`rightbarTabs`、`settingsSections`、`chatInlineRenderer`）：归入 Spec 2，不在本文档设计实现细节（仅在 §5.5 锁定供前端消费的线缆契约）。
- **运行期热插拔多 App 混跑**：同进程 / 同桌面壳同一时间最多激活一个 `ZenAppSpec`，不支持在同一个 `RpcHost` 内为不同 slot 动态切换不同 `ZenAppSpec`。
- **放开子代理递归或越权**：不提供任何绕过 `_CHILD_TOOL_DENYLIST` 或在 `ask`/`plan` 模式下向子代理授予写工具的逃生口。

### 反目标（Anti-Goals）
- **装包即劫持默认 `zen`**：严禁仅因 Python 环境里安装了某个声明了 `zenagent.apps` entry point 的包，就在未显式传入 `app=`、`--app` 或 `ZENAGENT_APP` 时改变默认 `zen` CLI / TUI / RPC 的人设、工具或状态目录。
- **破坏既有 `RuntimeOptions.system_prompt` 语义**：2026-12-02 spec 已经将 `RuntimeOptions.system_prompt: str | None` 钉死为“全量替换且关闭 context/skills/memory/mode note”。不得修改其行为；可组合替换必须通过 `AgentProfile.system_prompt_builder` 完成。
- **突破架构预算（`docs/architecture/budget.json`）或 mypy 棘轮**：不得通过往 `Runtime`、`RpcHost`、`RpcServer` 增加公开方法/实例属性、拉高 `_handle_line` 圈复杂度、或制造新的跨模块循环依赖来实现本设计；所有新增与被修改且不在 `pyproject.toml` 豁免名单中的模块必须保持 `mypy zenagent` 零报错。

---

## 3. 架构约束（Constraints）

实现必须严格遵守仓库现有的静态门禁：

1. **结构预算（`docs/architecture/budget.json`）**
   - `zenagent.app.runtime.Runtime` 上限：`public <= 23`, `attrs <= 68`, `wmc <= 90`。**因此禁止在 `Runtime.__init__` 中新增实例属性，也禁止给 `Runtime` 新增公开方法。** App 级元数据（如 `app` 引用、完整未过滤的技能快照）通过 `runtime._options.app` 读取或存放在helper模块的 `WeakKeyDictionary[Runtime, ...]` 中。
   - `zenagent.cli.rpc.server.RpcServer` 上限：`public <= 10`, `attrs <= 22`, `wmc <= 539`，且 `RpcServer._handle_line` 上限为 `cx <= 49`。**因此 `"ext"` 在 `RpcServer._handle_line` 中必须直接并入现有的复合分发元组（与 `"metrics"` / `"browser_*"` 同组），立即委托给外部模块 `zenagent/cli/rpc/ops_ext.py`**，使 `_handle_line` 圈复杂度增量为 0，且不给 `RpcServer` 增加方法或属性。
   - `zenagent.cli.rpc.host.RpcHost` 上限：`public <= 4`, `attrs <= 11`, `wmc <= 266`，且 `RpcHost._handle_line` 上限为 `cx <= 32`。**因此 `RpcHost._handle_line` 对 `"ext"` 的接入必须配合表驱动/helper 提取（委托给 `ops_ext.py`），确保 `_handle_line` 的 `cx` 不超过 32，且 `RpcHost` 不新增公开方法或实例属性。**
   - **0 循环依赖**：`agent/` 不得反向导入 `app/`；`app/agent_profile.py` 与 `app/app_spec.py` 必须保持无环（类型提示用 `TYPE_CHECKING` 隔离）。
2. **Wire 契约门禁（`tests/test_rpc_contract.py` & `scripts/gen_rpc_ts.py`）**
   - `test_request_kinds_match_ts_contract_list` 扫描 `zenagent/cli/rpc/*.py` 中字面量 `kind == "..."` 与 `if kind in (...)`，要求与 `desktop/src/rpc/types.ts` 的 `REQUEST_KINDS` 完全一致；
   - `test_server_frame_union_matches_backend_literals` 锁定 `SERVER_FRAME_TYPES = {"result", "error", "event"}`；
   - `scripts/check.sh` 校验 `scripts/gen_rpc_ts.py --check`，要求 `zenagent/cli/rpc/protocol` 的 `OPS` / `HOST_OPS` / `EVENT_TYPES` 与 `desktop/src/rpc/wire.gen.ts` 严格同步。
3. **CLI 共享参数门禁（`tests/test_cli_flags.py`）**
   - `--app` 若作为共享运行时标志加入 `zenagent/cli/flags.py` 的 `add_runtime_flags`，必须同步列入 `SHARED_FLAGS` 元组，使 `zen` 与 `zen rpc` 两个 parser 一致通过校验。

---

## 4. 备选方案与权衡（Approaches）

在 Python 装配端点设计上评估了两种方案，已确定采用 **方案 P1**：

| 维度 | 方案 P1（选定）：声明式不可变 `ZenAppSpec` + `AgentProfile` 同构扩展 | 方案 P2（放弃）：命令式 `AppBuilder`（放大 `ExtensionAPI`） |
| :--- | :--- | :--- |
| **启动期确定性** | 在读取任何 `settings.json` / `config.toml` / session 之前即可校验 `home_dir_name` 并配置好 `project` 与 `safety`/`sandbox` 路径 | 回调执行前无法得知状态目录名，容易在载入配置后才发现目录冲突 |
| **主/子代理一致性** | 主代理与具名子代理共享同一个 `AgentProfile` 数据模型，权限/提示词/技能规则只需理解一套概念 | 需要同时维护 `ExtensionAPI` 回调注册状态和子代理配置对象，易出现状态漂移 |
| **下游集成形态** | 下游 Python 包导出一个纯静态描述对象 `APP_SPEC = ZenAppSpec(...)`，可直接传给 `cli.main(app=...)` / `prepare(..., app=...)` 或暴露在 `entry_points` | 强依赖副作用回调顺序，多模块组合及单元测试构造不够直观 |

对于 RPC 扩展，采用 **单一固定 `type: "ext"` + `ns`/`op`/`params` 路由（配合 `event.type: "ext_event"`）**，放弃“允许插件动态注册顶层 `kind`”。前者完全不破坏 `REQUEST_KINDS` 静态集合、可自动生成稳定的 TS 联合/接口类型，并通过统一 `data` 包裹避免业务返回键覆盖协议帧保留字段（`type`、`id`、`ok`、`project`、`session`）。

---

## 5. 详细设计（The Design）

### 5.1 `AgentProfile` 同构扩展（`zenagent/app/agent_profile.py`）

主代理与具名子代理共用同一份不可变 `AgentProfile` 与 `PromptBuildContext`：

```python
@dataclass(frozen=True)
class PromptBuildContext:
    """传入 AgentProfile.system_prompt_builder 的只读上下文。"""
    cwd: Path
    root: Path
    tool_names: tuple[str, ...]
    mode: str
    profile_id: str
    is_subagent: bool = False


@dataclass(frozen=True)
class AgentProfile:
    id: str = "main"
    kind: str = "coding"
    label: str = ""
    description: str = ""  # 供具名子代理向主模型说明职责；主代理可选
    tools_allow: tuple[str, ...] | None = None
    extra_tools: tuple[Any, ...] = ()
    extra_prompt: str = ""
    system_prompt_builder: Callable[[PromptBuildContext], str] | None = None
    skill_filter: Callable[[Any], bool] | None = None
    model_override: str | None = None
    thinking_override: str | None = None
    before_tool_call: Callable[..., Any] | None = None
    plugins: bool = True
    skills: bool = True
    templates: bool = True
    mcp: bool = True
    context_files: bool = True
```

字段在主代理与子代理上的统一规则如下：
- **`id` / `description`**：在主代理上用于标识角色；在具名子代理上，`id` 必须匹配 `^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$`，且在同一 `ZenAppSpec.subagent_profiles` 内唯一；`description` 用于生成 `task` 工具 schema 中的角色说明。
- **`system_prompt_builder`**：若非 `None`，负责生成基础系统提示词主体（替换 coding agent 默认的 `system.*` blocks 或子代理默认的 `task_child_system`）。当返回空字符串时视为有效空基础块（不回退默认 coding prompt）。
- **`skill_filter`**：接收已通过用户禁用列表过滤的 `Skill` 对象，返回 `True` 表示对该角色可见；为 `None` 时表示保留全部可用 skills。
- **`model_override` / `thinking_override`**：
  - **主代理优先级**：
    - 模型：`options.model_id`（CLI `-m/--model`） > `user_config.default_model` > `main_profile.model_override` > catalog 默认模型。
    - 思考深度：`options.thinking`（CLI `--thinking`） > `main_profile.thinking_override` > `"high" if model.reasoning else "off"`。
  - **子代理优先级**：
    - 模型：本次 `task` 调用显式参数 `args["model"]` > `sub_profile.model_override` > 父代理当前 live `model`。
    - 思考深度：若本次 `task` 显式传入 `args["model"]` 则按新模型 `reasoning` 推导（除非 `sub_profile.thinking_override` 显式存在且未指定新模型；若 `sub_profile.thinking_override` 存在且未切模型或切到了 `sub_profile.model_override`，以 `sub_profile.thinking_override` 优先）> 父代理当前 live `thinking`。
    - 注：无论是主代理 `model_override` 还是子代理 `model_override`，均按 `provider/model-id`（或 `resolve_model` / `resolve_task_model` 支持的引用格式）解析，API key 从当前 `runtime.catalog` 与用户凭据中按该模型解析。
- **`before_tool_call`**：接受 2/3/4 参数签名（兼容 `zenagent.agent.tool_exec` 的 `_hook_accepts` 约定），可为同步或异步函数；通过组合链挂载在底层 `PermissionBroker` 之上。

> `AgentProfile` 与 `PromptBuildContext` 将在 `zenagent/__init__.py` 或公开文档约定位置保持 `py.typed` 完整注解，且本次修改后 `zenagent/app/agent_profile.py` 需从 `pyproject.toml` 的 mypy 豁免列表中移除（或确保无类型错误）。

---

### 5.2 `ZenAppSpec`、激活机制与数据目录收口

#### 5.2.1 `ZenAppSpec` 定义（`zenagent/app/app_spec.py`）

```python
@dataclass(frozen=True)
class AppCommandSpec:
    """App 级内置斜杠命令声明（形态与 AppServices 处理器对齐）。"""
    name: str
    description: str
    handler: Callable[[AppServices, str], Awaitable[CommandResult]]


@dataclass(frozen=True)
class ExtHandler:
    """可选的显式声明或直接传入 async/sync callable。"""
    fn: Callable[[Any, dict[str, Any]], Any]


@dataclass(frozen=True)
class ZenAppSpec:
    id: str
    name: str
    home_dir_name: str = ".zenagent"
    project_dir_name: str | None = None
    include_shared_agent_skills: bool = True
    coding_scaffolding_default: bool = True
    main_profile: AgentProfile = field(default_factory=AgentProfile)
    subagent_profiles: tuple[AgentProfile, ...] = ()
    skill_roots: tuple[Path, ...] = ()
    commands: tuple[AppCommandSpec, ...] = ()
    providers: tuple[ProviderConfig, ...] | Callable[[], Sequence[ProviderConfig]] = ()
    stream_fn: StreamFn | None = None
    rpc_host_handlers: Mapping[str, Mapping[str, Callable[..., Any]]] = field(default_factory=dict)
    rpc_slot_handlers: Mapping[str, Mapping[str, Callable[..., Any]]] = field(default_factory=dict)
    on_host_start: Callable[[ExtHostContext], Awaitable[None] | None] | None = None
    on_host_close: Callable[[ExtHostContext], Awaitable[None] | None] | None = None
    on_slot_start: Callable[[ExtSlotContext], Awaitable[None] | None] | None = None
    on_slot_close: Callable[[ExtSlotContext], Awaitable[None] | None] | None = None
```

构造/校验不变量（在 `ZenAppSpec.__post_init__` 与注册解析时检查，失败抛出 `ValueError`）：
1. `id` 仅允许 `^[a-z0-9][a-z0-9._-]{0,63}$`；
2. `home_dir_name`（及非 `None` 时的 `project_dir_name`）必须是单段安全隐藏目录名：以 `.` 开头、长度 >= 2、不含 `/`、`\`、空格或 `..`；`project_dir_name` 为 `None` 时自动取 `home_dir_name`；
3. `subagent_profiles` 中每个 `profile.id` 必须非空、合法且互不重复；
4. 若 `providers` 为静态序列，其中的 `ProviderConfig.id` 不得重复（若为可调用工厂则在求值合并时校验）；
5. `rpc_host_handlers` 与 `rpc_slot_handlers` 的外层 key 为 `ns`（匹配 `^[a-z][a-z0-9_-]{0,63}$`），内层 key 为 `op`（匹配 `^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$`）；**同一个 `(ns, op)` 不得同时注册在 Host 与 Slot 两张表中**，违者在构建 `ZenAppSpec` 时直接报错。

#### 5.2.2 发现与显式激活（绝不劫持默认 `zen`）

- 下游包在自己的 `pyproject.toml` 中通过标准 Python entry points 注册：
  ```toml
  [project.entry-points."zenagent.apps"]
  lingqi = "lingqi_app.spec:APP_SPEC"
  ```
- **激活优先级（从高到低）**：
  1. **代码直传**：下游自有入口直接调用 `zenagent.cli.main.main(argv, app=APP_SPEC)`、`zenagent.cli.rpc.cli.main(argv, app=APP_SPEC)` 或 `RuntimeOptions(..., app=APP_SPEC)`；
  2. **CLI 标志**：`--app <id>`（加入到 `zenagent/cli/flags.py` 的 `SHARED_FLAGS`）；
  3. **环境变量**：`ZENAGENT_APP=<id>`（常用于 Tauri sidecar 启动或测试隔离）；
  4. **默认 `None`**：未指定以上任一项时，**完全不触发 entry point 扫描**，保持纯净默认 `zen`（`.zenagent`、标准 coding profile、无额外扩展）。
- **解析逻辑**：当指定了 `<id>` 时，通过 `importlib.metadata.entry_points(group="zenagent.apps")` 仅查找 `ep.name == id` 的条目并 `ep.load()`；允许条目值为 `ZenAppSpec` 实例或无参返回 `ZenAppSpec` 的可调用工厂。找不到目标 `<id>` 时返回清晰错误并退出码 2（CLI/RPC），不允许静默回落到默认 `zen`。
- **CLI 与 RuntimeOptions 协同**：
  - `RuntimeOptions` 新增字段：`app: ZenAppSpec | None = None`。
  - 若调用方未在 `RuntimeOptions` 中显式设置 `profile`，且 `options.app` 存在，则 `options.profile` 取 `options.app.main_profile`（若调用方额外传入了命令行 `--no-mcp` / `--no-skills` / `--no-templates` / `--no-context-files`，以 `dataclasses.replace(app.main_profile, ...)` 叠加收敛，但绝不放开 `app.main_profile` 本身禁用的能力——例如 App 禁用了 `mcp=False` 时即使不传 `--no-mcp` 也保持 `False`）。
  - 同理，`coding_scaffolding` 在未被显式覆写时采用 `app.coding_scaffolding_default`（例如 `zen-bot` 可设为 `False`，`novel-vibe-v2` 若禁用终端/文件备份也可设为 `False`）。
  - **`task_tool` 与 `coding_scaffolding` 解耦**：`runtime_assembly._load_contributions` 构建 `runtime.task_tool` 的条件改为 `scaffold or bool(app and app.subagent_profiles)`（`journal`、`auto_titler`、`hint_cache` 仍受 `coding_scaffolding` 控制；未声明 `subagent_profiles` 且 `coding_scaffolding=False` 的宿主仍保持 `task_tool is None`）。主代理 `main_profile.tools_allow` 作为统一白名单同样门控 `"task"` 与 `"read_skill"`。

#### 5.2.3 全仓 `.zenagent` 数据目录收口与安全围栏（`zenagent/project.py`）

当前已有 `project.zenagent_home()` 但多个模块仍直接拼接 `Path.home() / ".zenagent"` 或 `.zenagent`。本设计将其统一收口：

1. **`zenagent/project.py` 目录配置单点**：
   - 使用模块级变量保存当前进程激活的 `_HOME_DIR_NAME = ".zenagent"` 与 `_PROJECT_DIR_NAME = ".zenagent"`（提供 `configure_app_dirs(home_dir_name: str, project_dir_name: str | None = None)` 与只读 getter `app_dir_name()`、`project_dotdir_name()`）。
   - `zenagent_home() -> Path` 改为返回 `Path.home() / _HOME_DIR_NAME`（兼容现有测试对 `project.zenagent_home` 的 `monkeypatch`）。
   - `project_config_path`、`project_mcp_path` 改用 `project_dotdir_name()`。
   - **激活时机**：`cli.main.main`、`cli.rpc.cli.main`、以及 `bootstrap.prepare` / `runtime_assembly.assemble` 在读取 `user_config` / `mcp` / `settings` 之前，若 `app` 存在，立即调用 `project.configure_app_dirs(app.home_dir_name, app.project_dir_name)`。若同一进程先以某个 `app` 启动后再尝试切换为不同目录名的 `app`，直接抛出 `RuntimeError`（单进程单 App 约束）。
2. **必须替换硬编码 `.zenagent` 的模块清单**（全部改为在调用期动态读取 `project.zenagent_home()` / `project.project_dotdir_name()`，禁止在模块顶层求值）：
   - `zenagent/settings.py`：`settings_path()`、`config_path()` 改为 `project.zenagent_home() / ...`；
   - `zenagent/mcp/config.py`：`global_mcp_path()` 改为 `project.zenagent_home() / "mcp.json"`；
   - `zenagent/plugins/discovery.py`：`installed_plugins_dir()`（及对应安装/状态目录）改为 `project.zenagent_home() / "plugins" / ...`；
   - `zenagent/skills.py`：`default_skill_roots(cwd, *, include_shared: bool = True)` 中原 `root / ".zenagent" / "skills"` 改为 `root / project.project_dotdir_name() / "skills"`；当 `include_shared=False` 时跳过 `root / ".agents" / "skills"` 与 `home / ".agents" / "skills"`；
   - `zenagent/templates.py`：`default_template_roots(cwd)` 改为 `[root / project.project_dotdir_name() / "commands", project.zenagent_home() / "commands"]`；
   - `zenagent/context_files.py`：上下文文件列表在 `.zenagent/AGENTS.md` 基础上动态替换为 `f"{project.project_dotdir_name()}/AGENTS.md"`（仍保留工程根目录 `AGENTS.md` / `CLAUDE.md`）；
   - `zenagent/agent/memory_store.py`：`MEMORY_DIR` 保留默认值常量以兼容旧引用，但 `MemoryStore` 默认目录解析改为动态使用 `project.project_dotdir_name() + "/memory"`；
   - `zenagent/update_check.py`、`zenagent/cli/keybindings.py`、`zenagent/cli/tui/history.py`、`zenagent/browser/profile.py` 等机器状态路径全部走 `project.zenagent_home()`。
3. **安全围栏与 OS 沙箱同步**：
   - `zenagent/app/safety.py` 与 `zenagent/tools/sandbox.py` 中原静态元组 `_PROTECTED_HOME_DIRS` 改为动态包含 `project.app_dir_name()`（与 `".zenagent"` 一并受保护）。从而下游的 `~/.lingqi/settings.json`、`~/.lingqi/projects/` 天然受到凭证写入拦截与沙箱防逃逸保护，同时 `~/.lingqi/{skills,commands,agents,themes}` 继续按既有只读 authored subdirs 规则对读取放行。

#### 5.2.4 自定义网关、`ProviderConfig` 注册与 `[providers.custom.<id>]` 多协议支持

下游的动态鉴权、计费头注入与远端模型列表同步无需上游新增远端拉取器或动态鉴权器接口——下游可通过包装 `bootstrap.prepare(..., stream_fn=...)`（或设置 `ZenAppSpec.stream_fn`）直接往 `StreamOptions.api_key` / `StreamOptions.extra_headers` 动态写入请求头；上游仅负责提供向 `runtime.catalog` 注册与刷新 `ProviderConfig` 的入口，并放宽自定义 provider 的多协议 `adapter` 约束：

1. **App 级 `providers` 与 `stream_fn` 装配**：
   - `ZenAppSpec.providers` 完全复用 `zenagent.providers.catalog.ProviderConfig` 与 `Model`（含每个模型独立的 `api`/`adapter` 与 `base_url`）；
   - **`runtime_assembly._resolve_model_and_gate` 中的 Catalog 合并优先级**：
     `load_catalog()`（内置 catalog） → 合并 `app.providers`（求值后按 `provider.id` 插入或覆盖内置条目；若与当前 `RpcHost` 有运行期 `upsert_providers` 缓存则以缓存为最新） → `apply_user_config(...)`（用户 `config.toml` 的 `[providers]` overrides 与 `[providers.custom.<id>]` BYOK 最终优先生效）；
   - **`stream_fn` 透传**：当通过 `zenagent.cli.rpc.cli.main(app=APP_SPEC)`、`cli.main(app=APP_SPEC)` 或 `bootstrap.prepare(options)` 启动且调用方未显式传入 `stream_fn` 时，自动采用 `options.app.stream_fn`（透传至 `RpcHost` 所有新建 slots、主代理与子代理 `task_tool`）；下游亦可在自己的入口中直接包装 `bootstrap.prepare(..., stream_fn=custom_stream)` 覆盖之。
2. **宿主动态鉴权 Provider 的免静态 Key 放行规则（关键联动）**：
   - 现状中 `app/support.py::api_key_for`、`app/models.py::ModelManager.entries` / `apply_model_switch`、`app/support.py::resolve_task_model` 与 `_resolve_model_and_gate` 通过检查环境变量或 `settings.json` 中是否存在静态 key 来判断模型是否可用；
   - **约定**：允许 `ProviderConfig.api_key_env == ""`（空字符串，表示由宿主 `stream_fn` 动态注入凭证或网关本身免静态 key）。当 `provider.api_key_env == ""` 时，`api_key_for(catalog, model)` 返回 `""`（空串而非 `None`）；全链路“缺失静态凭证”判定统一收窄为 `api_key is None`（而非 `not api_key`）。若下游需在“未登录账号”时将云模型标为不可用、登录后立即激活，只需未登录时设 `api_key_env="APP_AUTH_TOKEN"`（无值返回 `None`），登录后调用 §5.5.2 的 `upsert_providers` 刷新为 `api_key_env=""`（或写入对应凭证）即可自然联动。
3. **`[providers.custom.<id>]` 支持多协议聚合网关按模型配置 `adapter`（`zenagent/config.py`）**：
   - 放宽 `_parse_custom_providers` 中顶层 `adapter`（以及 `api_key_env`）的非空必填校验，与 `catalog.py::_provider_from` 的语义完全对齐：
     - `[providers.custom.<id>]` 顶层 `adapter` 改为可选（缺省为 `""`）；若提供则必须为非空字符串，作为该 provider 下各模型的默认 adapter；
     - `model_from_mapping` 已原生支持读取每个模型条目上的 `adapter` 与 `base_url`：当顶层未配置 `adapter` 时，每个 `[[providers.custom.<id>.models]]` 条目必须声明自己的非空 `adapter`（否则在加载配置时抛出 `ValueError`）；当顶层配置了默认 `adapter` 时，单个模型条目仍可显式覆盖 `adapter`；
     - 允许 `[providers.custom.<id>]` 的 `api_key_env` 省略或设为 `""`（与上面第 2 点联动），方便 `zen-agent` 用户接入多协议聚合网关或本地免密网关（如 Ollama / vLLM）。

---

### 5.3 System Prompt 组合管线、`before_tool_call` 责任链与 Skill 过滤

#### 5.3.1 System Prompt 组合管线（`zenagent/prompts/__init__.py` & `zenagent/app/embedding.py` & `zenagent/app/runtime.py`）

- 在 `PromptContext` 中新增可选字段 `base_prompt_override: str | None = None`（与既有的 `system_override: str | None = None` 严格区分）：
  - **`system_override is not None`（既有全覆盖语义，不变）**：仅使用该文本 + `extra_prompt`，关闭 context / skills / memory / mode note；
  - **`base_prompt_override is not None`（本次新增的组合式替换）**：用 `base_prompt_override` 替代默认的 `SYSTEM_BLOCK_ORDER` coding blocks（生成 `id="app_base"`, `cache_class="stable"` 的 `RenderedBlock`），**随后继续按既定顺序执行 `compose_system` 的后续管线**：`context_files`（若 `include_context`）、`skills`（若 `include_skills`）、`memory_index`（若 `include_memory`）、`extension_fragments` / `extension_sections`（若 `include_extensions`）。
- `embedding.build_prompt(runtime, tools)` 调度顺序：
  1. 若 `runtime._options.system_prompt is not None` → 走既有 `_host_prompt`；
  2. 否则，若 `runtime.profile.system_prompt_builder is not None` → 构造 `PromptBuildContext(cwd=runtime.cwd, root=runtime.root, tool_names=tuple(t.name for t in tools), mode=runtime.mode, profile_id=runtime.profile.id, is_subagent=False)`，调用 `system_prompt_builder(ctx)` 得到 `base_text`，传入 `compose_system(PromptContext(..., base_prompt_override=base_text, ...))`；
  3. 否则 → 保持原有默认 coding system blocks。
- **`mode` 交互规则**：`Runtime._prompt_with_mode()` 在使用 `system_prompt_builder` 时，**不再自动在末尾拼接 coding 专属的 `plan_mode.md` / `auto_mode.md`**（因为 `plan_mode.md` 写死了 `read_file, bash, task` 等编程工具名）；取而代之的是在 `Runtime.set_mode()` 切换模式时调用一次 `runtime._recompose()` 或重建 `_base_prompt`（通过 `system_prompt_builder` 传入最新 `mode`），让下游自己决定不同模式下的提示词措辞。

#### 5.3.2 `before_tool_call` 责任链（`zenagent/app/permissions.py` 或新辅助函数）

新增纯粹组合器 `compose_before_tool_call(*hooks: Callable | None) -> Callable | None`：
- 过滤掉 `None` 后若为空返回 `None`；若仅剩 1 个直接返回该 hook。
- 多层执行顺序（由外到内兜底，**上游安全底线永远执行**）：
  1. （若为 worktree 子代理）`worktree_gate`（确保不写穿 worktree 根目录）；
  2. `PermissionBroker.before_tool_call`（上游 mode/policy/deny/confirm 兜底）；
  3. `profile.before_tool_call`（下游领域拦截或参数规范化）。
- 每一步按 `_hook_accepts`（2 / 3 / 4 参）与 `_maybe_await` 调用，传递当前有效的 `effective_args`：
  - 若返回 `dict` 且 `verdict.get("block")` 为真 → **立即短路返回该阻断 verdict**，不再执行后续 hook；
  - 若返回 `dict` 且 `isinstance(verdict.get("args"), dict)` → 更新 `effective_args = verdict["args"]` 传给下一层，并在链尾将最终修改过的 `{"args": effective_args}` 返回给 `tool_exec.execute_tool`（由内核重新做 JSON Schema 校验）；
  - 返回 `None` 表示放行且未改参。
- 位置与覆盖范围：主代理构建 `Agent(...)` 时传入 `compose_before_tool_call(gate.before_tool_call, runtime.profile.before_tool_call)`；子代理构建详见 §5.4。

#### 5.3.3 App 级 `skill_roots`、刷新链路与 `skill_filter`（`zenagent/app/skills_recompose.py`）

- 抽统一辅助 `effective_skill_roots(runtime) -> list[Path]`：
  ```python
  app = runtime._options.app if runtime._options is not None else None
  include_shared = app.include_shared_agent_skills if app is not None else True
  app_roots = list(app.skill_roots) if app is not None else []
  return [
      *default_skill_roots(runtime.root, include_shared=include_shared),
      *app_roots,
      *runtime._plugin_skill_roots,
  ]
  ```
  `runtime_assembly._load_contributions`、`skills_recompose.refresh_skills` 与 `skills_recompose.rediscover` 三处全部改用 `effective_skill_roots(runtime)`，保证 `/skills` 或文件监听刷新时 App 内置 skills 不会丢失，也不会误扫全局 `~/.agents/skills`（当 `include_shared_agent_skills=False` 时）。
- **主/子分离过滤**：
  - 经过 `active_skills()`（去掉用户在 settings 中禁用的 skill）后的完整列表存放在模块级 `_ALL_SESSION_SKILLS: WeakKeyDictionary[Runtime, list[Skill]]` 中（不给 `Runtime` 增加实例属性）；
  - 若 `runtime.profile.skill_filter is not None`，主代理可见列表 `runtime.skills = [s for s in all_skills if runtime.profile.skill_filter(s)]`；
  - 由 `runtime.skills` 同时驱动 `<skills>` 系统提示词索引与 `read_skill` 工具可读取白名单；
  - 具名子代理在 §5.4 中从 `_ALL_SESSION_SKILLS[runtime]`（而非被主代理窄化后的 `runtime.skills`）按自身 `sub_profile.skill_filter` 过滤，实现“主代理看不到某子代理专属技能、但子代理可见”的精细隔离。
- **App 级斜杠命令装配**：
  - 在 `zenagent/app/commands.py` 的 `build_default_commands(services)`（或紧随其后在 `adopt_frontend_stack` 中）遍历 `app.commands`，将每个 `AppCommandSpec` 注册进 `CommandRegistry`。若命令名与上游内置命令冲突，App 声明以显式覆写为准（允许下游替换或屏蔽不适用命令，如屏蔽编程专用行为）并记录一条 debug 日志；`rpc` 的 `commands` 列表自动透出这些斜杠命令。

---

### 5.4 具名 Subagent Profile 注册表与权限天花板（`zenagent/tools/task.py` & `zenagent/agent/subagents_runtime.py`）

#### 5.4.1 `task` 工具参数与发现

- 在 `_build_task_tool`（`runtime_assembly.py`）传入 `app.subagent_profiles` 与 `main_profile_before_tool_call=runtime.profile.before_tool_call` 及 `session_skills=lambda: all_session_skills(runtime)`。当 `coding_scaffolding=False` 但 `app.subagent_profiles` 非空时，仍照常构建 `runtime.task_tool`（若主代理 `main_profile.tools_allow` 存在，同样按白名单决定主代理自身是否可见 `"task"`）。
- **Schema 向后兼容**：
  - 当 `subagent_profiles` 为空时，`task` 工具的 JSON Schema 保持与当前完全一致（无 `profile` 字段，不增加任何 token）；
  - 当 `subagent_profiles` 非空时，向 `parameters["properties"]` 增加可选字符串属性 `"profile"`，带 `"enum": [p.id for p in subagent_profiles]`，并在 `"description"` 中附上每个角色的 `id: description` 列表。
- **解析与校验**：
  - 若模型传入了 `profile`（非空字符串），在注册表按 `id` 精确查找；找不到立即返回 `ToolResultAgent(..., is_error=True, error_kind="invalid_arguments")`，错误信息列出合法 `profile` id。
  - 若未传 `profile`（省略或为空），保持默认匿名子代理路径（使用父代理工具全集过滤、`task_child_system`、以及继承主代理 `main_profile.before_tool_call` 策略）。

#### 5.4.2 严格权限天花板与能力装配算法

当启用具名 `sub_profile` 时，按以下顺序组装子代理（不可颠倒）：

1. **工具候选集计算**：
   - 取父会话当前实时可用工具 `available`（若 `worktree=True` 且 `auto=True`，先经 `rebind_tools(available, lease.path)` 重绑定 cwd）；
   - **主/子同构 `read_skill` 门控与白名单过滤**：
     - 判断 `allow_skill_tool = sub_profile.skills and (sub_profile.tools_allow is None or "read_skill" in sub_profile.tools_allow)`；
     - 若 `sub_profile.tools_allow is not None`，先收窄基础工具：`candidates = [t for t in available if t.name in sub_profile.tools_allow]`；否则 `candidates = list(available)`；
     - 合并 `sub_profile.extra_tools`（按工具名去重：`extra_tools` 覆盖同名候选或追加新工具）；
     - **子代理 Skills 注入**：仅当 `allow_skill_tool` 为 `True` 且 `session_skills` 非空、按 `sub_profile.skill_filter` 过滤后得到的 `sub_skills` 非空时，构建子代理专属 `build_skill_tool(sub_skills, max_body_bytes=...)` 加入/覆盖候选集（确保子代理只能读到过滤后的技能正文）；否则 `sub_skills = []` 并从候选集中剔除任何 `read_skill`；
   - **强制权限天花板终审**：对候选集中的**每一个工具**（包括 `extra_tools`！）强制执行 `child_allowed(tool, auto=auto)`：
     - 凡命中 `_CHILD_TOOL_DENYLIST`（`task`, `ask`, `wait`, `todo`, `rewind`）或 `_CHILD_TOOL_DENY_PREFIXES`（`memory`, `checkpoint`）者**一律剔除**；
     - 当父会话不是 `auto` 模式（即 `plan` 或 `ask`）时，仅保留 `tool.approval == "read"` 的只读工具，任何写/执行工具（哪怕列在 `tools_allow` 或 `extra_tools` 中）一律剔除。
2. **模型与思考深度解析**：
   - 按 §5.1 优先级确定 `live_model`、`live_key`、`live_thinking`（注意在 `sub_profile.model_override` 生效时也要走 `resolve_model` 解析并按该模型重新生成 `child_session_id = session_id_for(live_model)`，避免 opencode-go 等按 session id 路由的网关报错）。
3. **系统提示词拼装**：
   - 若 `sub_profile.system_prompt_builder is not None`，构造 `PromptBuildContext(cwd=effective_cwd, root=parent_root, tool_names=tuple(t.name for t in child_tools), mode=parent_mode, profile_id=sub_profile.id, is_subagent=True)` 并调用得出基础提示词；
   - 否则，沿用 `render(read_block("task_child_system"), {"child_tools": ...})`；
   - 仅当 `allow_skill_tool` 为 `True` 且 `sub_skills` 非空时，追加渲染 `skills` 索引块（仅包含 `sub_skills`）；
   - 若 `sub_profile.extra_prompt.strip()` 非空，追加该段文本。
4. **拦截器链**：
   - `child_gate = compose_before_tool_call(worktree_gate_if_any, before_tool_call, sub_profile.before_tool_call)`；
   - 确保底层 `PermissionBroker` 仍作为最终兜底网关拦截一切越界读写与危险命令。
5. **可观测性记录**：
   - `_TaskRecorder.start()` 与 `details` 中的子代理显示名在具名模式下可记为 `name`（若调用方未传 `args["name"]`，默认取 `sub_profile.id`），并在 `details` 中附加 `"profile": sub_profile.id`（未用具名 profile 时不加该键，保持既有结构不变）。

---

### 5.5 RPC 扩展命名空间 `ext` 与 `ext_event`（`zenagent/cli/rpc/ops_ext.py`）

#### 5.5.1 线缆格式（Wire Contract）

1. **请求帧（Client → Server）**：
   ```json
   {
     "type": "ext",
     "id": "req-1",
     "ns": "lingqi.auth",
     "op": "login_status",
     "params": {},
     "project": "/abs/path/optional",
     "session": "/abs/path/optional.jsonl"
   }
   ```
   - `ns`：必需非空字符串，命名空间（例如 `"lingqi.auth"`、`"lingqi.sync"`、`"bot.channel"`）；
   - `op`：必需非空字符串，操作名；
   - `params`：可选 JSON object（省略时默认视为 `{}`；若传非 `dict` 类型则报错）。
2. **成功响应帧（Server → Client）**：
   ```json
   {
     "type": "result",
     "id": "req-1",
     "ok": true,
     "data": { "loggedIn": true, "balance": 1200 },
     "project": "...",
     "session": "..."
   }
   ```
   - **约定**：所有 handler 返回值统一装入 `"data"` 字典（若 handler 返回 `None` 则 `"data": {}`），绝不平铺到顶层响应，防止业务键覆盖 `"type"` / `"id"` / `"ok"` / `"project"` / `"session"`。
3. **失败错误帧（Server → Client）**：
   - 公开业务异常 `ExtRpcError(code: str, message: str, params: dict[str, str] | None = None)`（导出自 `zenagent.app.app_spec` 或 `zenagent.cli.rpc`）：
     直接转化为结构化错误帧：`{"type": "error", "id": req_id, "code": exc.code, "message": exc.message, "params": exc.params}`。
   - 路由与入参错误：
     - 缺少/非法 `ns`、`op` 或非 object `params` → `code="ext_invalid_request"`；
     - 未注册 `(ns, op)` → `code="ext_unknown_op", params={"ns": ns, "op": op}`；
     - 命中 Slot handler 但携带无效 `session` → `code="session_invalid"`；命中 Slot handler 但当前无打开项目/匹配项目 → `code="no_project"`；
     - 未捕获异常 → 记录 `logger.exception(...)`，对线缆只返回脱敏帧 `code="ext_failed", message="extension request failed"`（不泄漏堆栈或绝对路径，符合既有 I3 脱敏约束）。
4. **主动推送事件帧（Server → Client）**：
   ```json
   {
     "type": "event",
     "project": "...",
     "session": "...",
     "event": {
       "type": "ext_event",
       "ns": "lingqi.sync",
       "event": "conflict_detected",
       "data": { "docId": "ch012" }
     }
   }
   ```
   - Host 级发送的 `ext_event` 不带 `project` / `session`（与 `automations` 事件一致）；Slot 级通过 `RpcServer._send` 自动附加 `project` 与 `session`，供 Spec 2 前端路由器精准投递到对应会话/面板。
5. **`hello` 握手响应补充**：
   - 当进程激活了 `ZenAppSpec` 时，`RpcHost` 与 `RpcServer` 的 `hello` 响应增加可选字段 `"app": app.id`（未激活时不添加该键，保持已有测试完全兼容）。

#### 5.5.2 双层上下文与路由规则

定义两个轻量上下文对象（放在 `zenagent/app/app_spec.py` 或 `zenagent/cli/rpc/ops_ext.py`，通过 `TYPE_CHECKING` 隔离循环导入）：

- **`ExtHostContext`**（传递给 `rpc_host_handlers` 与 `on_host_start`/`on_host_close`）：
  - `app: ZenAppSpec`
  - `active_root: Path | None`（当前活跃 slot 的工程根目录，无项目时为 `None`）
  - `resident_projects: tuple[dict[str, str], ...]`（当前常驻 slots 的 `key/root/session` 只读快照）
  - `emit_event(ns: str, event: str, data: dict[str, Any] | None = None) -> None`（线程/协程安全推送 Host 级 `ext_event`）
  - `upsert_providers(providers: Sequence[ProviderConfig]) -> None`（更新 Host 级运行期 `ProviderConfig` 缓存供后续新 spawn 的 slot 继承，并同步插入/替换当前所有 resident slots 的 `runtime.catalog`）
  - `get_slot_context(project: str | Path | None = None, session: str | Path | None = None) -> ExtSlotContext | None`（方便后台任务主动向指定 slot 发事件或读取其 runtime）
- **`ExtSlotContext`**（传递给 `rpc_slot_handlers` 与 `on_slot_start`/`on_slot_close`）：
  - `app: ZenAppSpec`
  - `runtime: Runtime`
  - `chat: ChatController | None`
  - `root: Path` / `cwd: Path` / `session_path: Path`
  - `upsert_providers(providers: Sequence[ProviderConfig]) -> None`（向当前 slot 的 `runtime.catalog` 插入或替换指定 `ProviderConfig`，使 `/model`、RPC `models` / `model` 与 `task(model=...)` 立即可见最新模型列表）
  - `emit_event(ns: str, event: str, data: dict[str, Any] | None = None) -> None`（推送绑定当前 slot 的 `ext_event`）

**路由决策树**：
1. **`RpcHost._handle_line` 收到 `kind == "ext"`**：
   - 调用 `ops_ext.dispatch_host_ext(host, request, request_id)`：
   - 先校验 `ns`、`op`、`params` 合法性；
   - 查找当前激活 `ZenAppSpec`（从 `host._options.app` 读取）：
     - 若 `(ns, op)` 命中 `app.rpc_host_handlers` → 直接构造 `ExtHostContext` 并执行 handler（同步或 `await`），返回结果；**不检查项目或 slot 是否存在**。
     - 若 `(ns, op)` 命中 `app.rpc_slot_handlers` → 先检查 `host._session_unserved(request, "ext")`（仅当请求显式带 `session` 且找不到对应 slot 时拒绝 `"session_invalid"`），再按 `host._slot_for(request)` 解析目标 slot（无项目拒绝 `"no_project"`），然后交 `slot.server` 执行 `ops_ext.dispatch_slot_ext(slot.server, request, request_id)`。
     - 均未命中（或无激活 `app`）→ 返回 `code="ext_unknown_op"`。
   - 注：因为 `kind == "ext"` 不进入 `SESSION_ADDRESSED_KINDS` 静态集合，所以带 `session` 字段调用 Host 级操作（即使该 session 已关闭或未驻留）也不会被 `RpcHost` 前置拦截。
2. **Standalone `RpcServer._handle_line`（无 `RpcHost` 包裹时，如测试或单槽位模式）**：
   - 将 `"ext"` 并入 `RpcServer._handle_line` 现有第 588 行的 `if kind in (..., "ext"):` 元组，委托给 `ops_ext.dispatch_server_ext(server, request, request_id)`；
   - 先查 `app.rpc_slot_handlers`，未命中再回退查 `app.rpc_host_handlers`，最后未命中报 `code="ext_unknown_op"`。

#### 5.5.3 生命周期钩子与协议契约同步（含 Builder Check 工程裁决）

- **Host 生命周期**：在 `zenagent/cli/rpc/cli.py` 启动 `RpcHost` 后（进入 `host.run()` 前）异步执行 `app.on_host_start(host_ctx)`；若 `on_host_start` 抛出异常则中止启动并清理退出（不进入服务循环）；在 `finally` 关闭 host 时执行 `app.on_host_close(host_ctx)`（记录异常并吞掉，不阻塞退出窗口）。
- **Slot 生命周期** *(工程裁决)*：
  - `RuntimeSlot.adopt` **保持同步签名**，避免破坏既有调用方与单测；
  - `app.on_slot_start(slot_ctx)` 在 `RpcHost` 完成 slot 接入的异步时机执行（`cli.py` 对初始 slot 在 `host.run()` 前调用，`RpcHost._build_slot` 在新建/自动化私有 slot 接入时调用；无 `RpcHost` 包裹的独立 `RpcServer` 仅作为单元测试或直连适配，不强制要求触发 host/slot 生命周期）；若 `on_slot_start` 抛出异常，回滚关闭该刚创建的 `RuntimeSlot` 并向上拒绝启动或 `project open`；
  - `app.on_slot_close(slot_ctx)` 在 `RuntimeSlot.close()` 内于 `runtime.close()` 之前异步执行；异常记录日志后吞掉，确保资源回收与 3s 关闭预算不被阻塞；
  - 自动化后台私有 slot（`slot_pool.spawn_private_slot` 通过 `host._build_slot` 创建）与前台交互 slot 统一走上述生命周期，保证场记等后台任务也能拿到就绪的下游 slot 上下文。
- **协议注册与 TS 生成** *(工程裁决)*：
  - `zenagent/cli/rpc/protocol/_chat.py`（`OPS`）与 `_host.py`（`HOST_OPS`）补齐 `"ext"` 请求模型（`ns: STRING(required=True)`, `op: STRING(required=True)`, `params: record(ANY)`）和响应形如 `{"data": record(ANY)}`；
  - `tests/test_rpc_protocol.py` 锁定 `protocol.EVENT_TYPES` 必须全部是内核 `zenagent/events.py::AgentEvent.type` 的字面量，线缆专用事件（如 `approval_request`、`ask_request`、`terminal`、`browser`、`automation_changed`）均不进入 `EVENT_TYPES`。因此 **`ext_event` 遵循既有线缆专用事件惯例，不加入 `protocol.EVENT_TYPES`，也不改动内核 `AgentEvent`**；
  - `desktop/src/rpc/types.ts` 的 `REQUEST_KINDS` 加入 `'ext'`，重新运行 `scripts/gen_rpc_ts.py` 更新 `wire.gen.ts`；
  - `desktop/src/rpc/types-events.ts` 中 `AgentEventFrame.type` 加入 `'ext_event'`，新增可选字段 `ns?: string`、`event?: string`，并将既有 `data?: string`（`terminal` / `browser` 使用）放宽为 `data?: string | Record<string, unknown>`，使线缆结构类型兼容并支持 Spec 2 进一步收窄为 `ExtEventFrame`。

---

## 6. 留给实现者的自由度（What's Left to the Builder）

以下工程细节不改变外部契约，交由实施阶段结合代码现状自行定夺：
1. `WeakKeyDictionary` 辅助存储与模块拆分位置（例如将 `_ALL_SESSION_SKILLS` 放在 `zenagent/app/skills_recompose.py`，将 `ops_ext.py` 放在 `zenagent/cli/rpc/ops_ext.py`）；
2. `RpcHost._handle_line` 为接纳 `"ext"` 同时压低或维持 `cx <= 32` 而做的分支表驱动整理（例如合并已有单行 `if kind == ...:` 分发）；
3. `ExtHostContext` / `ExtSlotContext` 的具体实现类结构及 `threadsafe` event loop 投递辅助（若后台线程需要调用 `emit_event`，可选用 `loop.call_soon_threadsafe` 包装）。

---

## 7. 验收标准（Acceptance Criteria）

1. **零劫持隔离**：在同一环境中存在模拟 `zenagent.apps` entry point 的情况下，不传 `--app` / `ZENAGENT_APP` / `app=` 启动 `Runtime.bootstrap` 或 CLI/RPC 时，行为与当前完全一致（读取 `~/.zenagent`，不加载下游 profile/tools/RPC）。
2. **数据目录与沙箱围栏隔离**：通过 `ZenAppSpec(home_dir_name=".lingqi", include_shared_agent_skills=False)` 启动时，`settings.json`、`config.toml`、`plugins/`、`projects/`、`skills/` 全部分离至 `~/.lingqi`；工程层读写 `<root>/.lingqi/`；不扫描 `~/.agents/skills`；`safety.classify_write_path` 与 `sandbox` 将 `~/.lingqi/settings.json` 判定为 `protected`。
3. **组合式 Prompt 与既有契约共存**：
   - `RuntimeOptions(system_prompt="X")` 仍完全覆盖且不包含 skills/context/memory/mode；
   - `AgentProfile(system_prompt_builder=...)` 替换 coding 基础块（不含 `bash`/`todo` 编程说明），同时正确保留 `<skills>`、`context_files`、`memory` 与 `extension_sections`，且 `set_mode` 时重算 builder 而不追加 `plan_mode.md`/`auto_mode.md`。
4. **`before_tool_call` 责任链**：叠加同步/异步 `profile.before_tool_call` 后，上游 `PermissionBroker` 拦截优先执行；上游放行后下游返回 `{"block": True}` 可阻断工具，返回 `{"args": {...}}` 可改写参数并经过 schema 复验。
5. **App 级 Skills 与刷新**：`ZenAppSpec.skill_roots` 在启动与 `refresh_skills()` 后均可发现，且主代理受 `main_profile.skill_filter` 约束（prompt 索引与 `read_skill` 同步收窄）。
6. **具名 Subagent Profile 与权限红线**：
   - 未定义 `subagent_profiles` 时 `task` 工具 schema 不含 `profile` 字段（且 `coding_scaffolding=False` 时不生成 `task_tool`）；
   - 定义 `subagent_profiles` 后，即使 `coding_scaffolding=False` 仍正常构建 `task_tool`；`task(profile="...")` 正确应用该角色的 prompt builder、工具白名单、模型覆盖、专属 `skill_filter` 与 `before_tool_call`；
   - `sub_profile.tools_allow` 与主代理同构门控 `read_skill`（未将 `"read_skill"` 列入 `tools_allow` 时即使 `skills=True` 也不暴露 `read_skill` 或 `<skills>` 索引）；
   - 即使 `sub_profile` 在 `tools_allow` 或 `extra_tools` 中声称允许 `task` / `todo` / `memory_write` / `write_file`（在父会话 `ask` 模式下），子代理也**绝不可见且不可调用**。
7. **RPC `ext` 双层路由与脱敏**：
   - Host 级 `(ns, op)` 在无任何打开项目（`slots` 为空）时正常返回 `{"type": "result", "ok": true, "data": ...}`；
   - Slot 级 `(ns, op)` 在未开项目时返回 `code="no_project"`，指定错误 session 时返回 `code="session_invalid"`，命中后能读写对应 `runtime` 并发送带 `project`/`session` 标签的 `ext_event`；
   - 业务抛出 `ExtRpcError` 返回指定 `code`/`message`；未捕获异常返回 `code="ext_failed"` 且不泄露内部路径或堆栈。
8. **自定义网关 `ProviderConfig` 注册/刷新与 `[providers.custom.<id>]` 多协议支持**：
   - `ZenAppSpec(providers=..., stream_fn=...)` 与 `upsert_providers` 刷新后，`ModelManager.entries()`、`apply_model_switch` 与 `resolve_task_model` 在 `api_key_env=""` 下无需静态环境变量即可列出、切换并调用主/子代理；
   - `config.toml` 中 `[providers.custom.gateway]` 省略顶层 `adapter`、在 `models` 中分别声明 `anthropic-messages` 与 `openai-completions` 时可正常解析并路由至对应 adapter；若某模型既无自身 `adapter` 又无顶层 `adapter`，加载配置时抛出明确 `ValueError`。
9. **全仓门禁全绿**：`pytest`（含 `tests/test_rpc_contract.py`、`tests/test_cli_flags.py`、`tests/test_architecture_gate.py`）、`python scripts/check_shape.py`、`python scripts/gen_rpc_ts.py --check`、`mypy zenagent` 与 `ruff check` 全部通过。
