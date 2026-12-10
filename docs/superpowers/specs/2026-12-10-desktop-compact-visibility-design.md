# 桌面 `/compact` 可见性（desktop compact visibility）

日期：2026-12-10
状态：已批准

## 意图

在 desktop 里敲 `/compact` 之后，今天**什么都看不到**：输入框空了，对话栏没有
任何 compact 记录，不知道后台有没有在跑、不知道进度，切走再切回来像什么都没发生。
用户在 desktop 里从未成功用上过一次 compact。

目标：敲完 `/compact` 能看到它在跑、看到它跑完、看到它为什么没跑。

非目标：

- 不改自动压缩阈值（`limits.compact_threshold` 仍是 0.85）。
- 不改摘要算法、切尾策略（`manual_keep_recent` / `_choose_cut` 不动）。
- 不碰 `session op=compact`（桌面从不发它；`wire.gen.ts` 里只有类型）。
- 不给 session 行菜单加回 compact 入口（[SidebarCoding.tsx:419](../../desktop/src/ui/SidebarCoding.tsx) 明确把它留在 composer）。

## 现状：链路是通的，反馈是断的

链路（已逐段验证）：

1. [turnSlice.ts:55](../../desktop/src/state/turnSlice.ts) `/` 开头 → `runCommand`；[:59](../../desktop/src/state/turnSlice.ts) 清 draft；
2. [:176](../../desktop/src/state/turnSlice.ts) `sendForView` 打 `session` 标签（[viewSwitch.ts:112](../../desktop/src/state/viewSwitch.ts)），`client.send` 补 `project` + `id`；
3. host：`command` 是 session-addressed（[host.py:63](../../zenagent/cli/rpc/host.py)），路由到持有该 session 的 slot；
4. slot：`compact` ∈ `SLOW_COMMANDS`（[ops_slow.py:23](../../zenagent/cli/rpc/ops_slow.py)），起 task，不阻塞读循环；
5. [commands.py:267](../../zenagent/app/commands.py) → `chat.compact_now()` → [compaction_chat.py](../../zenagent/app/compaction_chat.py) → [compact.py:310](../../zenagent/app/compact.py) 写边界 + 摘要 + tail；
6. 回程 `{type:'result', ok:true, message, reset_transcript:true}`（[ops_config.py:347](../../zenagent/cli/rpc/ops_config.py)）。

断点在第 6 步之后，见下。

## 三个缺陷

### 缺陷一：命令卡片在同一个函数里被自己擦掉

`runCommand` 的顺序：

1. [:195](../../desktop/src/state/turnSlice.ts) `pushCommand('compact','',message)` —— 卡片进 `nodes`；
2. [:224](../../desktop/src/state/turnSlice.ts) `reset_transcript === true` → `refreshSessions` + `refreshTranscript`；
3. [transcriptSlice.ts:163](../../desktop/src/state/transcriptSlice.ts) → `loadSnapshot`；
4. [chatStore.ts:487](../../desktop/src/state/chatStore.ts) `const nodes = buildNodes(result.transcript, cards)` —— **从服务端 transcript 整体重建 `nodes`**，客户端节点不在里面，卡片没了。

卡片只活两个 await 的时间。**这不只影响 `/compact`**：`reset_transcript: true` 的命令全都这样（`/new`、`/fork`、`/resume`、`/retry`、`/handoff`、`/import`）。

附带问题：卡片是在 `stayed` 判断**之前**推的。压缩跑 40 秒，期间用户切走，卡片会落到别的会话里。

### 缺陷二：后端拒绝时，理由正好是被擦掉的那张卡片

[commands.py:267](../../zenagent/app/commands.py) 三条返回路径里，**只有第三条带
`reset_transcript=True`**：

| 路径 | 消息 | reset_transcript | 卡片 |
|---|---|---|---|
| 正忙 | "agent 正在工作时不能压缩" | ✗ | 留得住 |
| `ValueError`/`RuntimeError` | "压缩失败：…" | ✗ | 留得住 |
| `compact_now()` 正常返回 | 成功文案 或 "没有可压缩的内容" | ✓ | **被擦** |

用户什么都没看到 ⟹ 走第三条 ⟹ `compact_now()` 返回了 `None`（成功的话会留下
divider，这条渲染链是通的：[views.py:227](../../zenagent/app/views.py) →
[chatStore.ts:360](../../desktop/src/state/chatStore.ts) →
[AuxRows.tsx:19](../../desktop/src/ui/chat/AuxRows.tsx)）。

旁证：用量账本 `source=compact` 至今只有 1 条（2026-12-09 20:46，成功）；112 个
session 文件只有 3 个带 compaction 记录。**尝试一次都没进到摘要调用。**

而 `compact_now` 返回 `None` 有三种互不相同的原因（[compaction_chat.py](../../zenagent/app/compaction_chat.py)），
全被折叠成同一句"没有可压缩的内容"——这句话在流式/正忙时是错的：

- `chat._running` / `chat._compacting`（`commands.py` 的 `busy` 守卫只看
  `_task`/`_compacting`，**不看 `_running`**，两边判断不一致）；
- `runtime.agent.is_streaming`；
- `runtime.agent.messages` 为空。

### 缺陷三：43 秒里没有任何进度

后端压缩期间把 `status.running` 置 true（[chat.py:204](../../zenagent/app/chat.py)），
桌面只把它变成 composer 的"停止"按钮，看着像模型在回答。`status` 线上**没有
`compacting` 字段**（[protocol/_chat.py:454](../../zenagent/cli/rpc/protocol/_chat.py)），
桌面无法区分"在压缩"和"在跑回合"。

中途自动压缩同样完全不可见：`context_compacted` 事件在 wire 类型里声明了
（[types-events.ts:63](../../desktop/src/rpc/types-events.ts)），但 `desktop/src`
里没有任何处理点。

## 方案

### 决策一：卡片挪到刷新之后（不是让 `loadSnapshot` 保留客户端节点）

| 方案 | 做法 | 为什么不选 |
|---|---|---|
| A 挪动 | `pushCommand` 移到 `reset_transcript` 刷新块之后，并用 `stayed` 门控 | **选它** |
| B 保留 | `loadSnapshot` 保留 command/usage/retry/failure 节点 | `loadSnapshot` 同时被"换会话/换项目"用来整体重画，保留会让上一个会话的卡片复活，得再加"同会话重验"参数 |

A 的代价：刷新期间（两次往返）卡片还不在。但 `loadSnapshot` 是整体替换语义，
A 只需要保证**推的顺序在替换之后**，不需要给一个到处被调用的函数加分支。

### 决策二：`compacting` 上线（不是桌面本地乐观标记）

| 方案 | 做法 | 为什么不选 |
|---|---|---|
| A 后端字段 | `RunStatus.compacting` + `_status_result` + 协议 OpSpec + 重新生成 `wire.gen.ts`，桌面据此在 composer 显示"正在压缩上下文" | **选它** |
| B 本地标记 | `runCommand` 发命令时置位、收帧清掉 | 只覆盖手动 `/compact`，与后端真实状态可能不同步，自动压缩仍然不可见 |

要动：[views.py:268](../../zenagent/app/views.py) `RunStatus`、
[server.py:622](../../zenagent/cli/rpc/server.py) `_status_result`、
[protocol/_chat.py:454](../../zenagent/cli/rpc/protocol/_chat.py) `status` OpSpec，
然后跑 `scripts/gen_rpc_ts.py` 重新生成 `desktop/src/rpc/wire.gen.ts`
（`wireTypeParity.test.ts` 与 `gen_rpc_ts.py --check` 会卡住不同步）。

### 决策三：只把拒绝原因说清楚，不做猜测性修复

`compact_now` 的三种 `None` 各自给准确文案；`commands.py` 的守卫与 `compact_now`
的判断对齐（`busy` 要覆盖 `_running`）。**不猜**后端到底为什么拒绝——修完决策一
之后，下一次 `/compact` 会把真实原因显示在对话栏里；如果是我没预料的分支，拿真实
原因回来再修。

## 落地清单

| 文件 | 改动 |
|---|---|
| `desktop/src/state/turnSlice.ts` | `pushCommand` 移到刷新之后，`stayed` 提前算并门控 |
| `zenagent/app/compaction_chat.py` | 三种 `None` 各返回准确文案（不再是 `None`） |
| `zenagent/app/commands.py` | 守卫与 `compact_now` 判断对齐；文案分支相应调整 |
| `zenagent/app/views.py` | `RunStatus.compacting` |
| `zenagent/app/chat.py` | `status` 填 `compacting` |
| `zenagent/cli/rpc/server.py` | `_status_result` 带 `compacting` |
| `zenagent/cli/rpc/protocol/_chat.py` | `status` OpSpec 加字段 |
| `desktop/src/rpc/wire.gen.ts` | `scripts/gen_rpc_ts.py` 重新生成 |
| `desktop/src/ui/composer/*` | 压缩中状态 |
| `zenagent/i18n/{zh,en}.py` | 新文案 |

## 留给实现者的判断

- "正在压缩上下文"的具体呈现（composer 占位符 / 独立状态条 / stop 按钮文案），实现时按现有 composer 状态机定。
- 三种拒绝文案的措辞（zh/en 各一句）。
- 是否顺带给自动压缩（`_maybe_auto_compact` / `compact_in_run`）也发一条可见通知——本设计只保证 `status.compacting` 覆盖它，不新增事件通道。

## 风险

- **卡片挪位影响其它 `reset_transcript` 命令**：`/new`、`/fork` 等的卡片位置会从"刷新前"变成"刷新后"。这正是修复目标，但需要在测试里覆盖到不止 `/compact`。
- **`compacting` 是线上协议变更**：`wire.gen.ts` 不同步会被 `wireTypeParity.test.ts` 和 `gen_rpc_ts.py --check` 挡住；字段必须 optional，旧客户端忽略它。
- **拒绝文案分支可能暴露新的未知原因**：如果修完决策一之后真实原因不在三种之内，本轮不猜，回报后另开一轮。
- **`busy` 守卫扩到 `_running` 可能改变 `/compact` 在正忙时的行为**（从"没有可压缩的内容"变成"agent 正在工作时不能压缩"）——这是修正，不是回归，但要确认 TUI/REPL 侧同一份 `commands.py` 的行为一起变。
