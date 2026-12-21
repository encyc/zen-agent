# Bot（`zen bot`）

同一个 agent 离开终端：每个 bot 一份 `bot.yaml`，本地网关（`zen bot up`）把它接到飞书、
钉钉或一个内置的 mock 渠道上，按声明好的策略跑轮次——无人值守时默认只读，需要的东西
开成审批票据。

Bot 是可选的：`pip install 'zenagent-py[bot]'`。内核不装它照常跑。

## 1. 一个 bot 是什么

| 概念 | 在哪 |
| --- | --- |
| **BotSpec**：一个 bot 的全部声明——模型、系统提示词、能力、工作区、渠道、交互、触发器、治理 | `bot.yaml`（`docs` 外不用写代码） |
| **Gateway**：进程内把所有 bot 的会话托起来的东西 | `zen bot up`；桌面端由 `InProcessBotHost` 挂在 RPC 宿主里 |
| **渠道 adapter**：把平台差异挡在信封之外，一个平台一个实现 | `zenagent/bot/channels/`：`feishu`、`dingtalk`、`mock` |
| **信封**：进入模型上下文的群消息一律包成清洗过的发言人信封 | `zenagent/bot/protocol.py` |
| **票据**：需要人确认的调用记成一张可持久化的审批票 | `zenagent/bot/approvals.py`、`zen bot approve` |

## 2. 五分钟：一个 mock bot

```
zen bot init --id my-bot --channel mock     # 生成 .zenagent/bots/my-bot.yaml
zen bot test                                # 离线跑一轮：不联网、不需要 key
zen bot up                                  # 在另一个终端：起本地网关
zen bot status                              # 网关健康、slot、待审批
```

`zen bot test` 用自己的 `MockChannelAdapter` 把一整轮走完（含 429 模拟与可选审批），
所以没有 key、没有飞书应用也能先看接线对不对。

## 3. `bot.yaml` 的字段

`zen bot init` 生成的模板就是可用起点。字段与默认值（`zenagent/bot/spec.py`）：

| 段 | 字段 | 默认 | 说明 |
| --- | --- | --- | --- |
| `metadata` | `id` / `name` / `tenant_id` / `project_id` / `version` / `enabled` | `my-bot` / 同名 / `default` / `default` / `0.1.0` / `true` | `id` 决定文件名与路由 |
| `runtime` | `model` | `null` | **必须显式选模型**：没选时 bot 报「尚未选择模型」，不会拿目录里第一个顶上 |
| | `system_prompt` / `thinking` / `max_turns` / `turn_timeout_sec` | `null` / `null` / `16` / `180` | |
| | `coding_scaffolding` | `false` | bot 默认不挂编码脚手架 |
| | `fallback_models` | `()` | 已声明，目前没有消费者 |
| `capabilities` | `profile_kind` / `read_only` | `bot` / `true` | `read_only: true` 是无人值守的默认边界 |
| | `tools_allow` / `tools_deny` | `null` / `()` | 白名单优先于黑名单 |
| | `skills` / `mcp` / `plugins` / `context_files` / `templates` | 全关（`context_files` 开） | 缺组件时 fail-closed，不静默降级 |
| `workspace` | `mode` | `per_project` | `shared` / `per_project` / `per_channel` / `ephemeral` |
| | `sandbox.enabled` / `allow_network` | `true` / `false` | |
| `channels[]` | `id` / `type` / `transport` / `credentials_ref` | —— | `type`：`feishu`、`dingtalk`、`mock` |
| | `routing.dm_policy` / `group_policy` / `session_scope` | `allowlist` / `mention_only` / `thread` | 群消息默认只在 @ 时进入 |
| `interaction.streaming` | `mode` / `throttle_ms` / `min_delta_chars` | `card_patch` / `500` / `24` | `card_patch` 改卡片；还有 `edit_message` / `chunked` / `final_only` |
| `interaction.concurrency` | `per_session` / `max_queue_depth` | `queue` / `5` | 同一会话里下一轮排队，不并发 |
| `interaction.approval` | `mode` / `timeout_sec` / `approver_roles` / `approver_users` | `ask` / `600` / `admin,oncall` / `()` | `plan` / `ask` / `auto` |
| `triggers[]` | `id` / `type` / `schedule` / `timezone` / `prompt` / `deliver_to` / `unattended_policy` | `cron` / `UTC` / `skip` / `read_only` | 定时把提示词包成合成信封走同一条轮次管线；`webhook` / `event` 只有入队接缝，仓库内没有传输实现 |
| `governance` | `acl.allowed_users` / `allowed_chats` | `()` | 空 = 不额外限制 |
| | `rate_limit.per_user_rpm` / `per_chat_rpm` | `15` / `40` | |
| | `budget.max_tokens_per_run` / `max_daily_usd` | `64000` / `20.0` | 每轮 token 与每日美元；委派预算是事后扣减，不是原子预占 |
| | `delegation.max_hops` | `3` | bot 调 bot 的上限 |

## 4. 凭据：只写引用，不写明文

`credentials_ref` 接受三种形式（`zenagent/bot/secrets.py`）：

```
env:FEISHU_BOT_CREDENTIALS      # 环境变量（JSON 字符串）
file:/path/to/key               # 文件
secret://feishu/ops-bot         # 密钥后端
```

别的形式直接报错，不会退回默认值。解密只在适配器那一侧发生，日志与 `zen bot status`
里只出现引用名。

## 5. 无人值守的三道闸

1. **权限**：`capabilities.read_only: true` 时，写工具被硬拒绝——不是等确认，是当场拒绝。
2. **审批**：`interaction.approval.mode: ask`（默认）把需要确认的调用开成票据，超时
   `timeout_sec` 后按最保守方案继续。人在时用 `zen bot approve <ticket> --decision allow`
   或桌面端 Bot 页的待审批列表回答。`mode: auto` 也不会绕过 `read_only`。
3. **配额**：`governance.rate_limit` 与 `governance.budget` 在入口拦截，超限的直接拒绝。

## 6. 触发器

```
zen bot triggers list                      # 每个触发器的状态与上次结果
zen bot triggers run <trigger_id>          # 立即触发一次（操作员自查）
```

`cron` 的调度用 `TriggerSpec.timezone` 的时区算；跨夏令时跳过的时刻不补。同一 `(bot_id,
trigger_id)` 作用域内的并发由 `concurrency` 决定（`skip` / `queue` / `replace`）。
`failed:` / `skipped:` 的结果不会被记成 completed。

## 7. 控制面与桌面端

网关起一个 Unix socket 控制面（默认 `~/.zenagent/bot/`）：

```
zen bot status [--json]
zen bot logs [--trace <id>] [--bot <id>] [--limit 50] [--db <path>] [--json]
zen bot approve <ticket> --decision allow|always|deny [--actor local-cli]
```

桌面端把同一套能力做成「Bot」目的地页：待审批、# 协作大厅、团队成员。桌面端与终端共用
同一个 `~/.zenagent/bot/gateway.db`（SQLite WAL）。

## 8. 边界（照实写）

- 网关是**同一个进程**里的 asyncio：`zen bot up` 时终端关了就停；桌面端由
  `InProcessBotHost` 挂在 RPC 宿主里，窗口关了同样停。
- 托管形态（独立常驻服务 `zen-bot`）不在本仓库。
- `webhook` / `event` 触发器只有入队接缝，没有 HTTP/事件传输实现。
- `runtime.fallback_models` 已声明但全仓没有消费者。
- 委派预算是事后扣减：多个子轮同时花时可能超一次预算才被扣到。

## 源码对照

| 主题 | 文件 | 符号 |
| --- | --- | --- |
| 声明与校验 | `zenagent/bot/spec.py` | `BotSpec`、`load_bot_spec`、`load_bot_specs_from_dir`、`resolve_default_bots_dir` |
| 网关与会话槽 | `zenagent/bot/gateway.py`、`zenagent/bot/router.py` | `BotGateway`、`BotSlot`、`build_session_key` |
| 渠道 | `zenagent/bot/protocol.py`、`zenagent/bot/channels/base.py` | `ChannelAdapter`、`InboundEnvelope`、`create_channel_adapter` |
| 流式与卡片 | `zenagent/bot/streaming.py` | `AdaptiveThrottler`、`RichCardIR` |
| 审批 | `zenagent/bot/approvals.py`、`zenagent/bot/store.py` | `ApprovalService`、`ApprovalTicket`、`BotStore` |
| 触发器 | `zenagent/bot/triggers.py` | `TriggerScheduler` |
| 委派与配额 | `zenagent/bot/delegation.py`、`zenagent/bot/quota.py`、`zenagent/bot/secrets.py` | `DelegationGuard`、`QuotaGuard`、`SecretResolver` |
| 桌面端托管 | `zenagent/cli/rpc/bot_host.py`、`zenagent/cli/rpc/bot_bridge.py` | `InProcessBotHost`、`bot_dispatch` |
| CLI | `zenagent/cli/bot_cmd.py` | `build_parser`、`main`、`render_bot_template` |

延伸阅读：[累计三层 Harness](../internals/three-layer-harness.md)（Bot 层为什么这样长出来）·
[架构总览](../architecture.md)
