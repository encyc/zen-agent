# 项目记忆开关（Memory Switch）设计（2026-12-02）

状态：已批准（用户在对话中拍板：全局默认关闭，项目自主开启，项目设置优先）
相关：`zenagent/app/skills_recompose.py`、`zenagent/app/embedding.py`、
`zenagent/config.py`、`zenagent/settings.py`、`zenagent/cli/flags.py`、
`zenagent/cli/rpc/ops_config.py`

## 1. 意图与为什么

项目记忆（`.zenagent/memory/`）目前**处处无条件生效**：`recompose()` 常驻注册
`memory`/`memory_write` 两个工具，`## Project memory` 索引块只要有条目就进 prompt，
`/memory` 与桌面右栏面板也总在。用户需要两件事：

1. 一个**总闸**：默认不启用，避免在不需要记忆的项目里白占 prompt、白给模型两个工具、
   白攒一堆没人读的条目。
2. **逐项目自主开启**：哪些仓库值得记忆由项目自己决定，且这个决定能随仓库走（可提交）。

同时保留既有能力：关掉之后，人依然能查看/整理历史条目——关掉是"别让模型碰"，
不是"你也别看"。

## 2. 目标 / 非目标 / 反目标

**目标**
1. 默认**关**。不开就是不注册工具、不注入 prompt 块——模型完全不知道 memory 存在。
2. 三种开启途径，优先级固定：`--memory/--no-memory`（单次）> `prefs.memory`（机器本地，
   应用可写）> `<项目根>/.zenagent/config.toml` 的 `[memory] enabled`（可提交）> 默认关。
3. 存量条目不丢：关闭状态下 `/memory`、桌面面板仍可读，可手动增删改。
4. 关闭且有存量条目时给出一次可发现的提示（TUI `/memory`、桌面面板、RPC 三处同源）。

**非目标**
- 不做"延迟加载"（工具面必换导致 prompt cache 失效，用户明确选 B 方案后放弃）。
- 不做跨项目/全局记忆。
- 不新增第五个前端；ACP/headless 只透传 flag。
- 不改记忆库的存储格式、索引上限、journal 语义。

**反目标（出现即失败）**
- 关掉之后模型还能看见 memory 工具或 `## Project memory` 块。
- 关掉之后 `add` 仍然落盘（模型走 bash 绕道不算，那本来就不受管）。
- 开启状态在项目之间泄漏（A 项目开的设置影响 B 项目）。
- 某前端忘了透传开关，导致同一个仓库在不同前端行为不一致。

## 3. 方案取舍（已决策）

三种候选在对话中比较过：

- **A 只认项目层 `config.toml`**：可提交、随仓库走；但开启要手改文件，桌面设置页只有状态。
- **B 只认 `settings.json` 的按项目 pref**：应用可写、有 UI；但机器本地、不可提交，
  违背"随仓库走"。
- **C 两者并存 + flag 覆盖**（选中）：`config.toml` 承认真相，pref 是机器本地覆盖，
  flag 管单次。分层逻辑与本仓 `--theme` > `prefs.theme` > `auto`、
  `--lang` > `prefs.language` 完全同构，不引入新机制。

C 的代价是多一条优先级规则；换来的是"设置页一键切"和"仓库自带开启声明"两个诉求都满足。

### 关键细节：pref 的形状必须能表达"没说过"

`prefs.memory` 用 **`dict[str, bool]`**（`project_key() → enabled`），**不用 `list`**。
原因是三态语义：`"key" not in prefs` = 没表态（回落到项目 config），
`prefs["key"] is True` = 本机强制开，`False` = 本机强制关。用 list 只能表达"开"，
配不上"项目设置优先、本机可覆盖"这个已批准的优先级。

`project_key()` 形如 `zen-agent-a1b2c3d4`（`<basename>-<sha256(root)[:8]>`），
已存在、已用于 `~/.zenagent/projects/<key>/`，此处复用同一个键，不新增身份概念。

### 关闭的边界

| 面 | 关闭时 |
|----|--------|
| `memory` / `memory_write` 工具 | **不注册**（模型看不见，无法增删改查） |
| `## Project memory` prompt 块 | **不注入** |
| `runtime.memory_store` | 仍构建（UI 要用） |
| `/memory` 命令、TUI 面板、桌面 MemoryPanel | 保留，可读可写（人操作） |
| `.zenagent/memory/` 目录 | 不主动创建（沿用现有"只读装配不落目录"） |
| 子代理 | 不变（本来就 `_CHILD_TOOL_DENY_PREFIXES` 挡着） |

## 4. 实现要点

### 4.1 配置层（真相层）

`zenagent/config.py`：

- `UserConfig.memory_enabled: bool | None = None`（三态：`None` 未声明 / `True` / `False`）。
- 新 `[memory]` 段，键 `enabled`（bool）。**允许出现在项目层**（与 `[safety]` 相反）——
  项目自己决定要不要记忆，正是本需求的核心。
- `_merge_user_configs`：项目的 `memory_enabled` 非 `None` 时覆盖全局；
  注意现有代码里 global-only 段一律取 base，这里必须**取 override 优先**。

### 4.2 运行时层

新模块 `zenagent/app/memory_switch.py`（约 60 行，独立单一职责）：

```python
MEMORY_PREF = "memory"

def pref_map() -> dict[str, bool]        # prefs.memory，脏数据读成 {}
def set_project_enabled(root, enabled)   # 写/删 prefs.memory[key]
def resolve(runtime, *, flag: bool | None = None) -> bool
    # flag > pref[key] > user_config.memory_enabled > False
def describe(root) -> dict               # {enabled, source, entries}
```

`RuntimeOptions.memory: bool | None = None`；`bootstrap` 在**构建工具之前**算好
`runtime.memory_enabled` 并 `runtime.memory_source`（"flag" / "project" / "pref" /
"default"），`recompose()` 与 `build_prompt()` 只读这两个字段，不各自重算——
一条真相，两处消费。

`skills_recompose.recompose()`：
```python
if runtime.memory_enabled:
    runtime.memory_store = MemoryStore(runtime.root)
    tools.append(build_memory_tool(runtime.memory_store))
    tools.append(build_memory_write_tool(runtime.memory_store))
else:
    runtime.memory_store = MemoryStore(runtime.root)   # UI 仍可用
```
`embedding.build_prompt()`：`memory_index` 仅在 `runtime.memory_enabled` 时计算。

### 4.3 前端与开关

- `zenagent/cli/flags.py`：新增 `--memory` / `--no-memory`（`dest="memory"`，
  用 `store_true` / `store_false` 对同一 dest，默认 `None`），加入 `SHARED_FLAGS`。
  共享 flag 集合被 `tests/test_cli_flags.py` 钉住，两处同步改。
- 五个前端（headless / REPL / TUI / RPC / ACP）把 `args.memory` 透传进
  `RuntimeOptions(memory=...)`；`repl()`/`run_headless()` 各加一个
  `memory: bool | None = None` 形参。
- RPC `prefs` op 现有 allowlist 只放 `goal_pause_on_session_switch`，且
  `SetPrefRequest.value` 声明为 `BOOL_LAX`——**无法承载 dict**。因此新增两个专用
  op，而不是硬塞进 `prefs`：
  - `memory_state`（NoFields）→ `{enabled: BOOL, source: STRING, entries: INT}`
  - `memory_set`（`MemorySetRequest{enabled: BOOL}`）→ 同一结果形状
  两者都调 `memory_switch`，写 pref 后触发 `runtime.reconcile()`，
  让工具面与 prompt **当场**跟上（不必重启）。
- `/memory` 命令与 `memory list` RPC 结果附带 `enabled`/`source`，UI 顶部据此显示
  「此项目有 N 条记忆，未启用」+ 开启方式。

### 4.4 UI

- TUI 设置面板（`cli/tui/screens/editors.py`）的 `session` 段加一行
  `memory`（on/off 下拉），写 pref 后 `app.runtime.reconcile()`。
- 桌面 `SettingsPage` 新增 `MemorySettings` 面板（导航组 `resources`），
  一行开关 + 来源说明（项目 config / 本机 pref / flag 不可改时只读提示）。
- 桌面 `MemoryPanel` 关闭态顶部加一条提示条（同 key）。

## 5. 兼容与迁移

- **存量四个项目**（本机：`zen-agent`、`zen-bot`、`zhizu-auto`、`risk-graph-v2`）
  默认变关。这不是数据丢失：条目原样在盘上，面板可见，随时开启。但它们会**静默失联**，
  所以 §4.3 的提示条是必需品，不是装饰。
- 无配置迁移：`[memory]` 是新段，旧文件解析不受影响；`prefs.memory` 是新键，
  旧 `settings.json` 读完为 `{}`。
- `zen prompts list` / 全局 prompt golden 需重新生成（memory 块在默认配置下消失）。

## 6. 测试策略

| 层 | 断言 |
|----|------|
| config | `[memory] enabled` 全局/项目/合并；项目层允许；非 bool 报错 |
| resolve | flag > pref > project > 默认关，四条路径各一测；pref 三态 |
| runtime | 关闭时无 `memory`/`memory_write` 工具、prompt 无块、store 仍在 |
| runtime | 开启时工具与块回归（原 `test_runtime_memory.py` 改成显式开启） |
| rpc | `memory_state` / `memory_set` 形状；写 pref 后工具面变化 |
| rpc | wire 生成物 `wire.gen.ts` 与注册表同步（`gen_rpc_ts.py --check`） |
| tui | 设置行读写 pref；`/memory` 关闭态提示 |
| desktop | `MemoryPanel` 关闭态提示条（node --test，纯函数/store 层） |
| parity | headless 与 Runtime 的 prompt 在两种状态下字节一致 |
| docs | `docs/guide/config.md` 记 `[memory]`；`feature-map` 注明默认关 |

## 7. 已知取舍

- **pref 与 config 可能互相矛盾**（项目写 `enabled=true`，本机 pref 写 `false`）：
  以 pref 为准，并在 UI 标注来源是 pref，避免用户以为改了项目文件没生效。
- **`memory_set` 优先于 `[memory]`**：意味着一份"可提交的开启声明"可以被本机的
  一次点击无声覆盖。UI 必须先显示"项目 config 已开启，本机覆盖为关闭"，
  而不是直接把开关显示成 off。这是 §4.3 里 `source` 字段存在的理由。
