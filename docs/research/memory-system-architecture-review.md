# 项目记忆系统（Project Memory）架构 review

> 调研目的：回答四个问题——(1) 我们的 memory 架构现在是什么形状、有什么真实裂缝；(2) 同类 harness 都在怎么做，我们缺什么；(3) 最近的 personal agent 跟它是什么关系；(4) 值得升级哪些、`命中/修改次数` 这类 importance 指标该怎么接。
> 方法：读本仓库源码（`agent/memory_store.py`、`tools/memory.py`、`app/runtime/memory_switch.py`、`app/runtime/embedding.py`、`prompts/spec.py`、`subagent/policy.py`、`cli/rpc/ops_files.py`）+ 量本机 `.zenagent/memory/` 真实库存 + 跑测试复现隔离漏洞；外部对标为检索报道口径（2026-12）。
> 结论先行：**骨架对（文件即记忆 + 索引常驻 + 全文按需 + 工具读写 + journal），不要动**。当前最大的问题不是"设计不行"，是**卫生、度量、自动整合三项空白**：索引被测试垃圾占掉、索引预算声明与实际不符、journal 的 `session` 字段是死的、M2 自动摘要从未落地、无任何 usage 信号。`命中次数` 方向对，但不能用"裸次数"，也不能写进 `approval="read"` 的工具里。

## 1. 现状架构：一条数据流，五个面

```
<project-root>/.zenagent/memory/
  entries/<4hex>.md      # frontmatter(id/title/created/updated/source) + 自由 markdown
  journal.jsonl          # append-only 事件 {ts, op, id, title, reason, session}
```

| 面 | 位置 | 做什么 |
|---|---|---|
| 存储 | `zenagent/agent/memory_store.py`（389 行，纯 stdlib） | 一文件一条；`write_entry/update_entry/delete_entry` 原子写（tmp+fsync+`os.replace`）、journal 单次 `O_APPEND`、宽容 frontmatter 解析、4-hex id 校验 |
| 注入 | `app/runtime/embedding.py:38` → `prompts/blocks/memory_index.md` | 只注入**索引**：`- <id> <title>`，最多 `MAX_INDEX_ENTRIES=64` 条，按 `updated` 倒序，`cache_class="session"`；空库整块消失 |
| 工具 | `zenagent/tools/memory.py` | `memory`（`read`/`search`，`approval="read"`）/ `memory_write`（`add`/`update`/`delete`，`approval="write"`）；**仅当开关开着才注册**（关掉模型看不见这个功能） |
| 开关 | `app/runtime/memory_switch.py` | `--memory` flag > `prefs.memory[project_key]` > 项目 `config.toml [memory] enabled` > 默认关；`resolve` 同时返回 `source` 给 UI |
| 表面 | `/memory` 命令、TUI `MemoryManager`/`MemoryEditor`、REPL 文本渲染、RPC `memory`/`memory_state`/`memory_set`、桌面 `MemoryPanel` + `ProjectSettings` | 双端等价（README / docs/guide 已写入） |
| 边界 | `zenagent/subagent/policy.py:30` | 子代理被 `_CHILD_TOOL_DENY_PREFIXES = ("memory", "checkpoint")` 显式挡住 |

设计取向（`docs/superpowers/specs/2026-11-02-project-memory-design.md` 已定，不要重开）：md+JSONL 而非 sqlite；一条一文件；索引式注入而非全文；目录即真相、无单独索引文件（避免缓存失效）；人类 `cat`/`grep`/git diff 友好；共享与否由用户 `.gitignore` 自决。

## 2. 真实裂缝（都是量出来的，不是猜的）

### 2.1 测试垃圾污染真实记忆库（P0）

`tests/test_app_commands.py:583`：

```python
MemoryStore(runtime.root).write_entry(title="旧", body="正文", source="test")
```

`runtime.root` 不是 `tmp_path`——单测里 `services` fixture 的 runtime 用 cwd 建根，写进了**开发者真实仓库**的 `.zenagent/memory/`。本机现状：**81 条条目中 50 条 `source=test`、标题全叫 `旧`、正文全叫 `正文`**，journal 里 235 条事件里 68 条是这类 delete/add。后果：

- 索引 64 格被占 **50 格**，**17 条真条目被挤出 prompt 索引**（只能靠 `memory search` 捞）；
- 任何人跑一次 `pytest`，本地记忆库都会多几条垃圾（我用 `delete_entry` 清过一次，跑 `pytest tests/test_app_commands.py` 又新增 3 条）。

这是隔离 bug，不是设计问题，但它是当前最刺眼的裂缝。

### 2.2 索引预算"声明 120、实测 1.3KB"，且没有任何测试在守（P0）

- `zenagent/prompts/spec.py:231`：`BlockSpec(id="memory_index", ..., budget_chars=120)`；
- 实测 `MemoryStore.format_index()` 在 64 条时产出 **~1300 chars**（最坏 80 字标题 × 64 = 5.6KB）；
- `tests/test_prompts_budget.py::test_composed_prompt_stays_within_budgets` 的 `PromptContext` 没传 `memory_index`，所以这个 block 在预算测试里根本不存在。`120` 这个数字是空的。

### 2.3 journal 的 `session` 字段是死的（P1）

- `MemoryStore.write_entry/update_entry/delete_entry` 都接 `session: str | None = None`，journal 每条事件都写这个字段；
- `memory_write` 工具 schema 没有 `session` 参数，`_write_tool` 里 `args.get("session")` 拿到 `None`；
- `rpc ops_files._memory_request` 的 create/update/delete 也没传 `session`。
- 结果：本库 241 条 journal 事件全部 `session: null`。**"哪个会话写的"追溯链是断的**——而这是 usage / importance 归因的前置。

### 2.4 M2 自动摘要 / 整合从未落地（P1）

`docs/superpowers/specs/2026-11-02-project-memory-design.md §6` 写了二期"turn 结束带门异步摘要（subagent 提炼 → runtime 校验 → 落库）"，代码里 grep 不到任何实现。当前只有模型自觉调用 `memory_write` 这一条路。同类 trio（ChatGPT Dreaming、Letta sleep-time、Codex background memories）都在做自动整合，我们完全空着。

### 2.5 无任何 usage / importance 信号（P1，对应"记录查询修改次数"的想法）

- 没有任何地方记录"这条被读过/读过几次/多久没被读"；
- 排序永远只有 `updated`，永不衰减、永不按价值排。
- 与 Letta/Mem0 的差距：它们至少能按检索命中/时间衰减排。

### 2.6 零碎（P2）

- `tools/memory.py` 的死代码：`_ID_ACTIONS`、`_store`、`_build_store_getter`；
- `_next_timestamp()` 用模块级全局 `_LAST_TS`（跨进程同秒可撞、非线程安全）；
- 无 scope 抽象：`MemoryStore.__init__` 把 `memory_dir` 硬编码从项目 dotdir 派生（为 personal agent 铺路前必须抽出来，见 §3.3）。

## 3. 同类 harness 对照

| 系统 | 形态 | 值得借鉴 / 差异 |
|---|---|---|
| **Claude Code auto memory** | `~/.claude/projects/<proj>/memory/MEMORY.md` 索引（≤200 行）常驻 + topic 文件按需读；后台写 | 和我们**几乎同构**，三个反向选择：放 home（我们放项目内）、默认开（我们默认关）、后台自动写（我们只能手动）。**它已经有"自动写"这口气** |
| **Anthropic Memory tool** | `/memories` 文件目录 + read/write/edit 工具 | 我们是它的直接后代形态 |
| **OpenAI Dreaming (2026-06)** | 后台进程持续重写记忆，不再靠手动"保存" | **自动整合 + 自我重写**是我们缺的那一块 |
| **Letta / MemGPT** | core memory blocks（常驻上下文、可自编辑）+ recall/archival 检索 + **sleep-time agents**（idle 时整合） | **分层**（core/recall/archival）+ 睡眠整合；我们只有"一层半" |
| **Mem0 / Zep** | 事实抽取、去重、冲突解决、时序图、检索打分 | 重服务型方案；我们不做服务，但"去重 + 检索打分"是纯逻辑，可以抄 |
| **OpenClaw (ex-Clawdbot)** | workspace 本地 markdown 记忆 + daily notes | personal agent 标杆，记忆是它四件套之一 |

## 4. Personal agent 与我们的关系

`docs/research/personal-agent-architecture.md` 已明确：**personal agent = coding 内核 + 四件套（消息渠道、定时唤醒、个人记忆、连接器）**。zen 内核和扩展面齐备，四件套全缺。记忆这一块，我们只有 **per-project** 一层，没有 user/profile scope、没有跨项目个人事实。

`MemoryStore` 现在把 `memory_dir` 硬编码在 `root / project_dotdir_name() / "memory"`——**没有 scope 抽象**。要往 personal agent 走，这是最硬的一道缝：需要 `MemoryScope`（`profile` 全局只读偏好、`project` 项目读写、`session` 短期），personal 形态还要叠加"跨项目事实自动巩固"。这不该现在做，但 P1 的遥测和 P2 的 scope 抽取是为它铺的两条路。

## 5. `命中/修改次数` 这个想法：方向对，接法要改

**核心判断**：要 usage 信号是对的，但"裸次数"不是 importance，且不能塞进 read 工具里：

1. **读次数混了两种语义**：读得多，可能是"很有用"，也可能是"模型老忘又被读了一遍"（后者是困惑信号、反而该合并/精简）；
2. **改次数混了"常更新的重要"和"不稳定/噪音"**；
3. **无 session 归属**（§2.3），次数无法归因到会话；
4. **架构约束**：`memory` 工具声明 `approval="read"`，而 `permissions.py:252` 的契约和 `session_index.py:31` 都写明 **`approval=="read"` 的工具任何时候不能写盘**（`SessionIndex` 专门有 `cache=False` 只读模式）。所以计数**绝不能**写进 `memory` 工具里。

**正确接法**：在 app 层用已有的 `agent.after_tool_call` 缝（`zenagent/app/sessions/journal.py:303` 是现成先例）观测 `memory`/`memory_write` 调用，写到**机器本地、不进 git** 的遥测（`~/.zenagent/projects/<key>/memory-usage.jsonl` 或聚合 sidecar），派生 `hit_count / last_hit_at / update_count / cited`。importance 应是 **f(检索命中, 命中后是否被引用, 显式 pin, 新鲜度)**，不是裸次数。

## 6. 值得升级的，按性价比排

| 优先级 | 事项 | 为什么 |
|---|---|---|
| **P0** | 修 `tests/test_app_commands.py:583` 的隔离（写进 tmp） | 现在每次跑测试都在污染真实记忆库 |
| **P0** | 索引预算：把"64 条"改成"字符预算"，并把 `memory_index` 纳入预算测试 | 声明 120 实测 1.3KB，账实不符 |
| **P0** | 一次性清理现有 50 条 `source=test` 垃圾（走 `delete_entry`，留 journal），加一条 `MAX_INDEX_ENTRIES` 的行为测试防回归 | 让 17 条真条目回到索引 |
| **P1** | session 归属打通（工具 schema + runtime 注入 + rpc） | importance 归因的前置 |
| **P1** | usage 遥测（`after_tool_call` 观测 → 本地 sidecar → 派生指标） | 你的想法，接法修正后 |
| **P1** | 自动整合（M2 继任）：turn-end/idle 只读整理子代理产候选 → 宿主落库 | 对标 ChatGPT Dreaming / Letta sleep-time / Codex background memories |
| **P2** | 检索升级：substring → stdlib 分词/BM25 | 条目上千才值得 |
| **P2** | `MemoryScope` 抽取（`profile` + `project` 两层） | 为 personal agent 铺路 |
| **P2** | 死代码清理 + `_next_timestamp` 修全局状态 | 小账 |

## 7. 参考

- `docs/superpowers/specs/2026-11-02-project-memory-design.md`（现行设计）
- `docs/superpowers/specs/2026-11-03-memory-manager-ui-design.md`（UI）
- `docs/superpowers/specs/2026-12-02-memory-switch-design.md`（开关）
- `docs/research/personal-agent-architecture.md`（personal agent 四件套 / 记忆分层对标 Letta）
- 外部：Anthropic Memory tool（在 container 挂文件系统）、Claude Code auto memory（`~/.claude/projects/<proj>/memory/`，`MEMORY.md` 索引 ≤200 行）、OpenAI Dreaming（2026-06，后台重写）、Letta sleep-time compute、Mem0 / Zep / OpenClaw（本地 markdown）
