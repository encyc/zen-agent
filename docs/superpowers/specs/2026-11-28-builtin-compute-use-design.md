# 内置 MCP：Computer Use（agent-desktop）

日期：2026-11-28
状态：待批准

## 意图与为什么

给 zen 一个**随版本发布的内置 MCP server**，把 Vercel 的 `agent-desktop` 包成「Computer Use」：
用户在桌面端设置页的 MCP 面板里能**显式看到它、自己决定装不装**；装上之后，zen 能通过操作系统的
无障碍树（macOS AX / Windows UIAutomation / Linux AT-SPI）看见并操作本机 app 的 UI。

为什么是这个形态：桌面端用户已经在用 zen 做「coding + 桌面里多点几下」的混合活，而今天 zen 对
桌面束手无策——`bash` 只能跑命令，浏览器/原生 app 的界面既读不到也点不了。自动化测试也是同一
需求的另一半：被测程序是 GUI 时，结论只能靠人去点。

为什么是 MCP 而不是 zen 自己的工具：`agent-desktop` 上游是一个 Rust CLI（61 条命令）+ C 库，
并以 `agent-desktop mcp` 提供标准 stdio MCP server（实测 75 个工具）。**它零凭据、自带与版本严格
一致的 agent 使用指南**（`skills get desktop` / `skills get platform`），不需要 zen 替它管凭据、
管 skill、管安装目录——因此它不是 zen 插件（`zenagent/plugins/`，那是给钉钉/飞书/企微这种
「要凭据 + 要附带 skill」的第三方连接器用的分发外壳），而是一个 **builtin MCP server**：和
`codegraph`、`playwright` 同一种东西，只是定义写在代码里而不是用户的 `mcp.json` 里。

## 对话里已经定下的事

| 决定 | 谁定的 |
| --- | --- |
| 内置 server 的归属走**方案 C**：定义写在代码里 + `settings.json` 存开关，不写 `mcp.json` | 用户选 |
| 版本 pin 在 **zen 代码里**：一个 zen 版本锁一个 `agent-desktop` 版本；MCP 上游出新版时由我们在发版前实测、通过才升 | 用户定 |
| 设置页要**显式展示** `agent-desktop`，label 显示为 **Computer Use**，用户自行选择是否安装 | 用户定 |
| 默认只暴露**一个代理工具** `desktop`；75 个原始工具用 `/desktop raw on` **会话内**切开 | 用户选 |
| 交付面：**桌面设置页 + `zen mcp` CLI**，TUI 只读展示 | 用户选 |
| 不做 sandbox（agent-desktop 自带 sandbox 子系统，本版不接） | 用户定 |
| 不为它新增第二道 zen 侧权限门禁，沿用现有审批 | 本设计（待确认） |

## 证据（实测，2026-11-28，npm `agent-desktop@1.3.1`）

用 zen 自己的 `McpClient` 直连 `npx -y agent-desktop@latest mcp`：

| 事实 | 数值 | 影响 |
| --- | --- | --- |
| 握手 + `tools/list` 耗时 | 2.0s（npx 已缓存） | 冷启动要下载 31.9MB 包，装的时候必须给进度/失败反馈 |
| MCP 工具数 | **75**（README 说 61 条命令；多出 sandbox/trace/session/skills 等） | 与「裸挂」冲突，见下 |
| 全部 `inputSchema` 体积 | **44,200 字节** | zen 现有**全部内置工具** schema 合计 7,445 字节、描述 6,406 字符（预算 20,000）。单这一个 server 就是全部内置的 5.9 倍 |
| `annotations` | 全部为 `null`，没有任何 `readOnlyHint` | 75 个工具在 `mcp/manager.py` 里全部落到 `approval="write"`，每个 click 都要确认 |
| `desktop_status` | `accessibility: denied`、`screen_recording: denied` | macOS 需要人工授权；这是**真正的**安全边界，zen 侧不该重复造 |
| `desktop_list_apps` | 返回 18KB 正常数据 | 无障碍树读取路径本身可用 |
| `desktop_skills_get` | 返回 10,102 字节的 agent 使用指南 | 指南可编程取用，且与二进制版本一致 |

## 目标

- `settings.json` 里一个开关决定 `compute-use` 这个内置 MCP server 是否存在；关掉等于它从未被配置。
- 桌面端 MCP 设置页有一个独立的「内置」区，展示 `Computer Use / compute-use / agent-desktop <pin> / Node.js 18+ (npx)`，一个按钮完成「安装并启用」与「停用」，失败要说清为什么（缺 npx、包下载失败、权限未授予）。
- 模型只看得到一个工具 `desktop`（约 1KB schema），通过 `action=` 分发到 75 个上游工具中的常用子集。
- `agent-desktop` 的 agent 指南以 skill 形式随包发布（`compute-use`），system prompt 只占一行 skill 索引。
- `/desktop raw on|off` 在会话内切换原始 75 个工具的可见性。
- 发版时升 MCP 版本只需改一个常量 + 一条 CHANGELOG。

## 非目标

- 不做 sandbox（`desktop_sandbox_*` 7 个工具不接）。
- 不做 zen 自己的「桌面安全模式」/白名单 app / 录制回放。
- 不改 MCP 内核协议（`mcp/client.py` 一行不改）。
- 不把 `agent-desktop` 二进制打进 PyPI wheel（见约束）。
- 不替换 `playwright` 那套浏览器 MCP：`agent-desktop` 对 Chromium/Electron 应用会开 DevTools 端口让
  `agent-browser` 接手 web 内容，两条路并存。

## 反目标（宁可砍功能也不要）

- **不能**让默认配置每轮请求多付 44KB schema。宁可少一个逃生路。
- **不能**让用户 `mcp.json` 里出现一条由 zen 写入、但 zen 升级后推不动的 `agent-desktop` 条目。
- **不能**让它成为 `--yes` 之外的隐式放行：启用 ≠ 免审批，审批语义完全沿用现有 gate。
- **不能**在 macOS 未授权时静默失败——必须是可读的一句话 + 一条下一步。

## 约束

1. **纯 Python 包不能变平台包。** `zenagent-py` 的依赖只有 `httpx`，`scripts/release-check.sh` 会校验
   wheel 内容与 kernel-only 安装。把 31.9MB 的平台特定二进制放进 wheel 会毁掉这个约束，因此
   server 定义随 zen 走、**二进制由 npm 拉**（`npx -y agent-desktop@<pin>`），版本号由代码 pin。
2. **运行时依赖 node。** `requires_runtime` 在插件体系里已存在（`zen.feishu` 用的就是这个字段），
   本设计沿用同一措辞：`Node.js 18+（npx）`。缺 node 时按钮不隐藏，但安装时立刻报可读错误。
3. **MCP 页目前只认两层 `mcp.json`。** `zenagent/cli/rpc/ops_skills.py::_mcp_rows()` 读
   `load_mcp_layers()`，插件贡献的 server 不出现在这里。内置区必须由新的数据源提供，不能靠
   「写进 mcp.json」来蹭显示。
4. **工具名带 server 前缀。** `mcp/manager.py::tool_name_for()` 产出 `mcp__compute-use__desktop_click`。
   server 名里的 `-` 是安全的（`_UNSAFE` 只替换 `[^A-Za-z0-9_-]`），所以 `compute-use` 可以保留连字符。
5. **prompt 预算是一门测试。** `tests/test_prompts_budget.py` 钉住 9000 总字符、单 block 与工具描述累计
   20000；新增 `tool.desktop` block 要进 `zenagent/prompts/spec.py::TOOL_BLOCK_NAMES` 与
   `tests/prompt_fixtures.py::TOOL_GOLDEN_NAMES`，并更新 prompt 版本与 CHANGELOG（`zenagent/prompts/CHANGELOG.md`）。
6. **分层。** `zenagent/mcp/builtin.py` 只能依赖 `mcp/` 与 `settings`；不得 import `app`/`cli`。
   `tests/test_layering.py` 是门禁。

## 方案

### 考虑过的三条路

| | A. 伪装成普通 `mcp.json` 条目 | B. 复用内置插件目录（`zenagent/plugins/data/`） | **C. 代码里的内置定义 + `settings.json` 开关** |
| --- | --- | --- | --- |
| 点「安装」写什么 | 往 `~/.zenagent/mcp.json` 写 `compute-use` | `install_builtin()` 拷 manifest 到 `~/.zenagent/plugins/installed/` | 只往 `settings.json` 写 `prefs.builtin_mcp` |
| 版本 pin 归谁 | **用户文件**，zen 升级推不动 | manifest 里的静态 command，同样会漂 | **代码**，随 zen 版本同步 |
| MCP 页能显示 | 能，但和用户自己的 server 混淆 | **不能**（且名字会变成 `zen.compute-use.desktop`） | 能，独立「内置」卡片 |
| 用户可否覆盖命令 | 能（事故面） | 不能 | 能覆盖 env/args，版本仍归我们 |
| 改动量 | 最小 | 中（MCP 页要认两个来源） | 中（新数据源 + 一组卡片） |

**选了 C。** A 的致命处正是需求本身：pin 在用户文件里的版本号，zen 发新版时拿它没办法，要做迁移
才能对齐——那就等于把版本管理做成了文件修补。B 走不通是因为它的价值（凭据、skill 打包、装卸状态）
我们一个都不需要，代价（双层命名、页面错位）却全要付。

### 结构

```
zenagent/mcp/builtin.py                 ← 新文件，唯一的版本 pin 就在这
    COMPUTE_USE_VERSION = "1.3.1"
    BUILTIN_SERVERS: dict[str, BuiltinServer]
    enabled_builtin_servers() -> dict[str, McpServerConfig]
    enable(name) / disable(name) / is_enabled(name)     # 读写 settings 的 prefs.builtin_mcp

zenagent/mcp/config.py::load_mcp_config()
    （末尾）servers = {**enabled_builtin_servers(), **servers}
    ← 用户层/项目层同名可覆盖；--no-mcp / --mcp-server 过滤在 plugin_wiring 里照旧生效

zenagent/tools/desktop.py               ← 新文件，代理工具（学 tools/lsp.py 的形状）
    build_desktop_tool(manager_getter) -> AgentTool
    action 分发 → manager.call("compute-use", "desktop_" + action, args)
    action="help" → 二进制自带指南（按 server 版本缓存）

zenagent/prompts/blocks/tools/desktop.md ← 约 700 字符的工具描述
zenagent/prompts/blocks/skills 索引       ← 走现有 skills 机制，不新开通道

zenagent/plugins/data/…                 ← 不动（它不是插件）
```

**代理工具的形状**（`action` 覆盖常用子集，其余靠 `raw on` 或后续补齐）：

```
action=snapshot | find | get | is | screenshot
       click | double_click | right_click | type | set_value | clear | focus | select | toggle
       press | scroll | scroll_to | hover | drag | wait
       launch | list_apps | list_windows | focus_window | close_app
       clipboard_get | clipboard_set | status | permissions
       help
```

- 参数沿 MCP 原名（`ref`、`text`、`app`、`predicate`…），不重新发明。
- **不**把 `desktop_` 前缀塞进 `action` 值里：模型写 `action=click`，分发时拼前缀。
- `help` 的结果按 server 版本缓存到 `~/.zenagent/cache/compute-use/<version>.md`，并计为 `read`。
- 代理工具 `approval="write"`；`action` 为 `snapshot/find/get/is/screenshot/status/permissions/help/list_*`
  时**动态降级为 `read`**——`permissions.py::tool_is_read_only()` 目前只看 `tool.approval`，所以这里
  走「工具声明 `approval="write"` + 门禁对只读 action 放行」的实现细节留给 builder（见「留给 builder」）。

**原始工具怎么切开**：`/desktop raw on` 把 `mcp__compute-use__*`（75 个）通过
`Runtime.tool_registry.set_active(name, True)` 逐个点亮再 `_recompose()`；`off` 反向。实现落点为
`zenagent/app/commands.py` 的新命令 `_desktop`（TUI 与 REPL 共用，`/mcp` 就是这个模式），
REPL 侧在 `zenagent/cli/repl.py` 的 `/mcp retry` 旁加一个分支。会话级，不写盘。

**代理工具何时存在**：`skills_recompose.recompose()` 里，`runtime.mcp is not None` 且 manager 认得
`compute-use` 时，把 `build_desktop_tool()` 加进工具列表；否则不加（server 未启用/连接失败 = 工具不存在，
模型不会看到 75 个不可用的名字）。

### 设置页

MCP 面板顶部新增「内置」区（`desktop/src/ui/pages/McpSettings.tsx`，与现有「MCP servers」并列）：

```
内置
┌────────────────────────────────────────────────────────────────────┐
│ Computer Use          compute-use        agent-desktop 1.3.1        │
│ 通过系统无障碍树看见并操作本机 app（macOS / Windows / Linux）。       │
│ 需要 Node.js 18+（npx） · 系统无障碍授权                              │
│                                          [ 安装并启用 ]  [ 查看指南 ] │
└────────────────────────────────────────────────────────────────────┘
```

- 未安装：一个「安装并启用」按钮 → 写 pref → `runtime.reconfigure_plugins()`（现有整机重装配路径）→
  用 `app/probes.py::probe_mcp_server()` 拉一次 `tools/list`（顺带把 npx 32MB 首装跑完）→ 成功则显示
  「已连接 · 75 个工具 · 已折叠为 desktop 一个工具」，失败则回滚 pref 并显示原因。
- 已安装：状态点（connected/failed/off）+ 「停用」+ 失败原因。
- 数据来源：新增 wire 形状 `BuiltinMcpRow`（`id / label / version / enabled / state / tools / requires_runtime / error`），
  由 `ops_skills.py` 的 `_mcp_result()` 与 `servers` 同级返回；`wire.gen.ts` 用
  `python3 scripts/gen_rpc_ts.py` 重生成（它自己有 staleness 检查）。
- TUI：`/mcp` 的输出里多一行 `compute-use: connected (75 tools → desktop)`；`/desktop raw on|off` 可用。
- CLI：`zen mcp` 列表加上内置行并标注为 builtin；`zen mcp enable compute-use` / `zen mcp disable compute-use`。

### skill

随包发布一个精简 skill `compute-use`（内容来自 `desktop_skills_get` 的 10KB 指南，压到 3-4KB：
loop 是什么、ref 属于哪个 snapshot、什么错误该重拍、权限被拒怎么办、什么时候该换 `raw on`）。
落点两个选项（留给 builder 择一，见下）：`zenagent/plugins/data/` 之外的内置 skill 根，或
`zenagent/skills.py` 新增一个「builtin skills 根」，由 `default_skill_roots()` 排在最后。

## 验收

- 开关打开后，`agent.tools` 里恰好出现一个 `desktop` 工具，**不出现**任何 `mcp__compute-use__*`。
- 关掉后重新装配，`desktop` 消失，`/mcp` 不再列出它。
- 关掉时 `load_mcp_config()` 不产生 `compute-use`，且 `McpManager` 不为它付任何连接成本。
- `/desktop raw on` 后 `agent.tools` 增加 75 个 `mcp__compute-use__*`，`off` 后回到 1 个。
- 未安装 node 时：按钮可点、错误可读、pref 回滚、不留下半个连接。
- 全离线测试：`npx` 路径不真跑（用 `tests/fixtures/mcp_echo_server.py` 那套 fake server 模拟
  `desktop_*` 工具），`bash scripts/check.sh` 全绿。
- prompt 预算：新 block 不超 900，总量仍 ≤ 20000；`test_prompts_budget` 与 golden 同步更新。

## 发版流程（新增一条约定）

升 MCP 版本 = 改 `COMPUTE_USE_VERSION` 一个常量：

1. `npx -y agent-desktop@<new> mcp` 手工握手，确认工具数与 `desktop_*` 名字没变。
2. 对代理工具的 `action` 映射跑一遍真机冒烟（Finder：snapshot → click → wait）。
3. 改常量，CHANGELOG 加一行「内置 Computer Use 升至 agent-desktop X.Y.Z（实测：N 工具，映射不变）」。
4. `bash scripts/check.sh` + `bash scripts/release-check.sh`。

`docs/guide/mcp.md` 增一节「内置 server」，`docs/guide/plugins.md` 增一句「Computer Use 不是插件」，
避免下一次有人又把它往 `plugins/data/` 里塞。

## builder 检查后补定的三处（本设计的判断，可推翻）

检查提出的四个问题里，三个不需要用户裁决，按下面定：

1. **`task` 子 agent 能不能用 `desktop`**：能。`build_task_tool(live_tools=lambda: runtime.tool_registry.active())`
   会把父级当前可见工具整体镜像给子级，`desktop` 自然在其中；这不新增授权面（子级本来就走同一个
   permission gate）。**不**为它做特例，也不让子级看见 `raw` 展开的 75 个。
2. **automations（无人值守）里的行为**：与今天所有 `write` 档工具一致——automation 跑在 `auto` 模式，
   不弹确认。这就是「启用 = 把桌面交给它」的真实含义，因此**启用按钮的文案与确认提示必须点明
   「无人值守任务也会用它」**，而不是只在文档里写。这一条进 UI 实现要求。
3. **`--no-mcp` / `--mcp-server` / headless 三种情况下 `enable` 的语义**：`enable` 只写 pref，不保证
   本次进程连上；`zen mcp enable compute-use` 打印「已启用，下次会话生效」，不尝试现场连接
   （headless 没有 runtime 可重装配）。桌面端因为就地重装配，按钮是「启用并测试连接」两段式。

第四个问题留给用户，见下文「需要你确认的一处」。

## 留给 builder 的

- **只读 action 怎么降级**：`permissions.py::tool_is_read_only()` 目前是 `tool.approval == "read"` 的静态判定，
  而 `desktop` 的 `action` 是运行时才知道的。三种做法（改 `tool_is_read_only` 支持按参数判定 /
  代理工具声明 `write` 而不做降级 / 拆成 `desktop_read` + `desktop_act` 两个工具）选一个，写清理由。
  倾向第一个，但它动的是权限内核，需要单独的测试与 review。
- **skill 落点**：内置 skill 根是新概念还是塞进现有某个根，二选一。
- **代理工具 action 的最终子集**：本文列的 30 个是上限，可减。
- **`desktop_status` 结果如何呈现**：直接原样返回 JSON，还是在 UI 上做「权限未授予」提示卡。
- **Windows/Linux 的分支差异**（本机只能验 macOS）。
