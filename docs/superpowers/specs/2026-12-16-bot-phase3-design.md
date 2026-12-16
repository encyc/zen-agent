# Zen Agent Bot Phase 3 详细实现设计文档

> **文档定位**：面向执行 Agent 的 Phase 3 落地实施规范（可直接拆分为独立并行任务交付）  
> **前置基线**：Phase 0（`zen-bot` 基线修复）、Phase 1（`zen-agent` Local Bot Gateway MVP，已合入 `main @ d7b8829d`）、Phase 2（`zen-bot` Hosted Platform Wire v2 + `SidecarPool` + `0009` 迁移 + `apps/orchestrator` + 多渠道 + Console Approvals/Channels 面板）均已完成。  
> **母架构文档**：[2026-12-16-bot-system-architecture-design.md](file:///Users/mac/zen-agent/docs/superpowers/specs/2026-12-16-bot-system-architecture-design.md)  
> **涉及仓库**：
> - `/Users/mac/zen-agent`（Python 内核、Local Bot Gateway、`zen rpc`、`desktop/` 桌面端）
> - `/Users/mac/zen-bot`（TypeScript 多租户托管平台 + Python Sidecar）

---

## 1. Phase 3 目标与边界

Phase 3 将 Bot 体系从「被动响应 IM 消息」升级为**主动触发、多 Bot 协作、跨端协同与企业级治理闭环**，拆分为四个正交子系统：

| 子系统 | 核心目标 | 主要落点 |
|---|---|---|
| **3.1 主动定时与事件触发** | 解耦 `zenagent/automations/` 落地独立 `TriggerScheduler`（Cron / Webhook / Event Bus），支持静默窗口、幂等防重跑与无人值守强制降权 | `zen-agent/zenagent/bot/triggers.py` + `zen-bot/packages/application/src/scheduler.ts` + `apps/orchestrator` |
| **3.2 多 Bot 结构化协作** | 实现标准工具 `delegate_to_bot` 与四重防失控护栏（防环、最大跳数、剩余超时/Token 预算透传），并用 Rooms 跑通多 Bot 压测 | `zen-agent/zenagent/bot/delegation.py` + `zen-bot/agent/zenbot_runtime/toolbox.py` + `packages/application/src/delegation.ts` |
| **3.3 桌面端协同与跨端审批** | 打通 `desktop/` 只读观测 Bot 会话，以及 IM 卡片与桌面端审批队列双向实时同步（经 `zen rpc` → `LocalControlPlane`） | `zen-agent/zenagent/cli/rpc/` + `zen-agent/desktop/src/` |
| **3.4 企业级治理补齐** | 补齐多租户 Token/每日美元预算配额、Secret KMS 扩展点与死信队列（DLQ）运维告警 | `zen-agent/zenagent/bot/secrets.py` + `zen-bot/packages/infrastructure/migrations/0010_*.sql` + `packages/application/` + `console-api` / `debug-console` |

### 强制架构红线（所有执行 Agent 必须遵守）

1. **`zen-agent` 分层与依赖红线**：
   - `cli/ → bot/ → app/ → tools/ → agent/ → providers/ → types/events` 单向依赖；`app/` 及底层严禁反向 import `bot/`（`pytest tests/test_layering.py` 必须全绿）。
   - `zen-agent` 核心 `pyproject.toml` `[project].dependencies` 只能保持 `httpx>=0.28.1`，任何新第三方依赖必须放 `[project.optional-dependencies].bot` 并懒加载。
   - `python scripts/check_shape.py` 必须返回 `architecture shape: ok`。
2. **`zen-bot` 契约与多租户红线**：
   - `agent/zenbot_runtime/` 严守 `test_sdk_surface.py`（仅允许从 `zenagent.app`、`zenagent.agent.protocol` 等白名单导入）。
   - 所有新增 PostgreSQL 迁移从 **`0010_*.sql`** 起编（严禁修改 `0001`~`0009`），所有新表必须带 `organization_id` 复合外键。
   - 所有新增逻辑必须配套**零 PostgreSQL 依赖的纯单元测试**（可离线全绿），同时保持 `pnpm typecheck` 零错误。

---

## 2. 子系统 3.1：主动定时与事件触发（Cron / Webhook / Event Bus）

### 2.1 统一数据契约：`TriggerEnvelope`

所有非人工消息触发（Cron 到期、外部 Webhook、内部事件）统一归一化为 `TriggerEnvelope` 进入现有 Gateway / Orchestrator 管线：

```python
# zenagent/bot/triggers.py (Python) — TS 侧在 zen-bot/packages/contracts/src/triggers.ts 同构定义
@dataclass(frozen=True)
class TriggerEnvelope:
    trigger_id: str
    origin: Literal["cron", "webhook", "event"]
    idempotency_key: str           # Cron: f"trigger:{trigger_id}:{scheduled_slot_ts}"
    bot_id: str
    tenant_id: str                 # Local Mode = "default"; Hosted Mode = organization_id
    project_id: str
    prompt: str
    deliver_to: DeliveryTarget     # 目标 channel_id + chat_id (+ 可选 thread_id)
    unattended_policy: Literal["read_only", "ask_approval", "deny_writes"] = "read_only"
    scheduled_at: datetime
    trace_id: str
    metadata: dict[str, Any] = field(default_factory=dict)
```

### 2.2 Local Mode 实现（`zen-agent`）

1. **复用已有日历算术内核（严禁重写 cron 解析器）**：
   - 直接复用 `zenagent/automations/schedule.py` 的 `parse_schedule(expr) -> Schedule` 与 `Schedule.next_slot(after: float) -> float | None`（支持 `interval` / `daily` / `weekly` / `monthly` / `once` / `cron` 六种日历语义与 DST 跳过）。
   - 参考 `zenagent/automations/due.py` 的 `effective_anchor` 与 `CATCHUP_LATE_S` / `ONCE_EXPIRY_S` 规则，但**不耦合 `zenagent/cli/rpc/automations.py` 的桌面单并发限制（`MAX_CONCURRENT_RUNS = 1`）**。
2. **新增 `zenagent/bot/triggers.py`**：
   - `is_in_quiet_hours(now: datetime, quiet_hours: str | None, tz_name: str) -> bool`：解析 `"HH:MM-HH:MM"`（正确处理跨午夜区间如 `"22:00-08:00"`）并按 `zoneinfo.ZoneInfo(tz_name)` 判断。落入静默窗口且非 P0 时：记录 `skipped_quiet_hours` 审计日志，不向 IM 投递（或延迟至窗口结束，按配置）。
   - `TriggerScheduler`：
     - 构造参数：`bots: Sequence[BotSpec]`, `store: BotStore`, `gateway: BotGateway`, `max_concurrent_triggers: int = 3`, `poll_interval_sec: float = 5.0`, `clock: Callable[[], datetime] = ...`
     - `start()` / `stop()` / `tick_once(now=None) -> list[TriggerRunRecord]`（暴露 `tick_once` 便于确定性单测）。
     - 使用 `asyncio.Semaphore(max_concurrent_triggers)` 控制并发。
     - 并发策略（对齐 `TriggerSpec.concurrency`）：
       - `skip`（默认）：同一 `trigger_id` 已有 `running` 记录时直接跳过并写审计。
       - `queue`：等待上一个 run 结束后顺序执行。
       - `replace`：取消当前运行中的 trigger task 后启动新一次。
     - 幂等防重跑：以 `trigger:{trigger_id}:{int(slot_ts)}` 写入 SQLite `trigger_runs` 唯一键，进程重启或重复 tick 绝不双跑。
3. **扩展 `zenagent/bot/store.py`**：
   - 增量建表 `trigger_runs(id, trigger_id, bot_id, idempotency_key UNIQUE, scheduled_at, started_at, ended_at, state, trace_id, summary, error)`（`state`: `running | completed | failed | skipped_quiet_hours | skipped_busy | cancelled`）。
   - 提供 `record_trigger_run_if_new(...)`、`finish_trigger_run(...)`、`get_active_trigger_run(trigger_id)`、`get_last_trigger_run(trigger_id)`、`list_trigger_runs(...)`。
4. **无人值守降权接线（`zenagent/bot/gateway.py`）**：
   - 新增 `BotGateway.handle_trigger(envelope: TriggerEnvelope) -> str`：
     - 强制检查 `envelope.origin != "human"`：
       - `read_only`（默认）：装配本次 Turn 的 `RuntimeOptions` 时强制 `read_only=True`，且注入 `before_tool_call` 拦截所有写工具返回明确拒绝原因；
       - `ask_approval`：允许进入 `ApprovalService` 挂起向 `deliver_to` 群发送异步审批卡片，未获管理员批准前不执行；
       - `deny_writes`：同 `read_only` 并显式记入安全审计。
     - 执行完成后通过 `deliver_to` 对应的 `ChannelAdapter` 投递结果卡片，失败走错误分类并写审计日志。
5. **CLI 接入（`zenagent/cli/bot_cmd.py`）**：
   - `zen bot up` 自动启动 `TriggerScheduler`（支持 `--no-triggers` 开关）；
   - 新增 `zen bot triggers list` 与 `zen bot triggers run <trigger_id>`（手动立即触发一次，便于运维验证）。

### 2.3 Hosted Mode 实现（`zen-bot`）

1. **数据库层（直接复用 `0009` 已建表）**：
   - `packages/infrastructure/migrations/0009_approvals_dedup_and_streaming.sql` 已建好 `bot_triggers` 与 `trigger_runs`。
   - 新增 `packages/application/src/scheduler.ts`：
     - 抽象 `TriggerStore` 接口 + `InMemoryTriggerStore`（供零 PG 单测）+ `PostgresTriggerStore`（使用 `FOR UPDATE SKIP LOCKED` 认领 `enabled = true AND next_fire_at <= now()` 的到期触发器，写入 `trigger_runs` 唯一幂等键 `trigger:{trigger_id}:{slot_ts}`，并原子推进 `next_fire_at`）。
     - 实现轻量 TS 日历表达式求值（支持 `interval`、`daily HH:MM`、`weekly`、`once` 与标准 5 段 cron）及 `quiet_hours` 判定。
     - 到期触发器统一生成 `trigger.fired` 内部事件（携带 `origin: "cron" | "webhook"`, `unattended_policy`, `deliver_to`）写入 `events` 表，自动复用现有 `router → dispatch → worker → delivery` 全管线。
2. **接入 `apps/orchestrator/src/orchestrator.ts`**：
   - 在 `OrchestratorRole` 中新增 `"scheduler"` 角色，定时调用 `scheduleOnce()`；默认纳入 `ALL_ROLES`。
3. **Worker 无人值守降权**：
   - `packages/application/src/sidecar_runtime.ts` 在构造 Wire v2 `init.profile` 时，若触发事件 `origin !== "human"` 且 `unattended_policy === "read_only"`，强制覆盖 `profile.read_only = true`。

---

## 3. 子系统 3.2：多 Bot 结构化协作（`delegate_to_bot` + 防失控护栏）

### 3.1 工具定义与调用契约

通过标准 `AgentTool` 暴露给主 Bot，替代群聊互相 `@` 刷屏：

```json
{
  "name": "delegate_to_bot",
  "description": "将子任务结构化委托给同租户内的领域专家 Bot 执行并返回结果摘要。",
  "parameters": {
    "type": "object",
    "required": ["target_bot_id", "task"],
    "properties": {
      "target_bot_id": { "type": "string", "description": "目标专家 Bot 的 slug 或 id" },
      "task": { "type": "string", "description": "清晰、自包含的子任务说明与期望输出格式" },
      "context_summary": { "type": "string", "description": "必要的背景摘要（禁止透传密钥）" },
      "timeout_sec": { "type": "integer", "description": "可选子任务超时，不得超过父 Turn 剩余超时" }
    }
  }
}
```

### 3.2 四重强制护栏（Local & Hosted 必须完全一致）

每次委托携带不可伪造的 `DelegationContext`：

```python
@dataclass(frozen=True)
class DelegationContext:
    trace_id: str
    root_session_key: str
    call_chain: tuple[str, ...]      # 例如 ("risk-monitor", "strategy-eval")
    max_hops: int                    # 来自 BotSpec.governance.delegation.max_hops，默认 3
    deadline_monotonic: float        # 父 Turn 绝对截止时间戳
    remaining_token_budget: int      # 父 Turn 剩余可用 Token 预算
    unattended_policy: str | None    # 若父任务无人值守，子委托必须继承同等或更严降权
```

| 护栏 | 校验规则 | 触发时行为 |
|---|---|---|
| **1. 目标存在与权限** | 目标 Bot 必须存在于同租户且 `enabled/active`，且在调用方 `capabilities.tools_allow` 允许 `delegate_to_bot` | 返回结构化错误 `DelegationError("target_not_found" \| "unauthorized")`（`is_error=True`，不崩溃） |
| **2. 调用链防环** | `target_bot_id in ctx.call_chain` | 立即拒绝，返回 `DelegationError("cycle_detected", chain=ctx.call_chain + (target_bot_id,))` 并写审计日志 |
| **3. 最大跳数限制** | `len(ctx.call_chain) >= ctx.max_hops` | 立即拒绝，返回 `DelegationError("max_hops_exceeded")` |
| **4. 超时与预算透传** | `child_timeout = min(requested_timeout, max(1.0, ctx.deadline_monotonic - now))`；`child_budget = min(target_bot.max_tokens_per_run, ctx.remaining_token_budget)`；若剩余时间 ≤ 1s 或剩余预算 ≤ 0 直接拒绝 | 子任务超时自动协作式 `cancel`；子任务实际消耗 Token 扣减回父级账本 |

### 3.3 双形态落地细节

1. **Local Mode（`zen-agent/zenagent/bot/delegation.py`）**：
   - 实现 `DelegationGuard`、`DelegationContext`、`make_delegate_to_bot_tool(gateway, current_bot, ctx) -> AgentTool`（严格通过 `zenagent.agent.protocol.AgentTool` 定义）。
   - 子委托会话 Key 规范：`"{tenant_id}:{project_id}:{target_bot_id}:delegation:{root_trace_id}:hop{len(call_chain)}"`，避免与目标 Bot 的主群聊会话锁死锁。
   - 通过 `gateway.run_delegated_turn(...)` 在进程内复用目标 Bot 的 `SlotRegistry` 池与 `BotSpec`（含目标 Bot 自身的 `skills`/`mcp`/`tools_deny` 约束），返回 `{status, target_bot_id, text, tokens_used, trace_id}`。
   - 在 `BotGateway` 装配 Turn 工具集时，若 `spec.capabilities` 允许 `delegate_to_bot`，自动经 `build_runtime_config(..., extra_tools=(delegate_tool,))` 注入。
2. **Hosted Mode（`zen-bot`）**：
   - `packages/application/src/delegation.ts`：实现 `DelegationCoordinator`（校验四重护栏 → 写入 `type="bot.delegation.requested"` 内部事件并在 `payload` 携带 `call_chain`、`deadline_at`、`remaining_token_budget` → 等待目标执行完成并读取结果 / 超时则 cancel 子执行）。
   - `agent/zenbot_runtime/toolbox.py`：新增 `delegate_to_bot` 工具定义，触发新的 Wire v2 动作或请求帧（或通过同步工具回调桥接平台侧 `DelegationCoordinator`），不破坏既有 `channel.reply` 测试。
   - **Rooms 多 Bot 压测**：新增 `packages/application/src/delegation_rooms.test.ts`，在 `internal_channel`（Rooms）中编排 3 个 Bot（如 `risk-monitor → strategy-eval → version-compare`）并发压测，验证：
     - 正常多跳委托成功聚合；
     - A → B → A 环路 100% 被拦截；
     - 超过 `max_hops=3` 被拦截；
     - 超时与 Token 预算透传生效。

---

## 4. 子系统 3.3：桌面端（`desktop/`）协同与跨端审批同步

### 4.1 架构与数据流

```mermaid
sequenceDiagram
    participant IM as IM 卡片 (飞书/钉钉)
    participant GW as zen bot up (BotGateway + LocalControlPlane)
    participant DB as SQLite (~/.zenagent/bot/bot.db)
    participant RPC as zen rpc (Desktop 后端)
    participant UI as desktop/ (Tauri + React)

    Note over GW,DB: Bot 触发高危工具，挂起 ApprovalRouter Future
    GW->>DB: 写入 ApprovalTicket (state=pending)
    GW->>IM: 发送审批卡片 (msg_id=M1)

    UI->>RPC: bot.approvals.list()
    RPC->>GW: Unix Socket GET /tickets (control.sock)
    GW-->>RPC: pending tickets JSON
    RPC-->>UI: 渲染桌面端待审批徽章与列表

    UI->>RPC: bot.approvals.decide(ticket_id, "allow")
    RPC->>GW: Unix Socket POST /approve
    GW->>DB: 原子 CAS state=approved
    GW->>GW: ApprovalRouter.resolve(request_id, "allow")
    GW->>IM: 更新原卡片 M1 为 "✅ 已由 Desktop 批准" (移除按钮)
    GW-->>RPC: { ok: true, ticket }
    RPC-->>UI: 刷新队列，Bot 继续在沙箱中执行工具
```

### 4.2 `zen rpc` 后端扩展（`zen-agent/zenagent/cli/rpc/`）

新增 `zenagent/cli/rpc/bot_bridge.py` 并在 `zenagent/cli/rpc/server.py` 注册以下只读/审批 RPC 方法（注意 `cli/rpc` 属于 `cli/` 层，允许 import `zenagent.bot`，**严禁反向引入 `app/`**）：

| RPC 方法 | 功能 | 实现要点 |
|---|---|---|
| `bot.status` | 查询本地 `zen bot up` 状态、渠道健康与活跃 Slot | 调 `LocalControlPlaneClient.status()`；socket 不存在时返回 `{ running: false }` 而非报错 |
| `bot.sessions.list` | 列出所有 Bot 会话（含 `bot_id`, `session_key`, `channel_id`, `session_path`, `updated_at`） | 读取 SQLite `BotStore.list_session_routes()` |
| `bot.sessions.read` | **只读观测**指定 Bot Session 的 JSONL 转录 | 直接只读解析 `session_path` JSONL（使用 `TranscriptBuilder` 投影）；绝不获取写锁、绝不写入该 JSONL；UI 显示「Bot 会话（只读观测）」标牌 |
| `bot.approvals.list` | 列出当前待审批票据 | 优先 `LocalControlPlaneClient.list_tickets(state="pending")`，离线回退读 SQLite |
| `bot.approvals.decide` | 桌面端一键审批（`allow` / `always` / `deny`） | 调 `LocalControlPlaneClient.approve(ticket_id, decision=..., actor_id="desktop-user")`；若 `zen bot up` 已停机返回清晰 `gateway_offline` 错误 |

### 4.3 `desktop/` 前端改动（`zen-agent/desktop/src/`）

1. **RPC 客户端层**：在现有 RPC client 封装中增加 `botStatus()`、`botListSessions()`、`botReadSession(sessionKey)`、`botListApprovals()`、`botDecideApproval(ticketId, decision)`。
2. **Bot 会话只读视图**：
   - 在侧边栏会话列表中增加「Bot Sessions」折叠分组（仅当 `bot.sessions.list` 非空时展示，不干扰未使用 Bot 的纯桌面用户）。
   - 点击 Bot 会话后以**只读模式**展示完整转录（输入框置灰并提示「此会话由 Bot Gateway 管理，当前为只读观测模式」），支持 2 秒轮询或事件刷新查看长任务实时进展。
3. **共享审批队列横幅 / 抽屉**：
   - 当 `bot.approvals.list` 返回 `pending` 票据时，在桌面端顶部/审批面板显示待审批角标、工具名、风险等级、参数摘要与「批准 / 本会话允许 / 拒绝」按钮；点击后调用 `bot.approvals.decide` 立即同步到 IM 卡片。

---

## 5. 子系统 3.4：企业级治理补齐（配额、Secret KMS、DLQ 告警）

### 5.1 数据库迁移 `0010_governance_quotas_and_dlq.sql`（`zen-bot`）

在 `/Users/mac/zen-bot/packages/infrastructure/migrations/` 新增 `0010_governance_quotas_and_dlq.sql`（严格多租户复合外键）：

1. **`tenant_usage_daily`**：
   - `(organization_id, project_id, bot_id, usage_date, tokens_in, tokens_out, cost_usd, run_count, updated_at)`，主键 `(organization_id, project_id, bot_id, usage_date)`。
2. **`dead_letter_items`**：
   - `(id, organization_id, project_id, source_type, reference_id, channel_type, error_category, error_message, payload_json, attempt_count, state, alerted_at, resolved_at, created_at)`（`state`: `open | retried | ignored`），支持从 `permanent_error` 投递与多次失败事件自动归档。
3. **`alert_channels`**：
   - `(id, organization_id, name, kind, target_ref, enabled, created_at)`（`kind`: `webhook | dingtalk | feishu | slack`），保存运维告警接收目标（凭据仅存 `secret://` 引用，绝不存明文）。

### 5.2 多租户配额守卫（`QuotaGuard`）

- **Local Mode**：在 `zenagent/bot/gateway.py` 执行前/后对接 `BotSpec.governance.budget`（`max_tokens_per_run`, `max_daily_usd`），在 SQLite 增加轻量 `usage_daily` 累加表；超限时直接拦截并返回标准化配额提示。
- **Hosted Mode**：新增 `packages/application/src/quota.ts`（`QuotaGuard` + `InMemoryQuotaStore` / `PostgresQuotaStore`）：
  - 入站校验：`per_user_rpm` / `per_chat_rpm`；
  - 执行前校验：检查当天 `cost_usd < max_daily_usd`；
  - 执行后记账：根据 `run_end.usage` 累加 `tokens_in` / `tokens_out` / `cost_usd`，超单次 `max_tokens_per_run` 触发中止或告警。

### 5.3 Secret KMS 扩展点

- **Local Mode（`zenagent/bot/secrets.py`）**：抽离 `SecretBackend` Protocol，内置 `EnvBackend`、`FileBackend`、`KeychainBackend`，并新增可扩展的 `KmsSecretBackend`（支持自定义回调或外部 KMS CLI/HTTP 适配器，带短期内存 TTL 缓存与自动脱敏注册）。
- **Hosted Mode（`zen-bot/packages/infrastructure/src/secrets.ts`）**：实现同构 `SecretResolver`（支持 `env:`、`file:` 与可注入 `KmsProvider`，强制校验所有渠道/告警凭据必须为引用格式而非明文）。

### 5.4 死信队列（DLQ）与告警闭环

- **归档**：在 `zen-bot/packages/application/src/delivery.ts`（遇到 `permanent_error` 或超过最大重试次数）自动写入 `dead_letter_items`。
- **告警分发**：新增 `packages/application/src/dlq.ts`（`DlqService` + `dispatchPendingDlqAlerts`），接入 `apps/orchestrator` 周期扫描未告警的 `open` 死信，按 `alert_channels` 推送脱敏摘要并回填 `alerted_at`（防止告警风暴，同一 `(bot_id, error_category)` 5 分钟合并去重）。
- **控制台暴露**：
  - `packages/console-api/` 新增 `GET /api/dlq`、`POST /api/dlq/:id/retry`、`POST /api/dlq/:id/ignore`；
  - `apps/debug-console/` 新增轻量 DLQ 面板（沿用 `Approvals.tsx` / `Channels.tsx` 风格）。

---

## 6. 建议的并行执行切分（可直接分配给多个 Agent）

为保证多 Agent 并行实现零文件冲突，建议按如下 **4 个独立 Workstream** 派发：

| Workstream | 仓库 | 专属文件所有权 | 核心交付与自测命令 |
|---|---|---|---|
| **W1 · Local Triggers & Delegation** | `zen-agent` | `zenagent/bot/triggers.py`, `zenagent/bot/delegation.py`, `zenagent/bot/store.py`（增表）, `zenagent/bot/gateway.py`（接线）, `zenagent/cli/bot_cmd.py`, `tests/bot/test_triggers.py`, `tests/bot/test_delegation.py` | `uv run pytest tests/bot/ tests/test_layering.py`<br>`uv run python scripts/check_shape.py`<br>`uv run ruff check zenagent/bot tests/bot`<br>`uv run mypy zenagent/bot` |
| **W2 · Desktop Handoff & Approval Sync** | `zen-agent` | `zenagent/cli/rpc/bot_bridge.py`, `zenagent/cli/rpc/server.py`, `desktop/src/**`, `tests/bot/test_rpc_bot_bridge.py` | `uv run pytest tests/bot/test_rpc_bot_bridge.py tests/test_layering.py`<br>`cd desktop && pnpm test && pnpm build` |
| **W3 · Hosted Scheduler & Delegation** | `zen-bot` | `packages/contracts/src/triggers.ts`, `packages/application/src/scheduler.ts`, `packages/application/src/delegation.ts`, `apps/orchestrator/**`, `agent/zenbot_runtime/toolbox.py`, 对应 `*.test.ts` & `agent/tests/` | `cd agent && uv run pytest`<br>`pnpm --filter @zen-bot/orchestrator test`<br>`pnpm --filter @zen-bot/application test`（纯单测）<br>`pnpm typecheck` |
| **W4 · Governance (Quota / KMS / DLQ)** | `zen-bot` + `zen-agent` (`secrets.py` 单独) | `zen-bot/packages/infrastructure/migrations/0010_*.sql`, `packages/infrastructure/src/secrets.ts`, `packages/application/src/quota.ts`, `packages/application/src/dlq.ts`, `packages/application/src/delivery.ts`（DLQ 钩子）, `packages/console-api/**`, `apps/debug-console/**` | `pnpm typecheck`<br>`pnpm --filter @zen-bot/console-api test`（纯单测）<br>`pnpm --filter @zen-bot/debug-console test && pnpm --filter @zen-bot/debug-console build` |

> **合并注意**：W1 与 W4 若同时修改 `zen-agent/zenagent/bot/secrets.py` 或 `gateway.py`，请将 `zen-agent` 侧 `KmsSecretBackend` 与 `QuotaGuard` 归入 W1 或待 W1 合入后再合入 W4，保持单文件单写者。

---

## 7. Phase 3 最终验收标准（DoD）

1. **定时与事件触发**：
   - Cron 定时任务按 `zenagent/automations/schedule.py` 日历语义准时触发并投递至目标群；
   - 落入 `quiet_hours` 自动跳过/推迟且写审计；
   - 同一调度槽位重跑被幂等键拦截；
   - 无人值守触发执行写工具时被 `unattended_policy=read_only` 强制拦截（或进入 `ask_approval` 挂起卡片）。
2. **多 Bot 协作**：
   - 主 Bot 通过 `delegate_to_bot` 成功调用专家 Bot 并拿到结构化结果；
   - A → B → A 环路测试被 100% 拦截；
   - 超过 `max_hops`、超时耗尽、Token 预算耗尽均被优雅拒绝且不崩溃；
   - `zen-bot` Rooms 多 Bot 并发压测通过。
3. **桌面端协同与跨端审批**：
   - `desktop/` 可只读观测运行中的 Bot 会话且不产生写锁冲突；
   - IM 触发的高危审批在桌面端队列可见，桌面端点击「批准」后 1 秒内唤醒 `zen bot up` 挂起的工具执行，并同步更新 IM 原卡片状态。
4. **企业级治理**：
   - 超日预算 / 超 RPM 被 `QuotaGuard` 拒绝并留审计记录；
   - KMS 凭据引用不落明文、日志自动脱敏；
   - 投递永久失败自动入 `dead_letter_items`，触发去重告警并在 `debug-console` DLQ 面板可查看、重试或忽略。
5. **双仓质量门禁全绿**：
   - `zen-agent`：`pytest tests/bot/ tests/test_layering.py`、`scripts/check_shape.py`、`ruff`、`mypy` 全绿；
   - `zen-bot`：`pnpm typecheck`、Python Sidecar `uv run pytest`、TS 全量无 PG 纯单测与 `debug-console` 构建全绿（并在有 PG 17 环境下验证 `0001~0010` 全量迁移通过）。
