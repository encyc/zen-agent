# Zen Agent Bot 体系架构设计方案

> **文档状态**：修订稿 v2（已按 Verifier 审校意见完成全部 P0/P1 修订）  
> **适用仓库**：`/Users/mac/zen-agent`（v0.21.5，Python 内核）与 `/Users/mac/zen-bot`（v0.1，TypeScript 托管平台 + Python Sidecar）  
> **架构总原则**：**One Core, Two Topologies（统一内核、双部署形态、共享契约）**——不推倒重写，不割裂主线；以 `zen-agent` 为唯一 Agent 运行时真理源，补齐轻量单机本地模式（Local Mode），同时修复并演进 `zen-bot` 为多租户服务端托管底座（Hosted Mode）。

---

## 1. 核心定位、边界与现状锚定

### 1.1 为什么需要双部署形态统一体系？

通过对两个仓库的源码级审计，当前存在明显的能力互补与架构断层：
- **`/Users/mac/zen-agent`（v0.21.5）** 具备极简、严谨的 Python 3.11+ Agent 内核（运行时唯一强依赖 `httpx`），拥有成熟的 `Runtime` / `ChatController`、多会话 LRU 常驻池（`SlotRegistry`）、单写者 JSONL 持久化（`Session` + `SessionLease`）、五套扩展机制（Tool / MCP / Skills / Extensions / Plugins & `ZenAppSpec`）、权限围栏与审批路由（`PermissionGate` / `PermissionBroker` / `ApprovalRouter` / OS `sandbox`）及日历级调度器（`zenagent/automations/`）。但**缺失网络入站层、多渠道 Channel Adapter、会话路由、IM 流式节流与独立常驻 Bot Host**。
- **`/Users/mac/zen-bot`** 定位为事件驱动的多租户 **Bot Operating Platform**，拥有高质量的 PostgreSQL 17 五层事件/执行数据模型（`event → dispatch → execution → action → delivery_attempt`）、`FOR UPDATE SKIP LOCKED` 租约原语、钉钉 Stream 入站与歧义投递分类、TS↔Python 10 帧 NDJSON Wire 契约测试与值班控制台（`apps/debug-console`）。但存在**多处源码级断链、对 `zen-agent` 0.21.5 的 import 漂移、Sidecar 同步阻塞导致中断失效、过度阉割 Skills/MCP/写工具、缺失流式/审批/定时触发、强依赖 Postgres 无法单机轻量化运行**。

因此，新体系明确划分四层边界：

| 层次 | 职责边界 | 归属 |
|---|---|---|
| **Agent Runtime（执行内核）** | LLM 推理循环、上下文/记忆、Tool/MCP/Skill/Plugin 执行、`Session` JSONL 权威转录、权限判定与 OS 沙箱 | `zen-agent`（唯一真理源） |
| **Bot Specification（声明式定义）** | 人格、模型策略、能力白名单、工作区/沙箱策略、渠道绑定、触发器、治理规则 | 共享契约（YAML/JSON，Pydantic & Zod 双端校验） |
| **Channel Adapter（多端接入适配）** | 屏蔽飞书/钉钉/Telegram/Slack/Discord/Web/Webhook 协议差异（验签、长连接/Webhook、归一化、卡片渲染、流式限流） | 统一协议，Local(Python) / Hosted(TS) 按同一 Envelope 与能力矩阵实现 |
| **Bot Gateway & Control Plane（网关与控制面）** | 入口鉴权、幂等去重、路由与 Session Key 映射、并发会话锁、异步审批状态机、Cron/Webhook 调度、可观测与运维 | **Topology A（Local Mode）**：`zen-agent` 可选模块 `zenagent.bot`（SQLite，同进程）<br>**Topology B（Hosted Mode）**：`zen-bot` 平台演进（PostgreSQL，多进程 + Sidecar Pool） |

### 1.2 双形态总体架构图

```mermaid
flowchart TB
    subgraph Channels["多端渠道接入层 (Channels)"]
        FS["飞书 Feishu<br/>WS / Event + CardKit"]
        DT["钉钉 DingTalk<br/>Stream + AI Card"]
        TG["Telegram<br/>Polling / Webhook"]
        SL["Slack / Discord<br/>Socket / Gateway WS"]
        WB["Web / Desktop / Webhook<br/>SSE / WS / HTTP HMAC"]
    end

    subgraph SharedContract["共享契约层 (Shared Contracts)"]
        BS["BotSpec 声明式配置<br/>(YAML / JSON Schema)"]
        ENV["Channel Envelope & Card IR<br/>(Inbound / Outbound / Interaction)"]
        WIRE["Runtime / Sidecar Wire v2<br/>(Event / Stream / Approval / Control)"]
    end

    subgraph LocalMode["Topology A: Local / Personal Mode (zen bot · 纯 Python)"]
        LGW["Local Bot Gateway<br/>(zenagent/bot/gateway.py)"]
        LDB["SQLite 状态库<br/>(dedup / routes / tickets / triggers)"]
        LPOOL["SlotRegistry 多会话常驻池<br/>(进程内直连 Runtime)"]
        LSCH["独立 AutomationScheduler<br/>(复用 zenagent/automations/)"]
        LGW --- LDB
        LGW --> LPOOL
        LSCH --> LGW
    end

    subgraph HostedMode["Topology B: Hosted / Team Platform (zen-bot · TS + Python)"]
        ING["Ingress & Channel Hub<br/>(HTTP / Stream / Webhook)"]
        PG[("PostgreSQL 17<br/>5层模型 + 租约 + ApprovalTickets")]
        ORCH["Pipeline Orchestrator<br/>(Router / Dispatcher / Delivery / Recovery)"]
        POOL["Sidecar Worker Pool<br/>(PythonRuntimePort · 多会话复用)"]
        CON["Ops Debug Console<br/>(Now / Events / Chain / Rooms)"]
        ING --> PG
        ORCH <--> PG
        ORCH --> POOL
        CON <--> PG
    end

    subgraph ZenCore["Zen Agent Core (/Users/mac/zen-agent · 唯一运行时内核)"]
        RT["Runtime.bootstrap + ChatController<br/>(via zenagent.app 公开门面)"]
        EXT["Tools / MCP / Skills / Plugins / AgentProfile"]
        SEC["PermissionGate / ApprovalRouter / OS Sandbox"]
        SES[("Session JSONL + SessionLease<br/>(权威对话转录)")]
        RT --- EXT
        RT --- SEC
        RT --- SES
    end

    Channels --> LGW
    Channels --> ING
    BS -.-> LGW
    BS -.-> ORCH
    ENV -.-> Channels
    LPOOL --> RT
    POOL -- "NDJSON Wire v2 (异步全双工)" --> RT
    WIRE -.-> POOL
```

### 1.3 现有资产审计结论：复用、修复、迁移与新增清单

#### A. `/Users/mac/zen-agent`（v0.21.5）资产映射
| 现有模块/路径 | 状态与处置 | 在新 Bot 体系中的角色 |
|---|---|---|
| `zenagent/app/__init__.py`（`Runtime`, `RuntimeOptions`, `ChatController`, `AgentProfile`, `ZenAppSpec`, `prepare`） | **直接复用（强制唯一入口）** | Bot 运行时装配标准门面；利用 `system_prompt`、`session_path`、`coding_scaffolding=False` 三开关 |
| `zenagent/app/runtime/slot_registry.py::SlotRegistry` | **直接复用** | Local Mode 多会话 LRU 常驻池（配合 `cli/rpc/slot_pool.py` 的空闲回收模式） |
| `zenagent/agent/session.py::Session` + `zenagent/app/sessions/lease.py` | **直接复用** | 权威 JSONL 转录存储与跨进程 `flock`/`msvcrt` 单写者锁 |
| `zenagent/events.py` + `zenagent/app/views.py::TranscriptBuilder` | **直接复用** | 驱动流式增量渲染、工具调用状态卡片与执行轨迹投影 |
| `zenagent/app/permissions.py`（`PermissionGate` / `PermissionBroker`）+ `zenagent/app/safety.py` + `zenagent/tools/sandbox.py` | **复用并扩展** | 挂接异步 IM 审批确认回调，保留凭据读永不降级围栏与 Seatbelt/bwrap 沙箱 |
| `zenagent/app/approval_router.py::ApprovalRouter` | **复用并增强** | Local Mode 跨 slot 审批路由；外层叠加持久化 `ApprovalTicket` 解决超时与重启丢失 |
| `zenagent/automations/`（`schedule.py`, `due.py`, `store.py`, `file_lock.py`） | **复用并解耦** | 抽离与 `zenagent/cli/rpc/automations.py` 的桌面进程耦合，突破 `MAX_CONCURRENT_RUNS = 1` 限制 |
| `zenagent/plugins/data/zen.feishu` & `zen.dingtalk` | **保留为出站能力** | 继续作为 Agent 可调用的出站 MCP 工具（查文档/发通知），与入站 Channel Adapter 明确解耦 |
| `zenagent/bot/`（**新增**，可选依赖组 `[bot]`） | **新增模块** | Local Mode 完整实现（遵循 `tests/test_layering.py` 分层红线与 `scripts/check_shape.py` 门禁） |

#### B. `/Users/mac/zen-bot` 资产映射与必须修复的源码级问题（P0）
| 现有资产 / 源码位置 | 现状问题（已源码核实） | 处置策略 |
|---|---|---|
| `packages/infrastructure/migrations/0001~0007`、`lease.ts`、`domain/states.ts` | 工程质量极高（多租户复合外键、不可变版本、`FOR UPDATE SKIP LOCKED` 租约、`uncertain` 分类） | **核心复用**，增量追加 `0008`（审批票据/去重/触发器）与 `0009`（渠道凭据引用/流式消息映射） |
| `agent/zenbot_runtime/runner.py:45,46,48` | **SDK 漂移（P0 Bug）**：(1) `from zenagent.app.agent_profile import AgentProfile` 与 `from zenagent.app.runtime import Runtime, RuntimeOptions` 在 `zen-agent` v0.21.5 已失效（`agent_profile` 已移至 `zenagent.app.runtime.agent_profile`）；(2) 第 45 行 `from zenagent.agent.loop import AgentTool` 违反 `zen-agent/tests/test_layering.py:254-266` 规定（必须从 `zenagent.agent.protocol` 导入） | **立即修复**：统一改为 `from zenagent.app import AgentProfile, ChatController, Runtime, RuntimeOptions` 与 `from zenagent.agent.protocol import AgentTool`，同步更新 `test_sdk_surface.py` |
| `apps/worker/src/main.ts` + `packages/application/src/sidecar_runtime.ts:94-101` | **端到端断链（P0 Bug）**：(1) worker 仅跑 `work()`，未常驻跑 `routeOnce`/`acceptDispatch`/`deliverOnce`/`recovery` 及钉钉 Stream；(2) `onAction` 仅打 `stderr` 未接 `postgresActionSink()` 且 `SidecarRuntimePort.run` 未转发，导致 `Action` 不落库 | **重构编排入口**：拆分为可组合的常驻角色（`ingress` / `router` / `worker` / `deliverer` / `scheduler`，支持单进程全开或分角色扩缩）并修复 `postgresActionSink` 接线 |
| `agent/zenbot_runtime/toolbox.py:160` vs `packages/application/src/delivery.ts:79` | **契约失配（P0 Bug）**：工具产出 `kind="channel.reply"`，投递器硬编码检查 `action.kind !== "reply"` 导致必报 `permanent_error` | **统一动作词表**：标准化 `channel.reply` / `channel.card_update` / `channel.reaction` / `webhook.post` 并由 `packages/contracts` 强校验 |
| `packages/application/src/router.ts:259` & `session_lock.ts:31-47` | **会话锁双重缺陷（P0 Bug）**：(1) `router.ts:259` 的 `orderingKey` 误写为 `${candidate.projectId}:${candidate.targetBotId}:${event.projectId ?? "-"}`，遗漏 `conversationId`，导致同 Bot 不同群被错误串行化；(2) `migrations/0001~0007` 无锁表，`session_lock.ts:31-47` 仅做 `SELECT ... WHERE state IN ('leased','accepted')`，在 PG `READ COMMITTED` 下存在双 Worker 并发读空的 TOCTOU 竞态 | **修复 Session Key 并加数据库层互斥**：Key 改为 `${organizationId}:${projectId}:${targetBotId}:${channel}:${conversationKey}`；在 `0008` 迁移为 `event_dispatches` 增加部分唯一索引 `UNIQUE (organization_id, ordering_key) WHERE state IN ('leased','accepted')`（配合 `pg_advisory_xact_lock`）根除竞态 |
| `agent/zenbot_runtime/main.py:135,183-195` & `packages/runtime-port/src/sidecar.ts` | **并发与内存缺陷（P0 Bug）**：(1) 同步 `stdin.readline()` 阻塞事件循环，导致运行中 `steer`/`follow_up`/`cancel` 完全失效（且 `follow_up` 误调 `steer`）；(2) `onFrame`/`onExit` 无解绑导致监听泄漏；(3) 一进程一 session 反复 respawn | **升级至 Sidecar Wire v2**：异步 `StreamReader` 读取 stdin + 后台 Task 跑 `runner.run` + `follow_up` 正确路由 + 返回 `unsubscribe()` + Sidecar 内部引入 `SlotRegistry` 实现单进程多会话池 |
| `packages/channels/src/dingtalk/send.ts:122` | **渠道 Bug（P1）**：群聊 REST 兜底误调单聊 `oToMessages/batchSend` 接口 | **修复**：群聊兜底改走 `orgGroupMessages/send`，单聊走 `oToMessages/batchSend` |
| `agent/zenbot_runtime/runner.py:64-72,166` | **能力过度阉割**：`BOT_PROFILE` 全关 `plugins/skills/templates/mcp/context_files` 且硬编码 `read_only=True` | **配置驱动**：由 `BotSpec.capabilities` 与 `AgentProfile` 动态装配，按工具风险分级与沙箱策略授权 |

---

## 2. 目录与模块规划

### 2.1 `zen-agent` 侧新增结构（Local Mode + 共享契约）

严格遵循 `docs/architecture.md` 六层向下依赖规范（`cli/` → `bot/` → `app/` → `tools/` → `agent/` → `providers/` → `types`/`events`），`bot/` **严禁被 `app/` 或内核反向 import**（需在 `tests/test_layering.py` 新增 `test_app_never_imports_bot` 门禁测试）。`BotSpec` 所需的 YAML 解析与 Schema 校验依赖（如 `pyyaml`、`pydantic`）以及所有渠道 SDK（如 `lark-oapi`、`dingtalk-stream`、`aiohttp`/`websockets` 等）**全部放入 `pyproject.toml` 的 `[bot]` 可选依赖组**，保持 `zen-agent` 内核仅强依赖 `httpx` 的极简红线：

```text
zenagent/
├── bot/                           # [新增] Local Bot Gateway & 共享 Python 契约
│   ├── spec.py                    # BotSpec 声明式配置解析、校验与 AgentProfile 构建器
│   ├── protocol.py                # InboundEnvelope / OutboundEnvelope / RichCard IR / ChannelCapabilities
│   ├── store.py                   # SQLite 状态库（dedup / session_routes / approval_tickets / triggers）
│   ├── router.py                  # 路由匹配、Session Key 生成、ACL 预检与内置斜杠指令拦截
│   ├── gateway.py                 # BotGateway 主循环：会话锁、并发排队/合并、SlotRegistry 池管理
│   ├── streaming.py               # AdaptiveThrottler：流式 Delta 聚合、IM 限流退避与降级策略
│   ├── approvals.py               # 持久化 ApprovalTicket + 桥接 PermissionBroker / ApprovalRouter
│   ├── triggers.py                # 独立 Cron/Webhook 触发器（复用 zenagent/automations/schedule.py & due.py）
│   ├── delegation.py              # 多 Bot 协作工具（delegate_to_bot）与防环/预算护栏
│   ├── secrets.py                 # SecretResolver（env / keychain / file，禁止泄露至 LLM 上下文）
│   └── channels/                  # Channel Adapter 插件目录
│       ├── base.py                # ChannelAdapter Protocol & 生命周期管理
│       ├── feishu.py              # 飞书 WS 长连接 + CardKit 流式卡片 + 回调
│       ├── dingtalk.py            # 钉钉 Stream + AI Card / Interactive Card
│       ├── telegram.py            # Telegram Long Polling / Webhook + InlineKeyboard
│       ├── slack.py               # Slack Socket Mode + Block Kit
│       ├── discord.py             # Discord Gateway WS + Embeds / Components
│       ├── web.py                 # 本地 SSE / WebSocket 调试端与桌面端桥接
│       └── webhook.py             # 通用 HMAC Webhook Ingress / Egress
└── cli/
    └── bot_cmd.py                 # [新增] `zen bot init|up|status|logs|test|doctor` CLI 入口
```

### 2.2 `zen-bot` 侧演进结构（Hosted Mode）

保留现有 `packages/*` 与 `apps/*` monorepo 骨架，补齐缺失环路与多渠道适配：

```text
zen-bot/
├── packages/
│   ├── contracts/                 # 升级 Wire v2（含 stream_delta / approval_request / approval_decision）+ BotSpec Zod Schema
│   ├── domain/                    # 扩展 ApprovalTicketState、TriggerState、ActionKind 词表
│   ├── infrastructure/            # 新增 migrations 0008~0009（approval_tickets / event_dedup / triggers / delivery_messages）
│   ├── application/               # 修复 router orderingKey、delivery kind、recovery 接入；新增 streaming_bridge.ts / approvals.ts / scheduler.ts
│   ├── channels/                  # 从单一 dingtalk/ 扩展为统一 ChannelAdapter 接口 + feishu/ dingtalk/ telegram/ slack/ discord/ webhook/
│   ├── runtime-port/              # 修复监听泄漏；升级为 SidecarPool（按 `(organization_id, sandbox_profile)` 分池，租户内多会话 Slot 复用 + 健康探针）
│   └── console-api/               # 新增审批队列、触发器管理、流式状态与 BotSpec 版本发布 API
├── apps/
│   ├── server/                    # Ingress HTTP（加 HMAC/平台验签 + 统一 Webhook 路由 + 审批回调端点）
│   ├── orchestrator/              # [新增/合并] 常驻跑 routeOnce / acceptDispatch / deliverOnce / recovery / scheduler / Stream 监听器
│   ├── worker/                    # 修复 postgresActionSink 接线；改用 SidecarPool 承接高并发执行
│   └── debug-console/             # 增加「待审批队列」「BotSpec 编辑器」「渠道连接健康面板」
└── agent/zenbot_runtime/          # 修复 zenagent 0.21.5 import 漂移；异步 stdin 循环；支持 Wire v2 与 SlotRegistry 多会话
```

---

## 3. Bot 定义与声明式配置（`BotSpec`）

Local Mode 与 Hosted Mode 共享同一份声明式 `bot.yaml`（Hosted Mode 存入 `bot_versions` 不可变快照，Local Mode 直接从 `.zenagent/bots/<id>.yaml` 加载并支持热重载）：

```yaml
apiVersion: zenbot/v1
kind: BotSpec
metadata:
  id: support-ops
  name: 研发值班助手
  tenant_id: default                 # Local Mode 固定 default；Hosted Mode 对应 organization_id
  project_id: core-backend
  version: "1.2.0"

runtime:
  model: "anthropic/claude-sonnet-4-5"
  fallback_models: ["openai/gpt-4.1"]
  system_prompt: |
    你是研发值班助手，负责排查告警与回答发布状态。
    严禁编造监控数据；高风险操作必须发起审批。
  coding_scaffolding: false          # 透传至 RuntimeOptions.coding_scaffolding
  max_turns: 16
  turn_timeout_sec: 180

capabilities:                        # 打破旧版 BOT_PROFILE 一刀切全关，按需声明
  profile_kind: bot
  read_only: false                   # false 时结合 tools_allow + approval_mode 受控开放
  tools_allow: ["read_file", "grep", "glob", "web_search", "delegate_to_bot"]
  tools_deny: ["bash"]               # 显式黑名单优先级高于白名单
  skills:
    enabled: true
    allow: ["incident-triage", "release-notes"]
  mcp:
    enabled: true
    servers: ["prometheus-readonly", "zen.feishu"]
  plugins: false
  context_files: true                # 允许加载项目 README / runbook

workspace:
  mode: per_project                  # shared | per_project | per_channel | ephemeral
  root: "/workspace/core-backend"
  sandbox:
    enabled: true                    # 启用 zenagent/tools/sandbox.py (Seatbelt / bwrap)
    allow_network: false

channels:
  - id: feishu-ops
    type: feishu
    transport: websocket             # websocket | webhook
    credentials_ref: "secret://feishu/ops-bot"   # 仅引用，绝不存明文
    routing:
      dm_policy: allowlist           # open | allowlist | disabled
      group_policy: mention_only     # mention_only | all | keyword
      session_scope: thread          # dm | chat | thread（群内按话题隔离上下文）

interaction:
  streaming:
    mode: card_patch                 # card_patch | edit_message | chunked | final_only
    throttle_ms: 500
    min_delta_chars: 24
  concurrency:
    per_session: queue               # queue | coalesce | steer | reject_busy
    max_queue_depth: 5
  approval:
    mode: ask                        # plan | ask | auto
    timeout_sec: 600                 # IM 审批默认 10 分钟
    approver_roles: ["admin", "oncall"]

triggers:
  - id: daily-digest
    type: cron
    schedule: "daily 09:30"          # 复用 zenagent/automations/schedule.py 语法
    timezone: "Asia/Shanghai"
    concurrency: skip                # skip | queue | replace
    quiet_hours: "22:00-08:00"
    prompt: "汇总昨日 P1/P2 告警并生成值班简报。"
    deliver_to:
      channel_id: feishu-ops
      target_id: "oc_xxx_oncall_group"
    unattended_policy: read_only     # 无人值守强制降权

governance:
  acl:
    allowed_users: ["u_alice", "u_bob"]
    allowed_chats: ["oc_xxx_oncall_group"]
  rate_limit:
    per_user_rpm: 15
    per_chat_rpm: 40
  budget:
    max_tokens_per_run: 64000
    max_daily_usd: 20.0
  delegation:
    max_hops: 3
```

#### `BotSpec.capabilities` → `zen-agent` 运行时装配映射契约

`zenagent/app/runtime/agent_profile.py` 当前仅提供 `tools_allow`、`skill_filter` 及布尔开关（`mcp`/`plugins`/`skills`/`templates`/`context_files`），`read_only` 属于 `RuntimeOptions`，且 `AgentProfile` 原生不含 `tools_deny` 与 `mcp.servers` 白名单。因此 `zenagent/bot/spec.py`（及 Sidecar `runner.py`）的装配器遵循如下显式映射规则：

| `BotSpec` 字段 | `zen-agent` 真实映射与落地方式 |
|---|---|
| `capabilities.read_only` | 映射至 `RuntimeOptions.read_only` |
| `capabilities.tools_allow` | 映射至 `AgentProfile.tools_allow`（装配期先减去 `tools_deny`） |
| `capabilities.tools_deny` | 装配期对静态工具表做差集，**同时**通过 `AgentProfile.before_tool_call` 钩子注入显式 deny 拦截器（确保动态加载的 MCP/Skill 工具同样受黑名单约束） |
| `capabilities.skills.enabled` / `allow` | `enabled` 映射至 `AgentProfile.skills`；`allow` 转为 `AgentProfile.skill_filter = lambda s: s.name in allow_set` |
| `capabilities.mcp.enabled` / `servers` | `enabled` 映射至 `AgentProfile.mcp`；**Phase 1 在 `zen-agent` 为 `AgentProfile` 增量扩展 `mcp_servers_allow: tuple[str, ...] \| None = None`** 并在 `MCPManager` 挂载阶段按 server 名过滤，防止多 Bot 共享同一项目目录时误挂其他 Bot 的 MCP 工具（扩展落地前，不同 MCP 集合的 Bot 须隔离配置目录） |
| `capabilities.plugins` / `context_files` | 分别映射至 `AgentProfile.plugins`、`AgentProfile.context_files` |

---

## 4. 多端 Channel Adapter 抽象

### 4.1 标准化协议模型

所有平台差异在 Adapter 边界被吸收，Gateway 只处理 4 个标准结构：

1. **`InboundEnvelope`（入站归一化）**
   - `event_id: str`（平台唯一事件/消息 ID，用于幂等去重）
   - `channel_type: Literal["feishu", "dingtalk", "telegram", "slack", "discord", "web", "webhook"]`
   - `account_id: str`（对应配置中的渠道实例 ID）
   - `chat_type: Literal["dm", "group", "thread"]`
   - `chat_id: str`, `thread_id: str | None`, `message_id: str`, `reply_to_id: str | None`
   - `sender: ExternalSender(platform_uid, display_name, is_bot, tenant_uid)`
   - `mentions: list[str]`（被 `@` 的 bot slug/id 列表）
   - `content_blocks: list[TextBlock | ImageBlock | FileBlock | QuoteBlock]`
   - `received_at: datetime`, `raw_metadata: dict`（保留平台回调令牌如钉钉 `sessionWebhook` 及其过期时间）
2. **`OutboundEnvelope`（出站统一消息）**
   - `target: DeliveryTarget(channel_id, chat_id, thread_id, reply_to_message_id, ephemeral_webhook?)`
   - `mode: Literal["send", "update", "delete", "typing", "reaction"]`
   - `target_message_id: str | None`（用于流式编辑或更新审批卡片）
   - `text: str | None`, `card: RichCardIR | None`, `attachments: list[AttachmentRef]`
   - `idempotency_key: str`
3. **`RichCardIR`（跨平台语义卡片中间表示）**
   - 组成：`header(title, status_badge)`、`sections(markdown / fields / tool_progress_list)`、`actions(list[CardButton(action_id, label, style, payload)])`、`footer(trace_id, usage_hint)`。
   - 渲染原则：各 Adapter 将 `RichCardIR` 映射为平台原生组件（飞书 CardKit JSON / 钉钉 AI Card / Slack Block Kit / Discord Embed + ActionRow / Telegram MarkdownV2 + InlineKeyboard），不支持卡片的渠道自动降级为结构化 Markdown 文本。
4. **`InteractionCallback`（交互回调）**
   - `callback_id`, `channel_type`, `account_id`, `chat_id`, `message_id`, `actor: ExternalSender`, `action_type`（`approval.allow` / `approval.always` / `approval.deny` / `ask.answer` / `run.cancel`）, `ticket_id`, `nonce`, `payload`。

### 4.2 平台能力矩阵与适配策略

| 渠道 | 首选入站（Local / Hosted） | 流式输出实现 | 审批交互载体 | 限流保护与降级 |
|---|---|---|---|---|
| **飞书 Feishu** | Local: WS 长连接（`lark-oapi`）<br>Hosted: WS / Event Subscription + 验签 | CardKit 流式卡片 Patch（`streaming_mode`） | 飞书互动卡片按钮回调 | 节流 400ms；触发 429 降级为阶段更新；最终补发终态卡片 |
| **钉钉 DingTalk** | Local & Hosted: Stream 模式（复用并修复 `zen-bot` `dingtalk/`） | AI Card 流式更新；兜底 `sessionWebhook` 分片 | 互动卡片回调（ActionCard） | 优先 `sessionWebhook`，过期后群聊走 `orgGroupMessages/send`、私聊走 `oToMessages/batchSend` |
| **Telegram** | Local: Long Polling<br>Hosted: Webhook (`X-Telegram-Bot-Api-Secret-Token`) | `sendMessage` 占位 + `editMessageText` | `InlineKeyboardMarkup` + `callback_query` | 群聊编辑严格节流 ≥ 1000ms（避开 20 msg/min 群限流）；超 4096 字自动分片 |
| **Slack** | Local: Socket Mode<br>Hosted: Events API + `X-Slack-Signature` | `chat.postMessage` + `chat.update`（原生 Thread） | Block Kit `actions` + Interactivity URL | 1 req/sec/channel 令牌桶；长输出折入 Thread |
| **Discord** | Gateway WebSocket | `send` + `edit`（2000 字上限，支持 Thread） | Embeds + Button Components | 遵守 `X-RateLimit-Reset-After` 动态退避；超长转附件 `.md` |
| **Web / Desktop** | SSE / WebSocket（直连 `zen rpc` 或 Gateway WS） | 逐帧推送原始 `AgentEvent` | 原生审批弹窗与结构化表单 | 无 IM 限流，直接零延迟流式 |
| **Webhook** | HTTP `POST /ingress/:sourceId/events`（HMAC-SHA256 验签） | 不流式（`final_only`） | 异步回调 URL（带签名） | 指数退避重试 + 死信队列（DLQ） |

---

## 5. Gateway、消息路由与会话映射

### 5.1 入站处理管线（Ingress Pipeline）

```text
Raw Platform Event
  ├─► [1. 验签与反重放] 校验平台签名 / Timestamp 窗口（±5min）
  ├─► [2. 归一化] Adapter 转为 InboundEnvelope（提取附件、引用、@mentions）
  ├─► [3. 幂等去重] 查 (channel_type, account_id, event_id) 唯一键（TTL 24h）；命中直接 ACK 200 丢弃
  ├─► [4. 控制指令拦截] 若为 `/stop` `/new` `/status` `/model` `/help` → Gateway 直接处理（不入 LLM 队列）
  ├─► [5. 身份映射与 ACL] ExternalSender → Principal；校验 allowed_users / allowed_chats / 限流配额
  ├─► [6. 路由匹配] 依据 account_id + chat_type + @mention/keyword 匹配目标 BotSpec（支持多 Bot 命中）
  └─► [7. 会话映射与入队] 计算 Session Key → 获取 Per-Session 锁 / 写入 Dispatch 队列
```

### 5.2 统一 Session Key 规范与会话隔离

彻底修复 `zen-bot` `router.ts:259` 遗漏 `conversationId` 的问题，统一采用五段式确定性 Session Key：

```text
SessionKey = "{tenant_id}:{project_id}:{bot_id}:{channel_id}:{scope_key}"
  其中 scope_key 按 BotSpec.channels[].routing.session_scope 决定：
  - dm     → "dm:{platform_uid}"
  - chat   → "chat:{chat_id}"
  - thread → "thread:{chat_id}:{thread_id or message_id}"
```

- **物理转录文件映射**：`{data_dir}/tenants/{tenant_id}/bots/{bot_id}/sessions/{sha256(SessionKey)}.jsonl`。
- **单写者保证**：无论 Local Mode 还是 Hosted Mode，该 JSONL 文件仅由 `zen-agent` `Runtime` 独占写入（受 `SessionLease` `flock` 保护）；Gateway/Postgres 仅记录路由元数据与展示消息，绝不双写 LLM 上下文。

### 5.3 并发控制与会话锁策略

由于 `zen-agent` 单 `Agent` 实例同一时刻仅允许 1 个活跃 run，Gateway 在 **Session Key 维度严格串行、跨 Session 维度并发**：

- **Local Mode**：内存 `dict[SessionKey, asyncio.Lock]` + `SlotRegistry` 常驻池（空闲 15 分钟自动 `close()` 回收，复用 `slot_pool.py` 的 `WARM_S = 900.0` 策略）。
- **Hosted Mode**：修复 `zen-bot` 现有 `session_lock.ts:31-47` 在 PG `READ COMMITTED` 下的 TOCTOU 竞态——在 `0008` 迁移中对 `event_dispatches` 增加部分唯一索引 `CREATE UNIQUE INDEX event_dispatches_active_session_uniq ON event_dispatches (organization_id, ordering_key) WHERE state IN ('leased', 'accepted')`，并在调度/认领事务内配合 `pg_advisory_xact_lock(hashtext(organization_id || ':' || ordering_key))`，从数据库层强制实现跨 Worker 分布式串行锁。
- **运行中收到同会话新消息（`interaction.concurrency.per_session`）**：
  - `queue`（默认）：排队等待当前 Turn 结束，超出 `max_queue_depth` 时回复排队提示。
  - `coalesce`：在排队期间将同一用户连续发出的多条短消息合并为单次 Prompt。
  - `steer`：仅当发送者与当前 Turn 发起者一致时，通过 `ChatController` / Wire `steer` 帧注入当前工具轮次之后。
  - 显式 `/stop`：立即触发 `AbortToken` / Wire `cancel` 帧协作式中止。

---

## 6. 交互协议：流式输出、审批闭环与 Sidecar Wire v2

### 6.1 流式输出与 IM 限流节流（`AdaptiveThrottler`）

IM 平台普遍对消息编辑/卡片更新有严格 QPS 限制（如 Telegram 群聊 20 次/分钟、Slack 1 次/秒），绝不能把 LLM 的每个 token delta 直接打向 IM API：

1. **事件投影**：订阅 `Agent.subscribe()` 的 `AgentEvent`（`message_update` 中的 `text_delta` / `thinking_delta`、`tool_execution_start` / `tool_execution_end`、`agent_end`）。
2. **三条件触发 Flush**：满足任一条件才向 Adapter 发送一次 `update`：
   - 距离上次 Flush ≥ `throttle_ms`（默认 500ms）**且** 新增字符 ≥ `min_delta_chars`（默认 24）；
   - 状态跃迁（如开始调用某工具、工具执行完毕、进入审批等待、Run 结束）；
   - 首次收到输出（尽快发送占位卡片，降低用户感知 TTFT）。
3. **429 自适应降级**：若 Adapter 返回 `rate_limited(retry_after)`，自动将 `throttle_ms` 翻倍（上限 5000ms）；连续 3 次 429 自动降级为「仅状态跃迁 + 最终终态输出」，绝不因流式刷新失败中断 Agent 执行。

```mermaid
sequenceDiagram
    autonumber
    participant User as IM 用户 (飞书/钉钉/Telegram)
    participant Adapter as Channel Adapter
    participant GW as Bot Gateway (Router & Lock)
    participant RT as Zen Agent Runtime (Slot/Sidecar)
    participant Throt as AdaptiveThrottler

    User->>Adapter: 发送消息 (@bot 查一下昨天的错误日志)
    Adapter->>GW: InboundEnvelope (已验签)
    GW->>GW: 幂等去重 + ACL校验 + 计算 SessionKey
    GW->>Adapter: 发送占位卡片 ("思考中..." · msg_id=M1)
    GW->>RT: 启动 Turn (持 Per-Session 锁)
    loop LLM 推理与工具调用
        RT-->>Throt: AgentEvent (text_delta / tool_start / tool_end)
        alt 满足时间窗(≥500ms) & 增量阈值 或 状态跃迁
            Throt->>Adapter: OutboundEnvelope(mode=update, target=M1, RichCardIR)
            alt 触发 429 Rate Limit
                Adapter-->>Throt: rate_limited(retry_after)
                Throt->>Throt: 退避加倍 throttle_ms / 降级为里程碑更新
            end
        end
    end
    RT-->>GW: agent_end (usage + final_text)
    GW->>Adapter: OutboundEnvelope(mode=update, target=M1, 终态卡片)
    GW->>GW: 释放 Per-Session 锁 + 记录审计日志
```

### 6.2 Human-in-the-Loop（HITL）异步审批闭环

`zen-agent` 现有的 `PermissionGate`（`zenagent/app/permissions.py`）通过 `before_tool_call` 钩子异步等待确认，而 `ApprovalRouter`（`zenagent/app/approval_router.py`）仅在内存中维护 `request_id → asyncio.Future`（RPC 默认 120s 超时）。在 IM 场景下，审批可能需要数分钟，且存在**群内非授权成员误点、重复点击、进程重启丢失 Future**三大风险。

新体系引入 **持久化 `ApprovalTicket` 状态机**：

- **数据字段**：`ticket_id`, `nonce`（防重放）, `trace_id`, `session_key`, `bot_id`, `tool_name`, `args_preview`, `risk_level`（来自 `Verdict`）, `allowed_approvers`（角色/用户白名单）, `channel_target`, `card_message_id`, `state`（`pending` / `approved` / `approved_session` / `denied` / `expired` / `orphaned`）, `expires_at`, `decided_by`, `decided_at`。
- **双模式执行策略**：
  - **短/中等待（默认 ≤ 10 分钟，在线挂起恢复）**：Local Mode 直接在 `PermissionBroker.set_confirm` 回调中创建持久化 `ApprovalTicket`，推送带按钮卡片，并 `await` `ApprovalRouter` Future；Hosted Mode 通过 Sidecar Wire v2 的 `approval_request` / `approval_decision` 帧完成同样的在线挂起与唤醒。
  - **重启容错与超长审批**：若进程在 `pending` 期间重启，启动恢复逻辑扫描所有未过期 `pending` 票据，将其状态标记为 `orphaned` 并更新 IM 卡片为「进程已重启，请重新触发」；若超时未批，自动 `deny` 并更新卡片为「已超时拒绝」，同时把拒绝原因作为 `is_error` 工具结果返回给模型优雅收尾。
  - **决策值映射契约（与 `PermissionBroker` 严格对齐）**：`zenagent/app/permissions.py` 中 `PermissionBroker.before_tool_call` 仅识别 `True` / `"allow"` 与 `"always"`（传入 `"allow_session"` 等其他值会落入默认拒绝分支）。因此 `ApprovalTicket.state` 到 `ApprovalRouter.resolve()` / Wire v2 `approval_decision.decision` 的唯一合法映射为：`approved → "allow"`、`approved_session → "always"`、`denied / expired / orphaned → "deny"`。
- **安全校验**：回调到达时，Gateway 必须强校验 `(ticket_id, nonce)` 一致、票据处于 `pending` 且未过期、且 `callback.actor` 属于 `allowed_approvers`（否则返回临时提示「无审批权限」且不改变票据状态）。

```mermaid
sequenceDiagram
    autonumber
    participant RT as Zen Agent Runtime (PermissionGate)
    participant GW as Bot Gateway (ApprovalService)
    participant DB as SQLite / Postgres (ApprovalTickets)
    participant Adapter as Channel Adapter
    participant Admin as 授权审批人 (IM)

    RT->>GW: before_tool_call 命中风险工具 (request_id, tool, args, verdict)
    GW->>DB: 写入 ApprovalTicket (state=pending, nonce, allowed_approvers, ttl=600s)
    GW->>Adapter: 发送审批交互卡片 (批准 / 本会话允许 / 拒绝)
    Adapter->>Admin: 展示审批卡片 (含风险等级与参数摘要)
    Admin->>Adapter: 点击 [批准] (携带 ticket_id + nonce + actor_id)
    Adapter->>GW: InteractionCallback
    GW->>DB: 原子校验: state==pending & 未过期 & nonce匹配 & actor∈approvers
    alt 校验失败 (越权/过期/重放)
        GW->>Adapter: 返回临时提示 (Ephemeral) "无权操作或已失效"
    else 校验通过
        GW->>DB: CAS 更新 state=approved, decided_by=actor_id
        GW->>Adapter: 更新原卡片为 "✅ 已由 @Admin 批准" (移除按钮)
        GW->>RT: resolve(request_id, "allow") (Local: ApprovalRouter / Hosted: Wire v2)
        RT->>RT: 在沙箱内执行工具并继续推理
    end
```

### 6.3 Hosted Mode 跨语言协议升级：Sidecar Wire v2

保留 `zen-bot` 优秀的 NDJSON + 双语言 Fixture 测试机制，将 `WIRE_VERSION` 升级至 `2`，解决 v1 的全部结构性缺陷：

| 方向 | Wire v2 帧类型 | 关键变更与解决的问题 |
|---|---|---|
| Platform → Sidecar | `init` | 增加 `slot_id`（支持**同租户内**单 Sidecar 进程复用 `SlotRegistry` 管理多个会话，避免反复 respawn；`SidecarPool` 进程池键强制以 `(organization_id, sandbox_profile)` 为隔离边界，禁止跨租户共享 Sidecar 进程）、`profile`（按 `BotSpec.capabilities` 声明开启 skills/mcp/read_only） |
| Platform → Sidecar | `run` / `steer` / `follow_up` / `cancel` / `close_slot` / `shutdown` | 全帧携带 `slot_id`；Python 侧改用 `asyncio` 异步读取 stdin + 独立 `asyncio.Task` 执行 `runner.run`，确保运行中 `steer`/`follow_up`/`cancel` 实时生效且 `follow_up` 正确调用 `chat.follow_up` |
| Sidecar → Platform | `stream_delta` | **新增**：推送有界流式增量（`slot_id`, `execution_id`, `seq`, `kind: text|thinking|tool_status`, `delta`），驱动 Hosted Mode 流式卡片 |
| Sidecar → Platform | `approval_request` | **新增**：挂起等待平台侧审批（`slot_id`, `execution_id`, `request_id`, `tool_name`, `args_preview`, `verdict`） |
| Platform → Sidecar | `approval_decision` | **新增**：下发审批结果（`slot_id`, `request_id`, `decision: "allow" | "always" | "deny"`, `reason`），与 `PermissionBroker.before_tool_call` 契约严格一致 |
| Sidecar → Platform | `event` / `action` / `run_end` | 保留 v1 契约，统一 `action.kind` 词表（`channel.reply` 等），并在 `hello_ack` 返回 `zenagent_version` 供平台版本巡检 |

---

## 7. 事件与定时触发（Cron / Webhook / Event Bus）

1. **统一封装为 `TriggerEnvelope`**：Cron 到期、外部 Webhook（如 GitHub/告警平台）、内部事件总线消息全部归一化为 `TriggerEnvelope(trigger_id, origin="cron"|"webhook"|"event", idempotency_key, bot_id, prompt, deliver_to, unattended_policy)`，复用同一套路由、会话锁与投递管线。
2. **解耦与复用 `zen-agent` 调度内核**：
   - 直接复用 `zenagent/automations/schedule.py`（`interval`/`daily`/`weekly`/`monthly`/`once`/`cron` 日历级时间算术）与 `zenagent/automations/due.py`（漏跑 catch-up 判定）。
   - 将调度执行从 `zenagent/cli/rpc/automations.py`（原绑定桌面进程且 `MAX_CONCURRENT_RUNS = 1`）中解耦，在 Local Mode 的 `zen bot up` 中作为独立协程运行（支持配置并发度 `max_concurrent_triggers`，默认 3）；在 Hosted Mode 中由 Postgres 租约表驱动多实例无重复调度。
3. **无人值守安全保障**：
   - 触发幂等键：`trigger:{trigger_id}:{scheduled_slot_ts}`，防止重启或双活重复触发。
   - 静默窗口（`quiet_hours`）：非 P0 级别定时简报落入静默时段时自动推迟或仅静默落库不推送 IM。
   - 权限降级：`origin != "human"` 时强制应用 `unattended_policy`（默认 `read_only`，写操作必须挂起发异步审批卡片或直接拒绝）。

---

## 8. 多 Bot 协作与能力装配

1. **显式群聊多 Bot 路由**：
   - 复用 `zen-bot` `internal_channel.ts` 与 `mentioned_slugs` 机制：群消息 `@bot-a @bot-b` 时，Router 为每个被 `@` 的 Bot 独立生成 Dispatch（各自独立 Session Key 与并发锁），互不干扰；未 `@` 任何 Bot 时按 `group_policy` 决定静默忽略或交由默认分诊 Bot。
2. **结构化 Bot-to-Bot 委托（`delegate_to_bot` 工具）**：
   - 当主 Bot 需要领域专家 Bot 协助时，通过标准 `AgentTool`（`delegate_to_bot(target_bot_id, task, context_summary)`）发起子任务，而非在群聊里互相 `@` 刷屏。
   - Local Mode 通过 Gateway 进程内直调目标 Bot 的独立 Slot；Hosted Mode 通过写内部事件/子 Dispatch 并等待结果回传。
3. **防失控护栏（强制执行）**：
   - **调用链防环**：每次委托透传 `call_chain: list[str]`（如 `["triage-bot", "db-bot"]`），若 `target_bot_id in call_chain` 直接拒绝。
   - **最大跳数**：`len(call_chain) >= bot.governance.delegation.max_hops`（默认 3）时拒绝。
   - **预算与超时透传**：子委托的超时与 Token 预算严格不得超过父 Turn 剩余配额。
   - **内部聊天室压测**：保留 `zen-bot` 的 Rooms（内部频道）能力，作为多 Bot 协作的离线自动化回归环境。

---

## 9. 身份、权限、沙箱与安全治理

采用**四层纵深防御**，重点防范 IM 群聊多发言人场景下的提示词注入（Prompt Injection）与越权执行：

1. **L1 · 身份映射与渠道 ACL**：
   - 建立 `ExternalIdentity(channel_type, account_id, platform_uid)` → `Principal(user_id, tenant_id, roles)` 映射表。
   - 所有入站消息和交互回调必须先过 `allowed_chats` / `allowed_users` / 租户归属校验；未授权用户直接静默忽略或返回标准化拒绝文案，绝不进入 LLM。
2. **L2 · 提示词注入隔离与能力最小化**：
   - 群聊消息注入 LLM 时强制携带结构化发言人信封（`[sender=alice, role=member, chat=oc_xxx]`），将不可信用户输入与 System Prompt 清晰分隔。
   - 通过 `BotSpec.capabilities` 生成精确的 `AgentProfile`（`tools_allow` 白名单 + `tools_deny` 黑名单），群聊公开 Bot 默认 `read_only=True`。
3. **L3 · 工具权限门禁与不可降级围栏**：
   - 完整复用 `zenagent/app/permissions.py::PermissionGate` 与 `zenagent/app/safety.py`：任何凭据路径读取（如 `~/.zenagent` 密钥、`.env`）在所有模式下**永不降级**；审批卡片仅允许 `approver_roles` 点击。
   - 所有渠道凭据与 API Key 仅通过 `SecretResolver`（环境变量 / macOS Keychain / KMS）按需注入 Adapter 或 Runtime，**严禁写入 `BotSpec` YAML、数据库明文字段、日志或 LLM 上下文**。
4. **L4 · 工作区与 OS 沙箱隔离**：
   - 启用 `zenagent/tools/sandbox.py`（macOS Seatbelt / Linux `bwrap`）限制文件系统读写与网络出站；
   - Hosted Mode 严格保持 `organization_id` 复合外键隔离（继承 `zen-bot` 迁移设计）与按租户分目录的 `session_path` / `workspace` 隔离，禁止跨租户共享 Sidecar 进程。

---

## 10. 可观测性、容错与运维

1. **全链路追踪**：
   - 每条入站消息/触发器在 Ingress 阶段分配全局唯一 `trace_id`（W3C Trace Context 格式），贯穿 `InboundEnvelope → Dispatch → Execution → AgentEvent → ToolCall → ApprovalTicket → OutboundDelivery`。
   - Hosted Mode 扩展 `apps/debug-console` 的五段轨视图（`Now / Events / Chain / Execution / Rooms`），新增「待审批队列」「渠道长连接健康灯」「流式限流统计」面板；Local Mode 通过 `zen bot logs --trace <id>` 与本地 Web Debug UI 提供同等排查能力。
2. **失败分类、重试与降级矩阵**：
   - 继承并扩展 `zen-bot` 的四类错误语义：
     - `transient`（网络抖动/5xx）：指数退避重试（1s → 4s → 16s，最多 3 次）。
     - `rate_limited`（429）：按 `Retry-After` 退避，流式刷新自动降级为最终态投递。
     - `uncertain`（投递超时但服务端可能已落盘）：**禁止盲目重试**（防止重复发消息刷屏），记录告警供人工核对或按平台支持情况做幂等查询。
     - `permanent_error`（4xx 鉴权失败/群已解散/参数非法）：立即停止重试，转入死信队列（DLQ）并触发运维告警。
3. **崩溃恢复与优雅停机**：
   - 修复 `zen-bot` `recovery.ts` 未接入主循环的问题：启动时及定时扫描过期租约，按 `decideRecovery()` 决定重入队或标为 `interrupted`。
   - 优雅停机（`SIGINT`/`SIGTERM`）：停止接收新入站 → 等待活跃 Turn 在宽限期（如 30s）内自然收尾并落盘 JSONL → 超时则协作式 `cancel` → 释放 `SessionLease` 与渠道长连接。
4. **配置热重载**：
   - Local Mode 监听 `bot.yaml` 变更，仅对新创建的 Turn/Slot 生效，不打断运行中会话；Hosted Mode 通过发布不可变 `bot_versions` 实现灰度切换与一键回滚。

---

## 11. 与现有桌面端（Desktop）及 CLI 的协同

保持 `zen-agent` 生态的一体化体验，不割裂用户工作流：

1. **共享内核与资产**：Desktop（`desktop/` via `zen rpc`）、CLI 与 Local Bot Gateway 共享同一套 `~/.zenagent/` 配置、模型目录、Skills、MCP 配置与 `Session` JSONL 存储。
2. **跨端接力（Handoff）与共享审批**：
   - 用户在飞书/钉钉给本地 Bot 下发长任务时，可在桌面端实时看到该 Bot Session（通过 `SessionLease` 只读观测，写操作互斥防冲突）；
   - 若 Bot 触发高危工具审批，既可在 IM 卡片点击批准，也可在桌面端审批队列（复用 `ApprovalRouter`）一键放行，两端状态通过持久化 `ApprovalTicket` 实时同步。
   - **跨进程审批唤醒机制**：由于 `desktop/`（连接 `zen rpc`）与 `zen bot up` 处于不同进程，仅靠共享 SQLite 无法立刻唤醒挂在 `zen bot up` 内存里的 `ApprovalRouter` Future。因此 `zen bot up` 暴露仅监听本机的 **Local Control Plane**（Unix Domain Socket `~/.zenagent/bot/control.sock` 或 loopback HTTP + 随机 Bearer Token）：`desktop/` 或 `zen bot approve <ticket_id>` 调用该控制面接口原子 CAS 更新 `ApprovalTicket` 并立即触发内存中的 `ApprovalRouter.resolve(request_id, decision)`；同时保留 2 秒低频 SQLite 轮询作为控制面不可达时的兜底。
3. **统一 CLI 运维体验（`zen bot`）**：
   - `zen bot init`：交互式生成 `bot.yaml` 与凭据占位。
   - `zen bot up [--bot <id>] [--watch]`：启动 Local Bot Gateway（含长连接、调度器与本地 Web 调试台）。
   - `zen bot status / logs / approve <ticket_id>`：查看渠道连接状态、活跃 Slot、实时追踪日志与终端快速审批。
   - `zen bot test --channel mock`：离线模拟群聊 `@mention`、流式卡片与审批回调，零真实 IM 依赖即可验证 Bot 行为。

---

## 12. 核心数据模型与接口契约

### 12.1 核心 Python Protocol（`zenagent/bot/protocol.py`）

```python
class ChannelAdapter(Protocol):
    channel_type: str
    account_id: str
    capabilities: ChannelCapabilities

    async def start(
        self,
        on_message: Callable[[InboundEnvelope], Awaitable[None]],
        on_interaction: Callable[[InteractionCallback], Awaitable[None]],
    ) -> None: ...

    async def send(self, envelope: OutboundEnvelope) -> DeliveryReceipt: ...
    async def health(self) -> ChannelHealth: ...
    async def stop(self) -> None: ...
```

### 12.2 Hosted Mode 新增数据库迁移草案（`0008_approvals_and_triggers.sql`）

在 `zen-bot` 现有 `0001~0007` 多租户复合外键体系上增量扩展（Local Mode SQLite 保持同构表结构）：

- **会话串行锁索引（修复 TOCTOU 竞态）**：在现有 `event_dispatches` 表上增加部分唯一索引 `CREATE UNIQUE INDEX event_dispatches_active_session_uniq ON event_dispatches (organization_id, ordering_key) WHERE state IN ('leased', 'accepted')`，彻底替代易竞态的 `SELECT` 预检。
- **事件与回调去重（复用不重复）**：Hosted Mode 入站事件去重**直接复用** `0003_event.sql:34` 已有的 `events_idempotency_idx` 唯一索引；仅针对交互卡片按钮回调/Webhook 回调增设轻量 `interaction_dedup(organization_id, channel_type, account_id, callback_id, expires_at)`；Local Mode SQLite 无 Postgres `events` 表，使用统一的 `event_dedup(channel_type, account_id, event_id, expires_at)` 表。
- `approval_tickets(id, organization_id, project_id, execution_id, bot_id, session_key, request_id, nonce, tool_name, args_preview, risk_level, allowed_approvers_json, channel_target_json, card_message_id, state, expires_at, decided_by, decided_at, created_at)`：支撑异步 HITL 审批闭环与重启恢复。
- `bot_triggers(id, organization_id, project_id, bot_id, trigger_type, schedule_expr, timezone, quiet_hours, prompt, deliver_to_json, unattended_policy, concurrency_policy, next_fire_at, enabled)` + `trigger_runs(...)`：支撑 Cron/Webhook 幂等调度。

---

## 13. 分阶段实施路线图（MVP → 完整体系）

坚持「先修基线、再出可用闭环、最后扩广度与多租户企业级能力」，严控每阶段复杂度与验收标准（DoD）：

| 阶段 | 核心目标 | 关键交付项 | 验收标准（DoD） |
|---|---|---|---|
| **Phase 0：基线修复与契约对齐**<br>（1 周） | 消除 `zen-bot` 现有断链与 SDK 漂移，确立双端共享契约 | 1. 修复 `runner.py:45,46,48` 对 `zenagent` 0.21.5 的 import 漂移（`zenagent.app` 门面 + `zenagent.agent.protocol.AgentTool`）并更新 `test_sdk_surface.py`<br>2. 修复 `zen-bot`：`router.ts` `orderingKey` 补齐 `conversationId`、`0008` 加 `event_dispatches` 活跃会话部分唯一索引消除 TOCTOU、`toolbox.py`/`delivery.ts` `action.kind` 统一、`worker` 接通 `postgresActionSink`、`dingtalk/send.ts` 群聊兜底修复<br>3. 定义 `BotSpec` v1 Schema（Pydantic + Zod）与 Wire v2 契约 fixture | `zen-bot` 单测 + Python sidecar 契约测试全绿；`zen-agent` `pytest` + `test_layering.py` + `check_shape.py` 全绿；端到端钉钉消息在真实 worker 中完成「入站→思考→落库 Action→出站回复」 |
| **Phase 1（MVP）：Local Bot Gateway + 双渠道 + 审批闭环**<br>（2–3 周） | 在 `zen-agent` 内交付开箱即用的个人/团队单机 Bot 体验 | 1. 实现 `zenagent/bot/` 核心（`BotSpec`、SQLite 状态库、路由与 Per-Session 锁、`SlotRegistry` 池、`AdaptiveThrottler`、持久化 `ApprovalTicket` + Local Control Plane）；在 `zen-agent` 扩展 `AgentProfile.mcp_servers_allow` 与 `test_app_never_imports_bot` 门禁<br>2. 接入 **飞书（WS + CardKit）** 与 **钉钉（Stream + AI Card）** + 本地 Web/Mock 渠道（全部依赖归入 `[bot]` 可选组）<br>3. 交付 `zen bot init/up/status/logs/test/approve` CLI，按 `BotSpec` 受控开放 Skills/MCP 与沙箱 | 零 Postgres 依赖，3 分钟内通过 `zen bot up` 跑通飞书/钉钉群 `@bot` 流式卡片回复；触发高危工具时 IM 弹出审批卡片，管理员点击批准后完成沙箱执行，非管理员点击被拒绝；429 模拟下自动降级不崩溃 |
| **Phase 2：Hosted Platform 闭环 + Sidecar Wire v2 + 多渠道扩展**<br>（3–4 周） | 将 `zen-bot` 演进为高并发、可观测的多租户托管平台 | 1. 升级 `zenbot_runtime` 异步 stdin 循环与 Wire v2（`stream_delta` / 实时 `cancel` & `steer` / `approval_request` / `SlotRegistry` 多会话复用）<br>2. 新增 `apps/orchestrator` 常驻串联 `routeOnce`/`acceptDispatch`/`deliverOnce`/`recovery`，修复监听泄漏<br>3. 落地 `0008` 审批与去重迁移；扩展 **Telegram / Slack / Discord / Webhook（HMAC 验签）** 渠道适配器 | 并发 20 个不同会话在同一 Worker 池并行不串台、同会话严格串行；运行中 `/stop` 2 秒内中断 Sidecar；`debug-console` 完整展示五段轨 + 待审批队列；崩溃重启后 `recovery` 自动接管未完成任务 |
| **Phase 3：定时/事件触发、多 Bot 协作与桌面端协同**<br>（2–3 周） | 补齐主动式 Agent、多 Bot 协作与全端一体化体验 | 1. 解耦 `zenagent/automations/` 接入独立 `TriggerScheduler`（支持 Cron/Webhook、静默窗口、无人值守降权）<br>2. 实现 `delegate_to_bot` 工具与防环/最大跳数/预算透传护栏，用 Rooms 跑通多 Bot 压测<br>3. 打通 `desktop/` 桌面端只读观测 Bot 会话与跨端审批同步；补齐多租户配额、Secret KMS 与 DLQ 告警 | Cron 定时简报准确按日历触发并投递至目标群，无人值守拒绝未授权写操作；多 Bot 委托在环路测试中被拦截；IM 发起的审批可在桌面端一键放行且双向状态一致 |

---

## 14. 关键架构决策记录（ADR 摘要）

1. **ADR-01：为何不合并成单语言仓库，而是采用「共享契约 + 双形态」？**  
   `zen-agent` 坚持极简纯 Python 内核（唯一强依赖 `httpx`）面向个人本地与嵌入式场景；`zen-bot` 已在 TS + PostgreSQL 上沉淀了完整的多租户事务模型、租约原语与 React 值班台。强行用 Python 重写托管平台或用 TS 重写 Agent 内核均会带来巨大沉没成本。通过统一 `BotSpec`、Channel Envelope 与 Wire v2 契约，两条线共享同一运行时核心，成本最低且各自发挥生态优势。
2. **ADR-02：为何必须将 `ApprovalTicket` 持久化而非仅依赖 `ApprovalRouter` 内存 Future？**  
   IM 审批具有跨分钟异步性、多用户并发点击与进程重启风险。持久化票据既提供 CAS 防重放与角色鉴权，又为桌面端/值班台提供统一的待审批视图，同时在重启后能主动清理孤儿卡片避免用户死等。
3. **ADR-03：为何 `Session` JSONL 始终由 `zen-agent` 独占写入？**  
   避免双写一致性灾难（上下文压缩边界、崩溃尾部修复、工具结果配对均由 `zen-agent` 负责）。平台层只存路由与展示投影，通过 `session_path` 锚定文件，长期维护成本最低。
