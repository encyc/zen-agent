# MCP 项目级作用域与开关设计文档

**日期**：2026-12-24
**状态**：草稿（待评审）
**范围**：MCP 配置的 project 级管理（本项目启用/停用、全局 ↔ 项目作用域移动）、Desktop
`settings.mcp` 对应控件、以及变更即时应用到运行中的会话

---

## 1. 背景与目标（Intent & Why）

全局层 `~/.zenagent/mcp.json` 的 server 会进入**每一个项目的每一个会话**：两层按名字合并
（`zenagent/mcp/config.py:117`），合并结果里没有任何"启用/停用"的概念；一条定义也没有入口
从全局挪到项目（或反向）。桌面设置页只能 Test / Remove，只有内置 server 有开关
（`prefs.builtin_mcp`）。

实测代价：全局 10 个 server 让首轮请求 69,831 token 中约 55k 是 MCP 工具 schema；仅
`decision-engine-demo` 一个就有 129 个工具、23,268 token；不挂 MCP 的首轮是 15,186 token。

目标：

- **本项目开关**：在每个项目里独立决定哪些 server 在本项目加载——全局定义的 server 也能在
  本项目关掉，不影响别的项目。
- **作用域**：决定一条定义"属于全局还是这个项目"——一键在两层之间移动。
- **即时生效**：`settings.mcp` 里的开关/移动/增删改完立即重装配运行中的会话（不再等重启）。
- **缺省兼容**：没动过的项目和今天完全一样（全开）。

非目标：

- 不改 `mcp.json` 的条目语法（`servers` 下仍是 `command`/`url` + `env`/`headers`）。
- 不做按工具（tool）粒度的裁剪。
- 不改内置 server 的开关（已有 `prefs.builtin_mcp`）。
- 不改项目层 trust 的语义（未 trust 的项目层 server 仍被扣留）。

---

## 2. 模型

两个互相独立的概念：

1. **定义层（已有）**：全局 `~/.zenagent/mcp.json` / 项目 `<root>/.zenagent/mcp.json`，项目层
   同名整条覆盖全局。`source` 徽章显示定义所在层。
2. **本项目启停（新）**：每个项目一份**本机**状态
   `~/.zenagent/projects/<project-key>/mcp_state.json`：

   ```json
   {"disabled": ["metabase", "biohub"]}
   ```

   - 文件不存在 ⇒ 全部启用（与今天完全一致）。
   - 列表里的名字 ⇒ **本项目**不挂载（不管定义来自全局层还是项目层）。
   - 机器本机、不进 git、不进仓库目录（和 session/usage 同一处 `project_dir()`）。

运行时装配顺序（`zenagent/app/runtime/plugin_wiring.py::_load_runtime_mcp`）：

```
builtin(enabled) ∪ global ∪ project
  → --mcp-server 白名单（若给）→ profile.mcp_servers_allow（若给）
  → 项目层 trust 扣留（已有）
  → 本项目 disabled 过滤（新）
```

- `load_mcp_config()` 保持"定义全集"语义不变（设置页 listing 要看得到停用的行）。
- 过滤做成 `zenagent/mcp/config.py` 里的纯函数 `filter_disabled(configs, cwd)`，供装配调用、单测直调。
- 显式 `--mcp-file PATH` 不吃本项目 disabled（它是"就按这个文件来"的逃生门）。

### 新增底层函数（`zenagent/mcp/config.py`）

| 函数 | 语义 |
|---|---|
| `project_state_path(cwd) -> Path` | `project.project_dir(cwd) / "mcp_state.json"` |
| `load_project_disabled(cwd) -> set[str]` | 缺文件/坏文件 → 空集（坏文件按空处理，不炸启动） |
| `set_project_enabled(name, enabled, cwd) -> None` | 增删 `disabled` 列表；原子写 + `0600` |
| `move_mcp_server(name, target_layer, cwd) -> Path` | 取**有效定义**（项目层同名优先）→ 写入目标层 → 从源层删除 |

`move_mcp_server` 细则：

- 目标层 == 定义所在层：no-op，返回目标层路径。
- 目标层是 `project`：顺手 `trust_project_server(name, cwd)`（这是用户本人的动作，等价于
  `zen mcp trust`）。
- 目标层已存在同名条目：被移动的定义覆盖它（用户看到的是移动后的那一条）。
- 写目标层成功后才删源层（中途失败不留空洞）。

---

## 3. RPC 与 Desktop

### 线协议（`zenagent/cli/rpc/protocol/`，改完跑 `scripts/gen_rpc_ts.py`）

- `McpServerRow` 增加 `enabled: Field(BOOL)`（true = 本项目启用，即不在 `disabled` 里）。
- 新增 `mcp` 子操作：
  - `toggle` — 请求 `McpToggleRequest`：`{name, enabled}` → 响应 `{servers, problem}`
  - `scope` — 请求 `McpScopeRequest`：`{name, layer: "global"|"project"}` → 响应 `{servers, problem}`
- `add` / `remove` / `toggle` / `scope` 的响应统一带上 `apply_pending: bool`
  （additive；`builtin` 已有该字段）。
- 请求模型里不得出现 `id`/`type`（既有校验 `protocol.validate_registry()` 会拦）。

### Handler（`zenagent/cli/rpc/ops_skills.py`）

- `_mcp_rows()`：`enabled = name not in load_project_disabled(self.root)`。
- `_mcp` 的 if-chain 复杂度已 28（上限 30）——**把 add/remove/test 拆成各自方法**
  （`_mcp_add` / `_mcp_remove` / `_mcp_test`），再加 `_mcp_toggle` / `_mcp_scope`，不涨复杂度。
- 每个变更操作成功后走 `_apply_or_defer()`（同 `builtin` 用法，`getattr` 容错测试里的裸
  `SkillsOps`），返回 `apply_pending`。
- `add` 写到 `project` 层时也记 `trust_project_server`（补现有缺口：桌面里加的项目层 server
  现在下次启动会被扣留）。
- 错误路径复用现有 `failure_frame(..., code="mcp_failed", ...)`。

### Desktop（`desktop/src/ui/pages/McpSettings.tsx` + `catalogSlice.ts` + i18n）

每行（`McpRow`）新增：

- **启用开关**（`role="switch"`）：点 → `setMcpEnabled(name, !enabled)` → `mcp.toggle`；
  停用行状态显示「已停用」，Test / Remove 仍可用。
- **作用域操作**：
  - `source === 'global'` → 「移入本项目」（→ `mcp.scope layer=project`）
  - `source === 'project'` → 「设为全局」（→ `mcp.scope layer=global`）
  - 移到 `project` 且该行有 `env_keys` 或 `header_keys` 时，先弹 Armed 确认并提示
    「项目文件 `.zenagent/mcp.json` 可被提交，凭据会进 git」。
  - 移动失败时行内报错（i18n）。
- 生成类型 `desktop/src/rpc/wire.gen.ts` 由脚本产出，不手改。
- i18n 新键中英文成对加在 `desktop/src/i18n/messages-settings.ts`。

---

## 4. 约束与风险

- **缺省零感知**：没有 `mcp_state.json` 的项目行为不变。
- **凭据**：把带 `env`/`headers` 的定义移进项目层 = 写进可提交文件；UI 必须确认 + 提示，
  `docs/guide/mcp.md` 同步说明。
- **即时应用**：`reconfigure_plugins()` 在流式期间会抛 `RuntimeError` → `_apply_or_defer`
  延后到空闲，前端靠 `apply_pending` 显示"稍后生效"。
- **分层**：改动只落在 `zenagent/mcp/`（叶子）、`zenagent/app/runtime/plugin_wiring.py`、
  `zenagent/cli/rpc/`、`desktop/`；`zenagent/mcp/` 不新增 `app`/`cli` 依赖。
- 既定门禁全跑：`bash scripts/check.sh`、`bash scripts/check-desktop.sh`。
- 文档 `docs/guide/mcp.md` 补一节「项目级开关与作用域」。

## 5. 测试

- `tests/test_mcp_project_scope.py`（新）：
  - `mcp_state.json` 读写往返、0600、坏文件按空集。
  - `filter_disabled` 剔除停用项；不修改传入的 dict。
  - `move_mcp_server`：global→project 后源层无该条、项目层有；project→global 反向；
    目标层已有同名时被覆盖；移到 project 自动记 trust。
  - `_load_runtime_mcp` 集成：停用的 server 不出现在 `start_mcp` 的 configs 里。
- `tests/test_mcp_rpc.py`：
  - `list` 行带 `enabled`；
  - `toggle` 改写状态并反映在响应里；未知 name 报错；
  - `scope` 搬定义并反映在 `source` 上；
  - `add layer=project` 之后 `load_trusted` 含该 name。
- Desktop：`catalogSlice` 新 action 的帧发送（沿用现有 slice 单测套路，若无可加一个小 test）。
