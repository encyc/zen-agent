# Zen Agent Desktop Bot Workbench（进程内 Bot 指挥台）设计方案

> **状态**：设计草案（待审批）  
> **适用仓库**：`/Users/mac/zen-agent`（`zenagent/bot/`、`zenagent/cli/rpc/`、`desktop/`）  
> **架构总定位**：把完整的个人/小团队 Bot 能力原生收进 `zen-agent` Desktop——**零服务器端、零 PostgreSQL、打开 Desktop 自动运行、关闭 Desktop 优雅停机**，并为后续 Swarm 多 Agent 协同面板沉淀统一底座。

---

## 1. 意图与目标（Intent & Why）

### 为什么做这件事
`zen-agent` 已经内置了完整的本地 Bot 运行时（`zenagent/bot/`：声明式 `BotSpec`、SQLite 状态库、飞书/钉钉/Web 适配器、流式节流、持久化审批、定时触发器、多 Bot 委托 `delegate_to_bot` 与配额守卫），但目前 Desktop 里的 [BotPage.tsx](file:///Users/mac/zen-agent/desktop/src/ui/bot/BotPage.tsx) 只是一个「只读观测 + 审批」的壳子：
- 用户仍需在终端手动写 YAML、手动运行 `zen bot up` 才能让 Bot 运转；
- 无法在桌面端直观看到「哪几个 Bot 正在主动干活、定时任务跑得如何、多 Bot 之间怎么委托协作」；
- 维护独立的 `zen-bot`（TS + PostgreSQL 多租户服务端）对单机个人使用过重。

本方案将 `BotGateway` 原生托管进 Desktop 的 `zen rpc` 后端，并把桌面端 Bot 入口升级为**三栏式 Bot 指挥台（Command Center）**，实现「打开 Desktop，就能看到配好的几个 Bot 主动干活、接飞书/钉钉、互相协作，需要审批时随手一点放行」。

### 目标（Goals）
1. **零终端启停**：打开 Desktop 时，若 `~/.zenagent/bots/` 下存在启用中的 Bot 配置，自动在 `zen rpc` 进程内拉起 Bot 引擎（含定时触发器与已配置的飞书/钉钉长连接）；关闭 Desktop 时随 `RpcHost.close()` 优雅停机。
2. **三类主动与交互入口合一（MVP 全覆盖）**：
   - **定时 + 手动派活**：按日历计划自动运行（独立隔离 Session，不污染主聊天），顶部「今日脉搏（Schedule Rail）」一目了然，支持一键「立即跑一次」；
   - **外部 IM 接入**：在桌面端可视化配置飞书/钉钉凭证引用并展示连接状态灯，群里 `@bot` 的动态同步呈现在桌面端；
   - **多 Bot 协作大厅**：在桌面端直接发指令（可 `@指定Bot` 或交由默认分诊/主 Bot），实时流式展示回复与 `A → B` 委托过程。
3. **零手写 YAML 建团队**：支持单个表单新建/编辑 Bot，同时支持「从项目目录导入」（扫描目录内 `SKILL.md` → 单次轻量模型调用智能分组与识别公共参考 Skill，无模型时退回 1:1 确定性映射 → 预览微调后批量落盘为标准 `~/.zenagent/bots/*.yaml`）。
4. **为 Swarm 铺路**：沉淀的进程内多 Agent 托管、实时 RPC 事件流、协作房间 UI 与统一审批抽屉，可直接复用于后续 Swarm 协同面板。

### 非目标（Non-Goals）
- **不做服务端多租户托管**（不引入 PostgreSQL、外部队列或跨机器分布式锁；独立服务端形态继续留在 `zen-bot` 仓库按需演进）。
- **不做关掉 Desktop 后的后台常驻守护进程**（不注册 macOS `launchd` / 开机自启；窗口关闭即停机）。
- **第一版不做多房间管理**（MVP 只有一个全局默认「协作大厅」，所有启用中的 Bot 都在大厅内可见可 `@`）。
- **不破坏现有 `zen bot` CLI 兼容性**：桌面端与 CLI 共用 `~/.zenagent/bots/*.yaml` 与 `~/.zenagent/bot/gateway.db`，CLI 仍可独立运行。

### 反目标（Anti-Goals）
- **绝不能拖垮主聊天**：任何渠道断连、凭证错误、单个 Bot 报错或死循环，都必须被隔离在 Bot 托管层内，绝不影响 Desktop 原有的普通编码聊天与终端功能。
- **绝不向 YAML 或日志写入明文密钥**：飞书/钉钉 App Secret 等必须通过 `SecretResolver`（环境变量 / Keychain / 本地受保护凭据文件引用）存储与注入。
- **绝不绕过 `zen-agent` 分层与门禁**：严守 `cli/ → bot/ → app/ → 内核` 单向依赖、`pyproject.toml` 核心依赖仅 `httpx`、`scripts/check_shape.py` 与 `tests/test_layering.py` 全绿。

---

## 2. 方案对比与选型（Approaches）

| 维度 | 方案 A：进程内原生托管（**已选定**） | 方案 B：Desktop 托管独立子进程 (`zen bot up`) | 方案 C：折叠进现有 `Automations` 页面 |
|---|---|---|---|
| **运行机制** | `BotGateway` + `TriggerScheduler` + 渠道适配器直接托管在 `zen rpc` 的 `asyncio` 事件循环中 | Desktop 启动时 spawn `zen bot up` 子进程，关闭时 `SIGTERM`，经 Unix Socket 通信 | 无独立 Bot 实体，给自动化任务叠加人设与 IM |
| **生命周期** | 随 `RpcHost` 自动启停，零僵尸进程 | 需额外维护子进程监控、崩溃拉起与清理 | 随 `RpcHost` |
| **实时性** | 直接复用现有 `zen rpc` stdio 实时推流，毫秒级刷新流式回复、委托树与审批 | 需在 Unix Socket 上另建推流协议或继续 2 秒轮询 | 无协作大厅 |
| **与后续 Swarm 复用度** | **最高**：同一套进程内多 Agent 托管与 RPC 事件流直接演进为 Swarm | 中：进程模型割裂 | 低：概念混乱 |
| **主要取舍** | 需严格做好异常隔离与异步非阻塞（长连接/重任务不可阻塞主循环） | 进程隔离天然更好，但交互与运维链条更长 | 无法承载多 Bot 协作与 IM 路由（**已排除**） |

**选定方案 A** 的核心理由：已明确「不需要服务器端、关闭 Desktop 即停」，`zenagent/bot/` 本身已是纯 `asyncio` 实现，嵌入 `zen rpc` 能以最小架构复杂度换取最好的实时桌面体验，且天然为后续 Swarm 铺好底座。

---

## 3. 桌面端工作台 UX 与信息架构

延续 `zen-agent` Desktop 的 Lumen / Linear 极简设计语言，并复用 `desktop/src/ui/automations/` 中已有的 `ScheduleRail`、`ScheduleField` 等原生组件。

### 3.1 三栏式指挥台布局

```text
┌────────────────────────────────────────────────────────────────────────────┐
│  Bot 指挥台       [● 运行中 · 7 Bots · 飞书 ✓ · 钉钉 ✓]  [暂停] [导入] [+新建] │
├──────────────────┬───────────────────────────────────────┬─────────────────┤
│ ⚠ 待审批 (2)     │ 📅 今日脉搏 (Schedule Rail)            │ 右侧抽屉 (按需)  │
│ ───────────────  │  09:30 日报✓ ─●(现在)── 14:00 巡检     │ • 审批确认卡     │
│ # 协作大厅 (默认) │ ───────────────────────────────────── │ • 只读完整转录   │
│                  │ [飞书群] @risk-monitor 查昨日通过率     │ • Bot 表单编辑   │
│ 团队成员 (7)      │ [risk-monitor] 看板153显示 -2.1pp...  │ • 目录导入预览   │
│ ● risk-monitor   │   └─ 委托 → strategy-eval (运行中...)  │                 │
│ ○ risk-reporter  │                                       │                 │
│ ◐ strategy-eval  │ [你] @risk-policy 评估下要不要收紧阈值 │                 │
│ ○ version-compare│ [risk-policy] 正在回溯近7天数据...     │                 │
│ ○ risk-policy    │ ───────────────────────────────────── │                 │
│ ○ risk-modeler   │ [@选择Bot 或直接派活...       ] [发送] │                 │
│ ○ ruice-sync     │                                       │                 │
└──────────────────┴───────────────────────────────────────┴─────────────────┘
```

### 3.2 各区域职责与交互规则

1. **顶部状态栏**：
   - 显示引擎总状态（`运行中` / `已暂停` / `无已启用 Bot`）、活跃 Bot 数、已配置渠道健康灯（飞书 / 钉钉：绿=已连、黄=限流/重连中、红=报错含悬停原因）。
   - 操作按钮：`暂停 / 启动`、`从目录导入`、`+ 新建 Bot`。
2. **左栏（花名册与注意焦点）**：
   - **⚠ 待审批（Attention）**：有 `pending` 票据时置顶高亮显示计数，点击展开待审批列表（或在右抽屉逐条批复）；无待审批时静默折叠。
   - **# 协作大厅**：默认选中视图。
   - **团队成员列表**：按 Bot 列出，带状态指示点（`运行中` / `等待审批` / `空闲` / `已停用`），悬停可看下次定时倒计时。点击某个 Bot，中栏切换为**该 Bot 的专属面板**。
3. **中栏（两种主视图）**：
   - **视图 1：# 协作大厅（默认）**
     - 顶部嵌入「**今日脉搏（Schedule Rail）**」：复用 `ScheduleRail` 展示今日所有启用 Bot 的定时节点（已完成 / 运行中 / 即将触发 / 异常），点击任意节点在右抽屉打开该次运行的只读转录。
     - 主体为实时消息与活动流：
       - 用户在底部输入框可输入 `@<bot_id>` 指定单个或多个 Bot，或直接发送任务（无 `@` 时由大厅配置的默认分诊 Bot——默认取列表第一个启用 Bot，可在头部下拉切换——接单并通过 `delegate_to_bot` 自动委托专家 Bot）。
       - 实时流式展示文本增量、折叠的工具调用状态条，以及**嵌套缩进的委托卡片**（`[父Bot] 委托 → [子Bot]：任务摘要 + 状态 + 耗时`）。
       - 来自飞书/钉钉群的入站与回复、以及定时触发的产出，均以带来源标签（`[飞书]` / `[钉钉]` / `[定时]`）的精简动态卡片同步呈现，点击即可在右抽屉查看完整会话。
   - **视图 2：单个 Bot 专属面板**（点击左侧某 Bot 进入）
     - 头部：Bot 名称、工作目录、模型、启用/停用开关、**编辑配置**按钮（滑出右抽屉）、**立即跑一次**（触发定时/快速派活）。
     - 三块信息区：**定时触发器列表**（开关 + 立即运行 + 下次触发时间）、**渠道绑定状态**（飞书/钉钉连接状态与路由策略）、**最近运行记录**（隔离的定时 run 与 IM 会话列表，点击在右抽屉看只读转录）。
4. **右栏（抽屉式 Inspector，按需滑出，默认关闭）**：
   - **审批抽屉**：展示工具名、风险等级徽章、参数摘要、剩余倒计时、来源（大厅 / 定时 / 飞书 / 钉钉），提供「允许一次（Allow）」「本会话允许（Always）」「拒绝（Deny）」；点击后同步更新飞书/钉钉原卡片。
   - **只读转录抽屉**：复用现有 `TranscriptBuilder` 投影，只读查看某次定时运行或 IM 会话的完整步骤。
   - **Bot 新建/编辑表单抽屉**：可视化编辑 `BotSpec`（基础信息、工作目录、模型、系统提示词、Skills 多选、权限模式 `read_only` / `ask` / `auto`、定时触发器使用 `ScheduleField` 组件、飞书/钉钉渠道绑定与凭据引用录入——明文输入仅通过受保护凭据存储写入 `secret://` 引用，绝不写入 YAML）。
   - **目录一键导入抽屉**（详见 §4.3）：选择项目目录 → 扫描并智能分组生成 Bot 团队草案 → 复选框勾选、微调名称/提示词/共享 Skills → 一键批量创建。

---

## 4. 后端进程内架构与协议设计

### 4.1 进程内托管器：`InProcessBotHost`（`zenagent/cli/rpc/bot_host.py`）

新增 `InProcessBotHost`，挂在 `RpcHost`（`zenagent/cli/rpc/host.py`）上，替代过去仅通过外部 Unix Socket 只读查询的单一模式：

1. **生命周期**：
   - `RpcHost` 初始化完成后，异步调度 `bot_host.auto_start_if_configured()`：扫描 `~/.zenagent/bots/*.yaml`，只要存在至少 1 个启用中的 `BotSpec`，自动拉起 `BotGateway` + `TriggerScheduler` + 已配置渠道适配器（飞书/钉钉可选依赖未装时将该渠道标为 `missing_dependency` 提示安装，**不阻断其他 Bot 与大厅运行**）。
   - `RpcHost.close()` 时调用 `await self._bot_host.stop()`：停止接收新入站 → 宽限期（默认 10s）等待活跃 Turn 收尾落盘 → 协作式 cancel → 释放 `SlotRegistry` 与渠道长连接。
   - 同时保留兼容检测：若外部独立 `zen bot up` 已占用 `~/.zenagent/bot/control.sock`，自动降级为只读桥接模式并在状态栏提示「检测到外部 CLI Gateway 正在运行」，避免双写 SQLite 与双连 IM。
2. **故障隔离**：
   - `BotGateway`、每个 `ChannelAdapter`、`TriggerScheduler` 均运行在独立受监管的 `asyncio.Task` 中，外层统一捕获异常并上报为 `bot_event(kind="channel_error" | "bot_error")`，绝不向 `RpcHost` 主循环抛未捕获异常。
3. **内置桌面协作大厅渠道（`DesktopRoomAdapter`）**：
   - 在 `zenagent/bot/channels/desktop_room.py` 实现轻量 `ChannelAdapter`（`channel_type="web"`, `account_id="desktop-room"`），直接作为进程内桥梁把桌面端大厅发送的消息归一化为 `InboundEnvelope` 注入 `BotGateway`，并把流式卡片、委托事件与审批卡片实时转发为 `RpcHost._send({"type": "bot_event", ...})` 推给前端。

### 4.2 `zen rpc` 协议扩展（`bot` 命名空间）

保留现有 5 个 `op`（`status` / `sessions.list` / `sessions.read` / `approvals.list` / `approvals.decide`）完全向后兼容，增量扩展以下请求与服务端推送帧：

| 方向 | Op / Event | 职责 |
|---|---|---|
| Request (`type="bot"`) | `engine.start` / `engine.stop` | 手动启动或暂停进程内 Bot 引擎 |
| Request | `bots.list` / `bots.save` / `bots.delete` / `bots.toggle` | 读写 `~/.zenagent/bots/<id>.yaml`（校验通过后热重载进 `BotGateway`） |
| Request | `secrets.set` | 将用户在 UI 输入的飞书/钉钉凭据安全写入本地受保护凭据存储（`0o600` 文件或 Keychain），返回 `secret://...` 引用（绝不回传明文） |
| Request | `import.scan_directory` | 扫描指定目录下的 `SKILL.md` 并生成 Bot 团队草案（见 §4.3） |
| Request | `import.apply` | 批量写入确认后的 `BotSpec` YAML 并热加载 |
| Request | `room.send` / `room.history` | 在协作大厅发送消息（支持 `mentions: string[]`）与拉取近期大厅活动流 |
| Request | `triggers.list` / `triggers.run_now` | 列出今日脉搏所需的定时节点与历史，支持手动立即触发一次 |
| Server Push (`type="bot_event"`) | `engine_status` / `channel_health` | 引擎启停、渠道连接状态与 429 变化 |
| Server Push | `bot_state` | 某 Bot 进入 `running` / `waiting_approval` / `idle` / `error` |
| Server Push | `room_delta` / `room_message` | 大厅实时流式文本、工具状态条、完成消息与 IM/定时同步动态卡片 |
| Server Push | `delegation_event` | 多 Bot 委托开始/完成/拦截（`parent_bot`, `target_bot`, `task`, `status`, `summary`） |
| Server Push | `approval_updated` | 新增待审批票据或被桌面/IM 任意一端批复，前端即时刷新角标与抽屉 |

### 4.3 目录扫描一键导入团队（`import.scan_directory`）

**不需要启动 headless agent 子进程或工具循环**，采用「本地扫描 + 单次轻量结构化模型分组（带确定性兜底）」两步流水线：

1. **本地确定性扫描**（`zenagent/bot/importer.py`）：
   - 扫描目标目录（如 `/Users/mac/zhizu-auto`）下的 `skill/*/SKILL.md`、`skills/*/SKILL.md`、`.agents/skills/*/SKILL.md`；
   - 解析每个 `SKILL.md` 的 YAML frontmatter（`name`、`description`）与首段摘要，打包为精简清单（通常 < 3KB）。
2. **智能分组草案（可选单次 LLM 调用，默认开启，超时 15s）**：
   - 若当前 `zen-agent` 已配置可用默认模型，发起**单次非工具循环的结构化补全**（复用 `zenagent.providers` 现有客户端）：
     - 识别「公共参考类 Skill」（如 `zhizu-data-dictionary`），将其挂载为共享 Skill 而非单独建 Bot；
     - 将职责紧密相关的 Skill 合理归组（或保持 1:1），为每个 Bot 生成 `id`（slug）、中文显示名、`system_prompt`、`skills.allow` 与默认 `read_only` 建议；
     - 返回严格 JSON 草案并附 `mode: "llm"` 标记。
   - **确定性兜底**：若未配置模型、用户选择「快速 1:1 导入」或模型调用失败/超时，自动无缝降级为 1:1 映射每个 `SKILL.md` 为一个 Bot（`mode: "fallback"`），永不阻断导入流程。
3. **人工确认落盘**：
   - 前端在右抽屉展示草案清单，用户可勾选、改名、调整共享 Skill、修改权限模式后点击「批量创建」，后端调用 `import.apply` 统一写 `~/.zenagent/bots/<id>.yaml` 并热加载。

---

### 4.4 与现有代码基线对齐的关键决策（Builder Check 定稿）

为消除实现期歧义，以下 5 项边界决策已明确敲定：

1. **外部项目 `skill/`、`skills/` 目录的运行时发现（扩展 `extra_dirs` / `skill_dirs`）**：
   - 不复制/软链文件，也不修改普通编码会话的全局 `default_skill_roots()`。
   - 沿用 Phase 1 扩展 `AgentProfile.mcp_servers_allow` 的同构模式：在 `BotSpec.capabilities.skills` 增量新增 `extra_dirs: tuple[str, ...] = ()`（如 `("/Users/mac/zhizu-auto/skill",)`），在 `AgentProfile` 增量新增 `skill_dirs: tuple[str, ...] = ()` 并在 `zenagent/app/runtime/` 加载技能时追加扫描（默认空元组，100% 向后兼容）。
2. **无 `pyyaml` 环境下的配置读写降级**：
   - 保持 `pyproject.toml` 核心依赖仅 `httpx`；`bots.save` / `import.apply` 在环境装有 `pyyaml` 时写入 `~/.zenagent/bots/<id>.yaml`，未装 `pyyaml` 时自动降级写入 `~/.zenagent/bots/<id>.json`（`load_bot_specs_from_dir` 原生同时读取 `.yaml`/`.yml`/`.json`）。
3. **Bot 级启停状态（`enabled`）**：
   - 在 `BotMetadata` 增量新增向后兼容字段 `enabled: bool = True`（旧 YAML 省略时默认启用）；Desktop 与 `zen bot up` 均跳过 `enabled == False` 的 Bot，保证双端一致。
4. **Desktop 与 `zen bot` CLI 配置目录对齐**：
   - Desktop 统一读写全局 `~/.zenagent/bots/`；
   - `zen bot up` 保持现有项目级兼容：优先读取 `./.zenagent/bots`（存在且非空时），否则自动回退读取 `~/.zenagent/bots`。
5. **协作大厅的同伴发现与跨 Bot 上下文共享**：
   - **同伴发现**：在 `BotMetadata` 增量新增可选字段 `description: str = ""`；当某 Bot 允许 `delegate_to_bot` 时，`BotGateway` 自动把同租户其他已启用 Bot 的 `id + name + description/skills` 清单注入其系统提示词尾部，使默认分诊 Bot 无需手工写死即可准确委托。
   - **大厅共享上下文**：在大厅中发送消息给 `@BotB` 时，`DesktopRoomAdapter` 自动附带最近 N 条（默认 10 条、截断至 4000 字符）大厅公共对话摘要作为前缀上下文（例如 `@risk-monitor` 刚汇报完指标，用户紧接着 `@risk-policy 评估下要不要收紧阈值` 时能直接衔接）；各 Bot 的定时任务与外部飞书/钉钉群聊仍保持严格会话隔离，互不串台。

---

## 5. 架构约束与给实现者的留白（Constraints & Left to Builder）

### 必须遵守的约束
1. **依赖与分层**：
   - `zenagent/cli/rpc/bot_host.py` 与 `bot_bridge.py` 位于 `cli/` 层，可导入 `zenagent.bot`；`zenagent/app/` 及更底层绝对不可导入 `zenagent.bot`。
   - 飞书（`lark-oapi`）/ 钉钉（`dingtalk-stream`）仍为 `[bot]` 可选依赖懒加载；未安装时桌面端给出清晰提示而不报错崩溃。
   - `desktop/src/rpc/wire.gen.ts` 需按现有 `scripts/gen_rpc_ts.py` 机制同步生成；`desktop/src/i18n/messages-bot.ts` 保持中英双语对齐，且任何新增条目同步遵守 `scripts/check_shape.py` 与 `budget.json` 规范。
2. **安全与权限**：
   - 无人值守定时触发默认保持 `unattended_policy = "read_only"`，用户可在编辑抽屉显式切为 `ask_approval`。
   - 飞书/钉钉凭据只能经 `secrets.set` 落盘到受保护凭据存储，YAML 里只存 `secret://...`。

### 留给实现者自行决定的细节
- 大厅活动流的本地持久化方式（可在 `BotStore` 新增轻量 `room_messages` 表，保留最近 500 条供重启恢复，或复用 `audit_logs` 投影——推荐独立 `room_messages` 表查询更干净）。
- 前端三栏在小窗口宽度下的响应式折叠策略（例如宽度 < 1100px 时右抽屉改为覆盖式 Overlay）。
- Bot 状态点的微动效与具体 CSS token 命名（遵循现有 `desktop/src/ui/automations/` 与 `BotPage.module.css` 风格）。

---

## 6. 验收标准（DoD）

1. **自动启停与零终端**：配置 `~/.zenagent/bots/*.yaml` 后启动 Desktop，自动进入运行状态并连上已配置渠道；关闭 Desktop 后无残留进程或锁文件。
2. **一键扫描导入**：选择 `/Users/mac/zhizu-auto` 目录，可在 10 秒内生成风控 Bot 团队草案（能识别公共参考 Skill，无模型时平滑降级 1:1），确认后批量落盘并立即出现在左侧团队列表。
3. **三类主动与交互闭环**：
   - 定时触发器在顶部「今日脉搏」正确展示，点击「立即跑一次」在隔离 Session 执行并在大厅同步动态；
   - 协作大厅发消息（`@指定Bot` 与默认分诊委托 `A → B`）实时流式渲染文本、工具状态与嵌套委托卡片；
   - 飞书/钉钉（或 Mock 渠道）入站触发高危工具时，桌面端左上角实时弹出待审批角标，右抽屉点击「允许」后 1 秒内唤醒执行并同步更新原渠道状态。
4. **质量门禁全绿**：
   - `uv run pytest tests/bot/ tests/test_layering.py tests/test_mcp_servers_allow.py` 全绿；
   - `uv run python scripts/check_shape.py`、`ruff`、`mypy` 全绿；
   - `cd desktop && pnpm test && pnpm build` 全绿。
