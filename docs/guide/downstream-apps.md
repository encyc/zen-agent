# 构建下游产品（App SDK 与桌面壳槽位）

当你需要基于 ZenAgent 的 Python 内核与桌面壳构建**独立发行的垂直产品**（例如网文创作助手、客服/运营机器人、领域工作台），而不希望 fork 整个仓库，也不希望暴露通用编码代理的 `bash` / Git / 终端面板时，可以使用 v0.20.0 引入的 **App SDK（`ZenAppSpec`）** 与 **构建期桌面壳（`@zenagent/desktop/shell`）**。

> **核心原则**：
> - **显式激活、绝不劫持**：安装下游包不会改变默认 `zen` 的行为；只有通过显式传入 `ZenAppSpec`、`--app <id>` 或 `ZENAGENT_APP=<id>` 才会激活下游产品。
> - **全隔离状态目录**：配置、会话、MCP、Skills、崩溃日志与 REPL 历史可全部收口到下游自有隐藏目录（如 `~/.lingqi` 与 `<project>/.lingqi`）。
> - **构建期装配桌面壳**：不做运行期动态插件加载；下游维护极薄的 Tauri + Vite 入口（自有图标、Bundle Identifier 与 sidecar），通过 `ZenShellConfig` 注入 7 个 UI 槽位并裁剪内置编码面板。

---

## 一、Python 侧：声明并注册 `ZenAppSpec`

### 1. 声明产品装配规范

在下游包中创建一个返回 `ZenAppSpec` 的工厂函数（或常量）：

```python
from pathlib import Path
from zenagent.agent.hooks import PromptBuildContext
from zenagent.app.agent_profile import AgentProfile
from zenagent.app.app_spec import AppCommandSpec, ExtRpcError, ZenAppSpec
from zenagent.app.command_types import CommandResult
from zenagent.providers.catalog import Model, ProviderConfig
from zenagent.providers.compat import CompatFlags
from zenagent.types import Cost


def build_base_prompt(ctx: PromptBuildContext) -> str:
    return (
        f"You are a story co-writer working in {ctx.root.name} (mode={ctx.mode}).\n"
        f"Available tools: {', '.join(ctx.tool_names) or '(none)'}."
    )


def build_app_spec() -> ZenAppSpec:
    cloud_model = Model(
        id="story-pro",
        provider="lingqi",
        api="openai-completions",
        base_url="https://api.lingqi.example/v1",
        context_window=128000,
        max_tokens=8192,
        reasoning=False,
        cost=Cost(),
        compat=CompatFlags(),
    )
    cloud_provider = ProviderConfig(
        id="lingqi",
        name="Lingqi Cloud",
        base_url=cloud_model.base_url,
        api_key_env="",  # 空字符串表示免静态环境变量（由自定义 stream_fn 动态注入鉴权头）
        adapter="openai-completions",
        models=[cloud_model],
    )

    main_profile = AgentProfile(
        id="writer",
        label="Story Co-Writer",
        tools_allow=("read_skill",),          # 收窄内置编码工具白名单
        extra_tools=(),                       # 注入领域工具（AgentTool）
        system_prompt_builder=build_base_prompt,
        skill_filter=lambda s: not s.name.startswith("internal-"),
        model_override="lingqi/story-pro",
        before_tool_call=my_domain_policy_hook,
    )

    continuity_subagent = AgentProfile(
        id="continuity_checker",
        description="Checks plot holes and timeline continuity across chapters.",
        tools_allow=("read_skill",),
        extra_tools=(),
        system_prompt_builder=lambda ctx: f"Continuity checker ({ctx.profile_id})",
        skill_filter=lambda s: s.name == "continuity",
        model_override="lingqi/story-pro",
        thinking_override="low",
        before_tool_call=block_destructive_doc_ops,
    )

    return ZenAppSpec(
        id="lingqi",
        name="Lingqi AI",
        home_dir_name=".lingqi",              # 全局数据目录：~/.lingqi
        project_dir_name=".lingqi",           # 项目内目录：<root>/.lingqi
        coding_scaffolding_default=False,     # 默认关闭编码脚手架（journal/auto-titler等）
        include_shared_agent_skills=False,    # 不混入宿主共享编码 Skills
        skill_roots=(Path(__file__).parent / "skills",),
        providers=(cloud_provider,),
        stream_fn=my_authenticated_stream_fn, # 可包装底层 stream_fn 动态注入 Token/计费头
        main_profile=main_profile,
        subagent_profiles=(continuity_subagent,),
        commands=(
            AppCommandSpec(
                name="outline",
                description="Show current story outline",
                handler=handle_outline_command,
            ),
        ),
        rpc_host_handlers={"lingqi.auth": {"status": auth_status, "login": auth_login}},
        rpc_slot_handlers={"lingqi.doc": {"tree": doc_tree}},
        on_host_start=on_host_start,
        on_slot_start=on_slot_start,
    )
```

### 2. 三种激活方式

1. **下游自有入口（推荐用于独立发行 sidecar）**：
   - CLI / RPC 入口：`zenagent.cli.main.main(argv, app=build_app_spec())` 或 `zenagent.cli.rpc.cli.main(argv, app=build_app_spec())`。
   - Python 嵌入：`await prepare(RuntimeOptions(root=..., app=build_app_spec()))`。
2. **`entry_points` 注册 + CLI / 环境变量显式激活**：
   在下游包的 `pyproject.toml` 中声明：

   ```toml
   [project.entry-points."zenagent.apps"]
   lingqi = "lingqi_app.spec:build_app_spec"
   ```

   启动时显式指定：

   ```bash
   zen --app lingqi
   zen rpc --app lingqi
   # 或通过环境变量
   ZENAGENT_APP=lingqi zen rpc
   ```

> 显式传入空选择器（如 `zen --app=""`）会以退出码 `2` 报错，绝不会静默回退到默认 `zen`。

---

## 二、核心装配机制与安全不变量

### 1. 独立目录与安全围栏
- 激活 `ZenAppSpec` 后，`project.configure_app_dirs(home_dir_name, project_dir_name)` 会将以下路径全部重定向至下游目录：
  - 全局配置 `config.toml`、`settings.json`、`mcp.json`、`plugins/installed`、崩溃日志 `logs/`、REPL `history`、全局 `skills/` 与 `commands/`；
  - 项目内配置 `<root>/<dotdir>/config.toml`、`mcp.json`、`memory/`、`AGENTS.md`、`skills/`、`commands/`；
  - `app/safety.py` 与 `tools/sandbox.py` 同步动态保护下游根目录及敏感文件。
- 同一进程内不得二次切换为不同的 `home_dir_name`（会抛出 `RuntimeError`）。

### 2. 组合式 System Prompt 与 `before_tool_call` 责任链
- **`system_prompt_builder(ctx: PromptBuildContext) -> str`**：只替换基础角色/工作流段，**自动保留** `<skills>` 索引、上下文文件与扩展片段装配管线，且在 `set_mode()` 切换模式时自动重算而不混入编码专属的 `plan_mode.md` / `auto_mode.md`。
- **`compose_before_tool_call`**：上游 `PermissionBroker` 始终作为底层安全兜底，下游 `main_profile.before_tool_call` / `sub_profile.before_tool_call` 依次串联。支持 2/3/4 参同步或异步 hook；任一层返回 `{"block": True, "reason": "..."}` 立即短路阻止执行；若改写了 `{"args": ...}`，内核会向后传递并在执行前重新跑 JSON Schema 校验。

### 3. 自定义多协议网关与热更新 Provider
- 在 `config.toml` 中，`[providers.custom.<id>]` 支持顶层 `adapter` / `api_key_env` 缺省，并在每个 model 上分别声明 `adapter` 与 `base_url`，方便接入多协议聚合网关。
- 当 `ProviderConfig.api_key_env == ""` 时，`api_key_for` 返回 `""`（而非 `None`），视为无需静态环境变量的免密/动态鉴权网关，不会触发缺少 API Key 的错误横幅。
- 在 RPC Host 运行期间，调用 `ExtHostContext.upsert_providers(providers)` 后：
  - 所有**已常驻 Slot** 会立即刷新 catalog 并可切换至新模型；
  - 后续通过 `project open` **新建的 Slot** 也会在 `prepare()` 启动阶段自动继承（同时保留用户 `config.toml` BYOK 的最终覆盖优先级）。

### 4. 具名 Subagent Profile 注册表
- 当 `coding_scaffolding=True` 或 `app.subagent_profiles` 非空时，`task` 工具自动可用并暴露 `profile` 参数。
- 具名子代理复用与主代理同构的 `AgentProfile`（支持 `system_prompt_builder`、`tools_allow`、`extra_tools`、`skill_filter`、`model_override`、`thinking_override`、`before_tool_call`）。
- **权限天花板不可突破**：无论 `sub_profile.extra_tools` 中传入什么工具，最终都会经过 `child_allowed(tool, auto=auto)` 过滤——禁止递归调用 `task`、禁止越过父会话权限模式（如 `ask` 模式下过滤 `approval="write"` 工具）、禁止子代理修改父会话共享状态。

---

## 三、Host / Slot RPC `ext` 与 `ext_event`

下游无需修改 `zenagent` 的核心 `REQUEST_KINDS` 契约，只需通过固定类型 `type: "ext"` 与推送事件 `type: "ext_event"` 即可扩展任意业务接口：

### 请求与响应格式
```json
// 客户端 -> 服务端
{"type": "ext", "id": "e1", "ns": "lingqi.auth", "op": "status", "params": {"refresh": true}}

// 服务端 -> 客户端（成功）
{"type": "result", "id": "e1", "ok": true, "data": {"loggedIn": true}}

// 服务端 -> 客户端（业务错误：handler 抛出 ExtRpcError("doc_locked", "locked", {"doc": "ch1"})）
{"type": "error", "id": "e1", "code": "doc_locked", "message": "locked", "params": {"doc": "ch1"}}
```

- **Host 级（`rpc_host_handlers`）**：承接不依赖项目的全局能力（登录态/Token 刷新、会员积分、云端项目列表）。即使当前无已打开项目、或请求携带已关闭的旧 `session` 字段，仍会直接命中 Host handler。
- **Slot 级（`rpc_slot_handlers`）**：承接绑定当前项目/会话的能力（文档树、大纲/伏笔索引、双向同步、内联表单提交）。无打开项目时返回 `code: "no_project"`。
- **服务端推送（`ctx.emit_event(ns, event, data)`）**：线程/协程安全（跨工作线程调用会自动通过 `loop.call_soon_threadsafe` 投递回事件循环），发出线缆帧：

  ```json
  {
    "type": "event",
    "project": "/path/to/book",
    "session": "/path/to/session.jsonl",
    "event": {"type": "ext_event", "ns": "lingqi.sync", "event": "updated", "data": {"rev": 7}}
  }
  ```

- **错误码**：未注册操作返回 `ext_unknown_op`；请求字段非法返回 `ext_invalid_request`；未捕获异常或不可序列化返回值经脱敏后返回 `ext_failed`。

---

## 四、前端桌面壳：`@zenagent/desktop/shell`

`desktop/package.json` 导出了 `"./shell": "./src/shell/index.ts"`，下游前端工程在构建期引入 `ZenShellApp` 并传入 `ZenShellConfig` 即可组装完整桌面端：

```tsx
import { createRoot } from 'react-dom/client'
import {
  ZenShellApp,
  useShellRpc,
  useExtEvent,
  type ZenShellConfig,
  type StartupGateProps,
} from '@zenagent/desktop/shell'

function LoginGate({ children }: StartupGateProps) {
  const { ext } = useShellRpc()
  const [ready, setReady] = useState(false)
  // 未登录时独占视口渲染登录引导；放行后直接返回 children
  if (!ready) return <MyLoginView onDone={() => setReady(true)} ext={ext} />
  return <>{children}</>
}

const config: ZenShellConfig = {
  appId: 'lingqi',
  brand: {
    title: '灵器 AI',
    logo: ({ size }) => <LingqiLogo size={size} />,
  },
  features: {
    newChatButton: true,
    automationsNav: false,
    pluginsNav: false,
    builtinRightbarTabs: ['files', 'memory'],             // 隐藏 git / terminal / browser
    builtinSettingsTabs: ['appearance', 'models', 'conversation', 'about'],
  },
  slots: {
    startupGate: LoginGate,
    topbarRight: AccountBadge,
    sidebarBody: ({ defaultBody }) => <NovelProjectTree fallback={defaultBody} />,
    sidebarFooter: SyncStatusBar,
    rightbarTabs: [
      { id: 'outline', label: '大纲', icon: BookIcon, render: OutlinePanel },
    ],
    settingsSections: [
      {
        id: 'account',
        label: '账号与积分',
        group: 'account',
        groupLabel: '账号',
        icon: <UserIcon size={14} />,
        render: AccountSettings,
      },
    ],
    chatInlineRenderer: (ctx) => {
      if (ctx.kind === 'tool' && ctx.node.name === 'ask_story_form') {
        return <StoryInlineForm node={ctx.node} sessionPath={ctx.sessionPath} />
      }
      return null
    },
  },
}

createRoot(document.getElementById('root')!).render(<ZenShellApp config={config} />)
```

### 7 个 UI 槽位与前端 RPC Hooks 速查

| 槽位 / Hook | 作用 |
|---|---|
| `slots.startupGate` | 包裹就绪后的主视图；返回引导界面可拦截主界面挂载，返回 `children` 放行 |
| `slots.topbarRight` | 注入顶部栏右侧（账号/余额/同步状态徽章） |
| `slots.sidebarBody` | 接收 `{ defaultBody }`，可完全替换或包裹默认会话列表 |
| `slots.sidebarFooter` | 注入侧栏底部（默认设置/主题/通知按钮上方） |
| `slots.rightbarTabs` | 注入右栏 Tab、Overview 入口与 `+` 启动器（支持覆盖同名内置 Tab） |
| `slots.settingsSections` | 向设置页注入新分区与新分组（可覆盖同名内置设置项） |
| `slots.chatInlineRenderer` | 在工具行或助手回复中渲染结构化表单/领域卡片 |
| `useShellRpc()` | 获取 `{ ext, onExtEvent, projectRoot, sessionPath, connection }` |
| `useExtEvent(ns, op, handler)` | 自动订阅并清理 `ext_event`（内部使用 ref 保持最新回调，无重复退订） |

> 跨项目调用 `ext(ns, op, params, { project: '/other/book' })` 时，客户端不会自动附带当前窗口的 `session`，可直接命中目标项目的活跃 Slot。

---

## 源码对照

- Python App SDK 契约：`zenagent/app/app_spec.py`（`ZenAppSpec`、`ExtHostContext`、`ExtSlotContext`、`ExtRpcError`、`resolve_app_spec`）
- Profile 与组合钩子：`zenagent/app/agent_profile.py`（`AgentProfile`）、`zenagent/agent/hooks.py`（`PromptBuildContext`、`compose_before_tool_call`）
- 目录隔离与安全围栏：`zenagent/project.py`（`configure_app_dirs`、`app_dir_name`、`project_dotdir_name`）、`zenagent/app/safety.py`、`zenagent/tools/sandbox.py`
- 具名子代理：`zenagent/tools/task.py`（`build_task_tool`）
- RPC `ext` 路由与上下文：`zenagent/cli/rpc/ops_ext.py`（`dispatch_host_ext`、`dispatch_server_ext`、`_HostContext`、`_SlotContext`、`_StandaloneHostContext`）
- 前端 Shell 包与客户端：`desktop/src/shell/index.ts`、`desktop/src/shell/types.ts`、`desktop/src/shell/context.tsx`、`desktop/src/shell/filter.ts`、`desktop/src/rpc/client.ts`（`RpcClient.ext`、`RpcClient.onExtEvent`）
