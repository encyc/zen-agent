# 统一待投递卡片（unified pending card）

日期：2026-12-10
状态：已批准
规模：项目级（RPC 契约 + 控制器 + 桌面 + TUI）

## 意图

运行中的 composer 上方今天有**两张外观不同、能力不同的卡片**，说的是同一件事：
「有一句话，等某个时机送进这一轮」。

| 卡片 | 组件 | 数据来源 | 每行能做什么 |
|---|---|---|---|
| 插话队列 | `PendingDock` 的 `data-lane="steer"` 组 | `status.pending[]`（有 text、有 id） | 立即插话 · 取回 · 清空 |
| 接续 | `ContinuingDock`（独立组件、独立卡片） | `status.continuing`（**只有一个 int**） | **只能清空全部** |

用户的原话：*"这两个卡片应该统一成一个卡片，然后取消 continue 按钮。直接在卡片上做操作。"*
以及：*"统一之后，就是默认回车之后就是接续，然后用户可以选择直接插话。"*

目标：**一张卡、一种行**。每行写明「什么时候送进去」，并且每行都能改主意
（立即发 / 改送达时机 / 取回草稿 / 丢弃）。回车进**接续**道，插话是行上的显式选择。

非目标：

- 不改 `agent/loop.py` 的抽取时机（`get_steering_messages` 在工具轮后、
  `get_followup_messages` 只在"本轮本来要自然停下"时）。
- 不改 `queue` 车道"等下一轮"的语义。
- 不动 goal 车道与 automations。
- 不做"每行独立投递"——引擎仍按车道**合并成一条 user message**
  （[agent.py:395-417](../../../zenagent/agent/agent.py#L395)）。行的身份是 UI 层的，
  这点必须在卡片上诚实（见"诚实的代价"）。

## 现状：三条车道，两条有行，一条只有数字

控制器侧（[chat.py](../../../zenagent/app/chat.py)）：

1. `queue` — `submit()` 忙时 → `queue_follow_up()`（[:361](../../../zenagent/app/chat.py#L361)），行进 `PendingQueue`。
2. `steer` — `steer()`（[:489](../../../zenagent/app/chat.py#L489)）：`_add_pending(text,[],"steer")` + `agent.steer()`，**镜像 + 引擎双写**。
3. `continue` — `follow_up()`（[:371](../../../zenagent/app/chat.py#L371)）：只调 `agent.follow_up()`，**连行都没有**。

引擎侧（[agent.py](../../../zenagent/agent/agent.py)）：`_steering: list[str]`、`_follow_up: list[str]`
（[:130-131](../../../zenagent/agent/agent.py#L130)），两个 drain 各自 `"\n".join(lines)` 成一条消息
（[:395](../../../zenagent/agent/agent.py#L395)、[:409](../../../zenagent/agent/agent.py#L409)）。
`_steering` 有 `drop_steering(index)`（[:210](../../../zenagent/agent/agent.py#L210)）——这就是"能拉回来"的实现基础；
`_follow_up` 只有 `take_follow_up()` **全清**，没有单项删除。

桌面侧（[Docks.tsx](../../../desktop/src/ui/composer/Docks.tsx)）：
`PendingDock`（[:207](../../../desktop/src/ui/composer/Docks.tsx#L207)）按 lane 分两组，每行渲染
`PendingGroup.rowActions`；`ContinuingDock`（[:329](../../../desktop/src/ui/composer/Docks.tsx#L329)）
是另一个 `pendingDock`，只读一个计数。两者 CSS 同源（`pendingGroup`），但结构不同 —— 所以
"长得像、能力不像"。

## 两个必须先摊开的事实

### 事实一：`continuing` 是一个数字，没有文本

`RunStatus.continuing = agent.pending_follow_up`（[chat.py:219](../../../zenagent/app/chat.py#L219)），
即 `len()`。文本留在 `agent._follow_up` 里，不出控制器。**只要它还是个计数，
"在卡片上对某一行做操作"在物理上就不可能**。要让 continue 行可操作，必须把它变成
`PendingQueue` 的行 —— 和 steer 今天做的镜像一模一样。

### 事实二：两条车道的"没送到"处理不对称

`_settle_continuation`（[chat.py:960](../../../zenagent/app/chat.py#L960)）在非 `stop` 结束时
调用 `_demote_steering()`，把没送出的插话降级成可见的 queue 行（"绝不静默滞留"）。
但 follow-up **没有对应的降级**：error/abort 时它留在 agent 上，等下一次任意 turn 的
自然结束才被注入。这正是 steer 曾经修掉的那个问题（[chat.py:824](../../../zenagent/app/chat.py#L824) 的 docstring 写得很清楚）。

统一车道顺手把这个补齐：**continue 行同样在非 `stop` 结束时降级为 queue 行**，
语义上仍然"留给下一轮"，但用户看得见、能改。

## 方案：一条车道枚举，三段送达时机

### 数据模型

```python
# zenagent/app/views.py
PendingLane = Literal["queue", "steer", "continue"]
```

`PendingMessage` 不变（`lane` 已经承载了"什么时候送"）。行上的时机标签由 `lane` 派生：

| lane | 卡片文案 | 引擎时机 |
|---|---|---|
| `continue` | 接续 · 本回合停下后 | `_drain_follow_up`：本轮自然停下时 |
| `steer` | 插话 · 下个步骤边界 | `_drain_steering`：工具轮结束后 |
| `queue` | 排队 · 下一轮 | 下一轮 `submit` |

**不新增字段。** 三轮车道的差别全部写在 `lane` 里，行组件只有一种。

### 控制器

`follow_up()` 改成和 `steer()` 同构（镜像 + 引擎双写）：

```python
def follow_up(self, text: str) -> bool:
    cleaned = text.strip()
    if not cleaned:
        return False
    if not self.runtime.agent.is_streaming:
        self.queue_follow_up(cleaned)   # 今天就是这个降级，保留
        return True
    self._add_pending(cleaned, [], "continue")
    self.runtime.agent.follow_up(cleaned)
    self._notify()
    return True
```

镜像清理：`_on_event`（[:860](../../../zenagent/app/chat.py#L860)）里已经有一段
"`agent.pending_steering == 0` → `remove_lane("steer")`"，给它再加一条同形的
`pending_follow_up == 0` → `remove_lane("continue")`。**抽成一个循环**吃三个车道，
避免第三份复制粘贴。

三个计数改成从队列派生，让**卡片和数字永远一致**（今天 `steering` 取 agent、
`pending[]` 取镜像，两者可以短暂背离）：

```python
follow_ups=self._pending_queue.count("queue"),
steering=self._pending_queue.count("steer"),
continuing=self._pending_queue.count("continue"),
```

> 这一条对 TUI 状态段是行为变化（`zenagent/cli/tui/status/segments.py:173-178`）：
> 数字从"引擎里有什么"变成"卡上有什么"。两者在镜像保持同步后相等，
> 但口径统一到"用户在卡上看到的"更不容易撒谎。

新增两个能力（都落在 `PendingQueue` 上，`chat.py` 在架构白名单里只能缩不能涨）：

```python
# zenagent/app/pending.py
def continue_ordinal(self, pending_id: int) -> int | None   # 对应 steer_ordinal
```
```python
# zenagent/agent/agent.py
def drop_follow_up(self, index: int) -> bool                # 对应 drop_steering
```

`dequeue_pending()`（[:433](../../../zenagent/app/chat.py#L433)）今天已经"任意 lane 按 id 取回"，
只需把 `steer_ordinal` 的调用改成"按 lane 取 ordinal"再派发到对应的引擎删除。

`interrupt_pending()`（[:546](../../../zenagent/app/chat.py#L546)）本来就跨 lane 工作
（`dequeue_pending` → `interrupt_with`），**无需改动**。

### 镜像的清理必须在每一条逃逸路径上

这是本次改动最容易留下幽灵行的地方。今天 steer 的镜像只在三处被清：

| 位置 | 触发 | 不改会怎样 |
|---|---|---|
| [chat.py:889-894](../../../zenagent/app/chat.py#L889) `_on_event` | `agent.pending_steering == 0` | — |
| [chat.py:399-410](../../../zenagent/app/chat.py#L399) `clear_pending` | 用户清空 | — |
| [chat.py:824](../../../zenagent/app/chat.py#L824) `_demote_steering` | 非 `stop` 结束 | — |

continue 车道加入后，**以下每一条都必须同步删镜像**，否则卡片会显示一条引擎已经吃掉的
文本（用户点"取回"会拿到一份已经发给模型的残影）：

1. `_on_event` 的"空了就清"——把 `pending_steering == 0` 那条改成循环吃三个 lane。
2. `clear_pending()`——今天 `take_follow_up()` 已经清了引擎；镜像靠
   `_pending_queue.clear()`（[:406](../../../zenagent/app/chat.py#L406)）一起清，天然覆盖。**但要在测试里钉住**。
3. `clear_continuations()`——[:392](../../../zenagent/app/chat.py#L392) **今天只清引擎，不碰镜像**。
   加了 continue 行之后它必须改成 `remove_lane("continue")`，否则 TUI 的 ctrl+x 之后
   卡片上还挂着一行。这是本次改动**引入的新 bug 源**，不改就是回归。
4. 新增的 `pending_drop(id)`——删镜像 + `drop_follow_up(ordinal)` / `drop_steering(ordinal)`。
5. `_demote_steering()` 的对应物：continue 行在非 `stop` 结束时降级为 queue 行
   （见下文），`remove_lane("continue")` + 重新 `add(..., "queue")`。

> **裁定（builder 自由裁量）：降级但不自动重发。** 和今天 steer 的
> `_demote_steering`（[chat.py:824](../../../zenagent/app/chat.py#L824)）完全对齐：
> `take_follow_up()` 把引擎副本取走后，这条文本就只活在 queue 行里，等下一轮
> 由用户决定发不发。不选"降级 + 保留引擎副本"是因为它会造成"一次 abort 之后
> 下一轮意外多跑一段话"——那是比滞留更坏的错误方向。这条与 steer 同规则，
> 用户学一次就够。

### 促销（改送达时机）

`promote(pending_id)`（[:504](../../../zenagent/app/chat.py#L504)）今天写死 queue→steer。
加一个目标参数，默认 `"steer"` 保兼容：

- `queue → steer`：今天的行为
- `queue → continue`：移出 queue 行、加 continue 行、`agent.follow_up()`
- `continue → steer`：移出 continue 行（`drop_follow_up`）、加 steer 行、`agent.steer()`

带图片的行两条都拒绝（steer/continue 通道都是纯文本）——沿用今天的
`"blocked_images"` 返回值。

### 单行删除

今天没有"删掉但不要拿回草稿"的操作；`dequeue` 一定会 `_attachments.prepend` +
前端塞回 draft。卡片上需要区分「取回」和「丢弃」，所以加一个 session op：

```
{"type":"session","op":"pending_drop","pending_id":N} -> {"dropped": true}
```

实现是新分支，而 `SessionOps._session_op` 已登记 cx 73 的预算
（`docs/architecture/budget.json`）。**实测今天是 cx 71 / 170 行**，只剩 2 cx 余量。

结论：`pending_drop` 的分支本身必须薄到 **+1 或 +2 cx**，做不到就不加 op，
改用已有的 `dequeue` + 一次"丢弃"标志——但那样 `dequeue` 的入参要变，同样动预算。

**我的裁定（builder 自由裁量项，写在这里免得再问）：**
新增 `pending_drop` 分支，逻辑全部落到模块级 helper
`def pending_drop(chat, request) -> dict`（和今天 `session_list_frame` 等
模块级 helper 同风格，见 [ops_session.py:30](../../../zenagent/cli/rpc/ops_session.py#L30)）。
分发函数里只留：
```python
if op == "pending_drop":
    return _pending_drop(self.chat, request)
```
+1 cx。若实测仍超 73，用同一次改动把别的分支抽出去把预算压回来，
不改预算数值（预算只许降）。

### RPC

- `zenagent/cli/rpc/protocol/_views.py:202`：`one_of("queue","steer","continue")`
- `_views.py:338` 附近：op 表加 `pending_drop`
- `dequeue` / `promote` 的入参出参不变（`promote` 加可选 `to`）
- 重新生成 `desktop/src/rpc/wire.gen.ts`（`scripts/gen_rpc_ts.py`），
  `lane: 'queue' | 'steer' | 'continue'`（今天 [wire.gen.ts:237](../../../desktop/src/rpc/wire.gen.ts#L237)）
- `PROTOCOL_VERSION` 4 → 5：这是**破坏性**的 lane 枚举扩展，旧客户端不认识
  `continue` 行。

  **我的裁定：抬到 5。** 理由：旧客户端拿到 `lane: "continue"` 会在
  `PendingLane` 的 `one_of` 校验里被拒（`_check_table` 与运行时校验），
  但**桌面端不做运行时 lane 校验**——它会把它当一个不认识的字符串渲染成一朵空白行
  （`PendingGroup` 的 `lane` 是 `string`，见 [Docks.tsx:284](../../../desktop/src/ui/composer/Docks.tsx#L284)），
  静默画错。抬版本让握手明确失败，走诊断卡
  （[docs/architecture.md:73](../../architecture.md#L73)），这比静默画错好。
  于是 `tests/test_rpc_contract.py::test_protocol_version_pinned_both_sides`
  的断言也要一起改（4→5），并同步 `docs/guide/rpc-sdk.md:24`
  （那份文档里还写着 `PROTOCOL_VERSION = 3`，已经过时，顺手修）。

### 桌面

`Docks.tsx`：删除 `ContinuingDock`；`PendingDock` 变成**一张卡**：

```
┌─────────────────────────────────────────────────────────┐
│ 待投递 · 3                                    清空全部   │
│ 1. [接续·停下后] 顺便把测试补上     升为插话  取回  丢弃  │
│ 2. [插话·下步]   停，先看日志       改接续   取回  丢弃  │
│ 3. [排队·下一轮] 然后补文档          升为插话  取回  丢弃  │
└─────────────────────────────────────────────────────────┘
```

- 一个 `data-pending-card` 容器，**不再有 `data-continuing-dock`**；保留
  `data-lane` 作为行的属性（e2e 靠它定位），不再是组的属性。
- 行组件 `PendingRow` 一个：`[时机标签] 文本 …动作`。时机标签复用现有键
  `composer.continuing` / `composer.steering` / `composer.queue`。
- 动作按行可得的集合渲染（`queue` 行才有"取回图片"的限制，见下）。
- 组的"清空全部"今天调 `clearPending()` **清所有车道**——这是既有的 UX 谎话。
  改成按行的"丢弃"后，顶部只保留一个"清空全部"并且真的清全部（文案不变），
  或者去掉它。倾向**保留并如实清全部**。

`state/pending.ts`：`canPromotePending(item, running)` 泛化成
`canPromoteTo(item, lane, running)`；`queuedNewestFirst` 保留（`dequeue` 不带 id 的旧路径）。

`turnSlice.ts` / `InputBar.tsx`：

- `doSubmit()` 忙时 → `followUp(text)`（**今天走 `steer`**，这是本次的语义反转）
- `doFollowUp()` 改名为 `doSteer()`，绑 **⌘/Ctrl+Enter**，调 `steer(text)`
- 删除 `ComposerPlate` 的 `secondary`（`InputBar.tsx:345` 那一整块）——即"取消 continue 按钮"
- `composer.placeholder.busy` 文案改为
  「运行中 — Enter 接续 · ⌘/Ctrl+Enter 插话 · Esc 中断」

> 注意 `isSubmitKey`（[ComposerPlate.tsx:94](../../../desktop/src/ui/composer/ComposerPlate.tsx#L94)）：
> `enterToSend=false` 时 Enter 是换行。忙时分支必须先于它判定，且
> `⌘/Ctrl+Enter` 在两个设置下都必须是"插话"，不能退化成发送。
>
> 另一个反转的连带：`enterToSend=false` 的用户今天忙时按 ⌘Enter 得到接续，
> 改后得到插话。这是刻意的（接续才是默认道），但必须在 CHANGELOG 里点名。

### i18n

`messages.ts` 已经被目录尺子钉死在 **821 条**（`docs/architecture/budget.json` 的
`catalogs`，`CATALOG_CAP=800` 实测 821 已超并在白名单）。**新增必须被删除抵消**：

- 删：`composer.continue`、`composer.continueHint`（按钮没了）— −2
- 加：`pending.drop`（丢弃）、`queue.promoteContinue`（改为接续）— +2
- 复用：`composer.continuing` / `composer.steering` / `composer.queue` 作时机标签
- 改文案（不计增删）：`composer.placeholder.busy`

净变化 0。若最终超 821，`scripts/check_shape.py` 红，必须先减。

TUI 侧（`zenagent/i18n/{zh,en}.py`）：`tui.queue.title.*` 加 `continue` 一项，
`pending_band.py` 的 `for lane in ("queue","steer")` 加第三项。

### TUI

`pending_band.py`：第三组；今天只有 queue 行可点（点击 → promote），
保持不变（continue 行的点击促销是新功能，可选，不进本次范围）。
`app_parts/queue.py` 的 `action_follow_up`（ctrl+q）保留，语义与桌面的回车一致。

## 双计问题：`clear_pending()` 的返回值会翻倍

这是 builder 检查抓到的最硬的一处，必须在计划里明确。

今天的 `clear_pending()`（[chat.py:399](../../../zenagent/app/chat.py#L399)）：

```python
cleared = self._pending_queue.clear()          # queue 行 + steer 镜像行
cleared += len(self.runtime.agent.take_steering())   # steer 引擎副本（与镜像重复！）
cleared += len(self.runtime.agent.take_follow_up())  # continue 引擎副本（今天无镜像，所以不重复）
```

**steer 今天就已经双计了**（镜像里有行，引擎里也有文本），只是没有测试钉住它，
所以没人发现。`tests/test_app_chat.py:1322` 断言 `clear_pending() == 2`，而那条
用例只有 1 条 follow_up + 1 条 queue（没有 steer），所以正好避开。

镜像化 continue 之后，同一个 bug 会在 continue 车道上重复出现，并且这次有
`tests/test_app_pending.py` 盯着。**必须一起修**：

```python
def clear_pending(self) -> int:
    cleared = self._pending_queue.clear()        # 行数即真相
    self.runtime.agent.take_steering()           # 引擎副本，只为清干净，不计数
    self.runtime.agent.take_follow_up()
    ...
```

返回值的语义变为"**卡上清掉了几行**"，与 TUI 的 ctrl+x 提示和 RPC 的
`{"cleared": N}` 一致。`test_app_chat.py:1322` 的断言从 `== 2` 保持不变
（1 continue 行 + 1 queue 行），`test_app_pending.py` 里若有依赖旧双计的断言要改。

这条是**修既有 bug**，不是本次需求引入的，但躲不开——镜像化会让它在更多用例里暴露。

## 测试

必须跟着改的既有测试（不是新增，是**必须**改，否则它们钉的是旧行为）：

| 文件 | 为什么 |
|---|---|
| `desktop/e2e/followup.spec.ts` | 整篇钉的是"回车 = 插话 / ⌘Enter = 接续 / 有接续按钮" |
| `desktop/e2e/composer.spec.ts:650` | `升为插话` 的组 → 行定位要改 |
| `desktop/tests/chatStore.test.ts`、`wireTypeParity.test.ts` | lane 枚举与行类型 |
| `tests/test_app_pending.py:603-606` | 钉死 `agent.pending_follow_up` 计数，镜像化后必须断言行也一起消失 |
| `tests/test_rpc_v2.py:2467` | `clear_continuations` 归零的断言——且**今天没断言镜像被清**，正好补上 |
| `tests/test_rpc_contract.py::test_protocol_version_pinned_both_sides` | 4 → 5 |
| `tests/test_tui_status_band.py`、`test_tui_layout.py:136` | 状态段与 band 行数；`test_tui_layout.py` 直接断言 `status.continuing == 1`，口径从 agent 改队列后仍为 1，但**要有 continue 行的存在性断言** |
| `tests/test_agent_class.py:299-356` | `pending_follow_up` 计数的引擎侧断言——加 `drop_follow_up` 后补对称用例（对应 `drop_steering` 的用例） |
| `tests/test_app_chat.py:1280-1330` | `test_follow_up_extends_the_running_turn` 断言 `follow_ups == 0`（"下一轮队列是另一条道"）——镜像化后这条仍然成立（continue 不是 queue），但**要加 `status.pending` 里有 continue 行**的断言；`test_clear_pending_drops_undelivered_follow_ups` 断言 `clear_pending() == 2`，加了镜像后计数**会变成 3**（引擎 tracks 两个 + 镜像三个 lane 各一），必须重新算 |
| `tests/test_tui_controls.py:564-574` | ctrl+q 之后 `status.continuing == 1`；`clear_continuations` 清镜像后要断言行也没了 |

新增的最小覆盖：

1. 回车忙时 → 出现 `continue` 行，含文本；引擎收到 `agent.follow_up`。
2. continue 行「取回」→ draft 有文本、行消失、`drop_follow_up` 被调用（引擎侧同步删除）。
3. continue 行「丢弃」→ 行消失、draft 不变。
4. `queue → continue` 促销；`continue → steer` 促销。
5. 非 `stop` 结束（abort/error）时 continue 行降级为 queue 行，**文本不丢**。
6. 三种 lane 的计数与 `pending[]` 长度一致。

## 诚实的代价
1. **行是 UI 层的，合并是真发生的。** 用户堆 3 行 continue，模型看到的是
   `"a\nb\nc"` **一条** user turn。卡片上的 1/2/3 是"你会被按顺序合并进去"，
   不是三个独立投递。这一条今天的 steer 已经是这样，文字说明里应当交代，
   否则"取回第 2 行"看起来像能只撤回那一条 —— 它确实能（引擎按 ordinal 删），
   但用户对"合并"的预期需要被管理。
2. **进展到哪一步是不可知的。** drain 发生的那一刻镜像才被清；在那之前
   "下个步骤边界"可能是 200ms 后，也可能是 3 分钟。卡片给不出倒计时。
3. **`queue → continue` 与 `queue → steer` 都要求 `agent.is_streaming`**，
   压缩中（`_running` 为真但无 run）会返回 `not_running`。今天的行为，
   统一后由行上的动作按 `status.running` 灰掉。

## 保留的、不动的

- `clear_continuations` 这个 op **保留**（TUI 用它），但桌面卡片不再调它。
  `RunStatus.continuing` 字段保留（TUI 状态段读它），只是改由队列派生。
- `composer.continuing` 这个 i18n 键保留（改作行时机标签）。

## 实施顺序（给写计划的人）

后端先行，前端跟随，每一步都绿着交付：

1. 引擎：`drop_follow_up` + ordinal 对称；单测。
2. `views.py` / `pending.py`：lane 枚举 + `continue_ordinal`；单测。
3. 控制器：`follow_up` 镜像化、`_on_event` 三车道统一清理、
   `clear_pending` 去双计、`clear_continuations` 清镜像、
   `_settle_continuation` 降级 continue、`promote(to=)`、计数派生；单测。
4. RPC：`_views.py`、`pending_drop` op、regen `wire.gen.ts`、版本 4→5；契约测试。
5. 桌面：`Docks.tsx` 合卡、`pending.ts` 助手、`InputBar` 键位反转 + 删按钮、
   i18n 净零；单测 + e2e 改写。
6. TUI：band 第三组、状态段；测试。
7. 文档：`docs/guide/tui.md`、`docs/guide/rpc-sdk.md`（顺带修它写着 3 的过时版本号）、
   CHANGELOG 点明键位反转。
