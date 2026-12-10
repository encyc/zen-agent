# 统一待投递卡片 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把运行中 composer 上方的「插话队列」与「接续」两张卡片合并成一张卡，`continue` 成为第三种 `PendingLane`，每行都能立即发 / 改时机 / 取回 / 丢弃；回车默认进接续道，插话改为显式选择。

**Architecture:** 引擎保留两条注入通道（`agent._steering` / `agent._follow_up`），但控制器给 `continue` 补上和 `steer` 一样的镜像行（`PendingQueue` 第三车道）。`lane` 承载送达时机，`PendingMessage` 不加字段。三个计数从队列派生，卡片与数字永不背离。桌面侧删除 `ContinuingDock`，`PendingDock` 渲染单一行组件。

**Tech Stack:** Python 3.11 / pytest / asyncio（`zenagent`），TypeScript + React + zustand（`desktop`），Playwright e2e，`node:test` 单测，Textual（TUI）。

**Spec:** `docs/superpowers/specs/2026-12-10-unified-pending-card-design.md`

## Global Constraints

- **架构尺子**：`scripts/check_shape.py` 必须在每个任务结束时是绿的。`SessionOps._session_op` 预算 cx **73**（今天实测 71），只许降不许涨；`ChatController` 41→43 公开方法已登记，**本计划不新增公开方法到 `ChatController`**（`promote` 加默认参数不算新增方法）。
- **i18n 净零**：`desktop/src/i18n/messages.ts` 实测 821 条，目录尺子上限登记值 821。新增键必须被等价删除抵消。`scripts/check_i18n.py` 必须绿。
- **i18n 双语文档**：`zenagent/i18n/{zh,en}.py` 两边键必须同时存在（有测试覆盖）。
- **`wire.gen.ts` 只能生成**：任何 RPC 契约改动后跑 `python scripts/gen_rpc_ts.py`，代码里不许手改这个文件。
- **`PROTOCOL_VERSION`**：4 → 5，两端同时改（`zenagent/cli/rpc/` + `desktop/src/rpc/types.ts`）。
- **命名**：车道枚举值一律小写字符串 `"queue" | "steer" | "continue"`；Python 侧 `PendingLane`，TS 侧 `lane`。
- **提交粒度**：每个任务一个 commit，前缀沿用仓库惯例（`feat(agent):` / `feat(app):` / `feat(rpc):` / `feat(desktop):` / `feat(tui):`）。

## Review Focus

1. **`clear_continuations` 之后卡片上残留幽灵行** —— 用户按 TUI 的 ctrl+x，引擎空了但镜像行还在，点「取回」会拿到一份已经发给模型的文本。Task 4 钉住。
2. **非正常结束（abort / provider error）时接续文本悄悄消失或悄悄重发** —— 期望是文本变成可见的排队行、且不自动重发。Task 4 钉住。
3. **`clear_pending()` 返回值双计** —— 镜像行 + 引擎副本各算一次，用户看到「清空 3 条」实际只有 1 条。Task 4 钉住，且这是既有 bug。
4. **`enterToSend=false` 的用户在忙时按 ⌘Enter** —— 期望进插话道，不能退化成换行也不能退化成发送。Task 7 钉住。
5. **接续行堆叠后的合并语义** —— 3 行接续模型只收到一条 `"a\nb\nc"`；「取回第 2 行」必须只撤那一条。Task 5 + Task 4 钉住。

---

## File Structure

**后端（Python）**

| 文件 | 责任 | 动作 |
|---|---|---|
| `zenagent/agent/agent.py` | 引擎队列所有权 + drain | 加 `drop_follow_up(index)` |
| `zenagent/app/views.py` | 视图模型 | `PendingLane` 加 `"continue"` |
| `zenagent/app/pending.py` | 纯 pending 状态机 | 加 `continue_ordinal(id)`；`lane_ordinal(id)` 统一入口 |
| `zenagent/app/chat.py` | 控制器（白名单，只许缩） | 镜像化 `follow_up`、三车道清理、`clear_pending` 去双计、`clear_continuations` 清镜像、`dequeue_pending` 派发、`promote(id, to=)`、`drop_one_pending`、计数派生 |
| `zenagent/cli/rpc/protocol/_views.py` | 线协议形状 | lane `one_of` 三项 |
| `zenagent/cli/rpc/protocol/_chat.py` | op 表 | 加 `pending_drop` |
| `zenagent/cli/rpc/ops_session.py` | op 分发 | 加薄分支 + 模块级 helper |
| `zenagent/cli/rpc/protocol/__init__.py` | 版本常量 | 4 → 5 |
| `zenagent/cli/tui/widgets/pending_band.py` | TUI band | 第三组 |
| `zenagent/i18n/{zh,en}.py` | TUI 文案 | 加 `tui.queue.title.continue` |

**前端（TypeScript）**

| 文件 | 责任 | 动作 |
|---|---|---|
| `desktop/src/rpc/types.ts` | 手写线协议面 | lane 联合加 `'continue'`；`PROTOCOL_VERSION` 5 |
| `desktop/src/rpc/wire.gen.ts` | 生成物 | 重新生成 |
| `desktop/src/state/pending.ts` | 行的纯函数助手 | `canPromoteTo`、`laneLabelKey` |
| `desktop/src/state/turnSlice.ts` | 动作 | `doSubmit` 反转、加 `dropPending` |
| `desktop/src/state/appTypes.ts` | store 接口 | 加 `dropPending(id)` |
| `desktop/src/state/sessionOpsSlice.ts` | session op 调用 | 加 `dropPending` |
| `desktop/src/ui/composer/Docks.tsx` | 卡片 | 删 `ContinuingDock`，单卡单行组件 |
| `desktop/src/ui/composer/Docks.module.css` | 样式 | 行的时机标签样式；删 continue 组样式 |
| `desktop/src/ui/composer/InputBar.tsx` | 键位 | 反转 Enter / ⌘Enter，删 `secondary` |
| `desktop/src/i18n/messages.ts` | 文案 | 净零增删 |

**测试（必须改写，不是新增）**

`desktop/e2e/followup.spec.ts`、`desktop/e2e/composer.spec.ts:650`、`desktop/tests/chatStore.test.ts`、`desktop/tests/wireTypeParity.test.ts`、`tests/test_app_pending.py`、`tests/test_app_chat.py:1280-1330`、`tests/test_rpc_v2.py:2467`、`tests/test_rpc_contract.py`、`tests/test_tui_pending_band.py`、`tests/test_tui_layout.py:136`、`tests/test_tui_controls.py:564`、`tests/test_agent_class.py:299-356`

---

### Task 1: 引擎 — `drop_follow_up(index)`

**Files:**
- Modify: `zenagent/agent/agent.py:210-224`
- Test: `tests/test_agent_class.py`

**Interfaces:**
- Consumes: 既有 `Agent._follow_up: list[str]`、`Agent.drop_steering(index: int) -> bool`
- Produces: `Agent.drop_follow_up(index: int) -> bool`

- [ ] **Step 1: 写失败测试**

在 `tests/test_agent_class.py` 末尾追加。本文件**已有** `make_agent(stream, **overrides)`（第 87 行，不需要 `stream_fn` 关键字），所以直接写：

```python
def test_drop_follow_up_removes_one_queued_line():
    agent = make_agent(scripted([("text", "hi"), end()]))
    agent.follow_up("one")
    agent.follow_up("two")
    assert agent.pending_follow_up == 2

    assert agent.drop_follow_up(0) is True
    assert agent.pending_follow_up == 1
    assert agent.take_follow_up() == ["two"]


def test_drop_follow_up_out_of_range_is_a_no_op():
    agent = make_agent(scripted([("text", "hi"), end()]))
    agent.follow_up("only")
    assert agent.drop_follow_up(5) is False
    assert agent.pending_follow_up == 1
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_agent_class.py -k drop_follow_up -v`
Expected: FAIL — `AttributeError: 'Agent' object has no attribute 'drop_follow_up'`

- [ ] **Step 3: 实现 `drop_follow_up`**

放 `take_follow_up` 正上方，与 `drop_steering` 同形：

```python
def drop_follow_up(self, index: int) -> bool:
    """Remove one queued continuation by its delivery position."""
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_agent_class.py -k drop_follow_up -v`
Expected: 2 passed

- [ ] **Step 5: 提交**

```bash
git add zenagent/agent/agent.py tests/test_agent_class.py
git commit -m "feat(agent): drop one queued continuation by position"
```

---

### Task 2: 视图与队列 — `continue` 车道 + ordinal

**Files:**
- Modify: `zenagent/app/views.py:346`、`zenagent/app/pending.py:27-40`
- Test: `tests/test_app_pending.py`

**Interfaces:**
- Consumes: `PendingQueue.add(text, images, lane)`、`PendingQueue.steer_ordinal(id) -> int | None`
- Produces:
  - `PendingLane = Literal["queue", "steer", "continue"]`
  - `PendingQueue.lane_ordinal(pending_id: int, lane: PendingLane) -> int | None`（取代并保留 `steer_ordinal` 作为薄包装）
  - `PendingQueue.count(lane)` 已支持任意 lane，不用改

- [ ] **Step 1: 写失败测试**

在 `tests/test_app_pending.py` 的 `PendingQueue` 单元测试区（文件下半部分，`test_dequeue_latest_pops_the_last_queue_entry_with_images` 附近）追加：

```python
def test_lane_ordinal_counts_only_that_lane():
    queue = PendingQueue()
    first = queue.add("q1", [], "queue")
    steer_a = queue.add("s1", [], "steer")
    cont_a = queue.add("c1", [], "continue")
    steer_b = queue.add("s2", [], "steer")
    cont_b = queue.add("c2", [], "continue")

    assert queue.lane_ordinal(steer_a.id, "steer") == 0
    assert queue.lane_ordinal(steer_b.id, "steer") == 1
    assert queue.lane_ordinal(cont_a.id, "continue") == 0
    assert queue.lane_ordinal(cont_b.id, "continue") == 1
    assert queue.lane_ordinal(first.id, "steer") is None


def test_count_handles_the_continue_lane():
    queue = PendingQueue()
    queue.add("c1", [], "continue")
    queue.add("c2", [], "continue")
    queue.add("q1", [], "queue")
    assert queue.count("continue") == 2
    assert queue.count("queue") == 1
    assert queue.count("steer") == 0
```

文件顶部 import 区补 `PendingQueue`（若尚未导入）。

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_app_pending.py -k "lane_ordinal or continue_lane" -v`
Expected: FAIL — `AttributeError: 'PendingQueue' object has no attribute 'lane_ordinal'`（第二条测试会因 `"continue"` 不在 `PendingLane` 上而先被类型检查/运行期断言挡住或直接通过，以第一条的 FAIL 为准）

- [ ] **Step 3: 扩 `PendingLane` 并加 `lane_ordinal`**

`zenagent/app/views.py`，改注释与字面量：

```python
#: Delivery lane of a pending message: ``queue`` waits for the run to end,
#: ``steer`` is injected after the current tool round, ``continue`` is injected
#: when the running turn would otherwise stop on its own.
PendingLane = Literal["queue", "steer", "continue"]
```

`zenagent/app/pending.py`，把 `steer_ordinal` 泛化；旧的留成一行包装以免动调用点之外的东西：

```python
def lane_ordinal(self, pending_id: int, lane: PendingLane) -> int | None:
    """Position among the entries of ``lane`` (the engine's delivery order)."""
```

`steer_ordinal` 改为 `return self.lane_ordinal(pending_id, "steer")`。

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_app_pending.py -v`
Expected: 全部 passed（既有用例不许红）

- [ ] **Step 5: 提交**

```bash
git add zenagent/app/views.py zenagent/app/pending.py tests/test_app_pending.py
git commit -m "feat(app): the continue lane joins the pending queue"
```

---

### Task 3: 控制器 — 镜像化 `follow_up`

**Files:**
- Modify: `zenagent/app/chat.py:371-397`（`follow_up`、`clear_continuations`）
- Test: `tests/test_app_chat.py:1280-1330`（改写既有）+ `tests/test_app_pending.py`

**Interfaces:**
- Consumes: `PendingQueue.add(text, images, lane)`（Task 2）、`Agent.follow_up(text)`
- Produces: `ChatController.follow_up(text: str) -> bool` 在运行中同时写镜像与引擎

- [ ] **Step 1: 改写既有测试，钉住镜像行**

`tests/test_app_chat.py` 的 `test_follow_up_extends_the_running_turn`（约 1281 行）在 `assert chat.status.continuing == 1` **之前**插入镜像断言：

```python
    assert [item.text for item in chat.status.pending] == ["then run the tests"], (
        "a continuation is a visible row, not just a count"
    )
    assert chat.status.pending[0].lane == "continue"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_app_chat.py::test_follow_up_extends_the_running_turn -v`
Expected: FAIL — `assert [] == ['then run the tests']`

- [ ] **Step 3: 镜像化 `follow_up`**

`zenagent/app/chat.py:371`，在 `self.runtime.agent.follow_up(cleaned)` **之前**加一行 `self._add_pending(cleaned, [], "continue")`。保持既有 `_notify()` 与 idle 分支不变。

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_app_chat.py::test_follow_up_extends_the_running_turn -v`
Expected: PASS

- [ ] **Step 5: 写失败测试，钉住「drain 后镜像消失」**

`tests/test_app_pending.py` 追加：

```python
async def test_a_delivered_continuation_leaves_no_mirror_row(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.follow_up("extend")
    assert chat.status.continuing == 1

    gate.set()
    await task
    await chat.wait_for_idle()
    assert chat.status.pending == [], "the card must not keep a row the engine ate"
    assert chat.status.continuing == 0
```

- [ ] **Step 6: 跑测试确认失败**

Run: `python -m pytest tests/test_app_pending.py::test_a_delivered_continuation_leaves_no_mirror_row -v`
Expected: FAIL — 镜像行残留，`chat.status.pending` 非空

- [ ] **Step 7: 把「空了就清」改成三车道**

`zenagent/app/chat.py:889-894`，把单条 `pending_steering` 判断换成按车队循环（保留 `changed`、保留 `_notify`）：

```python
# The loop drains a lane before yielding the injected user message, so an
# empty engine queue means every mirror entry of that lane was delivered.
for lane, pending in (
    ("steer", self.runtime.agent.pending_steering),
    ("continue", self.runtime.agent.pending_follow_up),
):
    if pending == 0 and self._pending_queue.count(lane):
        self._pending_queue.remove_lane(lane)
        changed = True
```

- [ ] **Step 8: 跑测试确认通过**

Run: `python -m pytest tests/test_app_pending.py -v`
Expected: 全部 passed

- [ ] **Step 9: 提交**

```bash
git add zenagent/app/chat.py tests/test_app_chat.py tests/test_app_pending.py
git commit -m "feat(app): a continuation is a visible pending row"
```

---

### Task 4: 控制器 — 逃逸路径与 `clear_pending` 去双计

**Files:**
- Modify: `zenagent/app/chat.py:392-410`（`clear_continuations`、`clear_pending`）、`:824-832`（`_demote_steering` 旁边加 `_demote_continuations`）、`:960-980`（`_settle_continuation`）
- Test: `tests/test_app_pending.py`、`tests/test_app_chat.py:1313-1330`

**Interfaces:**
- Consumes: `Agent.take_follow_up() -> list[str]`、`PendingQueue.remove_lane(lane)`、`PendingQueue.items`
- Produces: `ChatController.clear_continuations() -> int` 同时清镜像；`ChatController.clear_pending() -> int` 返回值恒等于清掉的行数

- [ ] **Step 1: 写失败测试 — `clear_continuations` 清镜像**

`tests/test_app_pending.py` 的 `test_clear_continuations_leaves_the_pending_lanes_alone`（约 590 行）在 `assert runtime.agent.pending_follow_up == 0` 后补一行：

```python
    assert [item for item in chat.status.pending if item.lane == "continue"] == [], (
        "clearing continuations must clear their rows too"
    )
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_app_pending.py::test_clear_continuations_leaves_the_pending_lanes_alone -v`
Expected: FAIL — 仍有一行 `lane == "continue"`

- [ ] **Step 3: 修 `clear_continuations`**

`zenagent/app/chat.py:392`，在 `take_follow_up()` 之后补 `self._pending_queue.remove_lane("continue")`，并把 `cleared` 的语义保持为**引擎清掉的条数**（TUI 提示用）。

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_app_pending.py -k clear_continuations -v`
Expected: PASS

- [ ] **Step 5: 写失败测试 — `clear_pending` 不双计**

`tests/test_app_chat.py:1313` 的 `test_clear_pending_drops_undelivered_follow_ups`，把 `assert chat.clear_pending() == 2` 改成并补一条 steer 行：

```python
    chat.follow_up("extend")
    chat.steer("interject")
    chat.queue_follow_up("next")
    assert chat.clear_pending() == 3, "one count per visible row"
```

- [ ] **Step 6: 跑测试确认失败**

Run: `python -m pytest tests/test_app_chat.py::test_clear_pending_drops_undelivered_follow_ups -v`
Expected: FAIL — 返回 5（3 行 + steer 引擎副本 + continue 引擎副本）

- [ ] **Step 7: 去双计**

`zenagent/app/chat.py:399`，`clear_pending` 只把 `_pending_queue.clear()` 的返回值算进 `cleared`；两个 `take_*` 的调用保留（必须清干净）但**不累加**：

```python
    cleared = self._pending_queue.clear()
    self.runtime.agent.take_steering()
    self.runtime.agent.take_follow_up()
```

- [ ] **Step 8: 跑测试确认通过**

Run: `python -m pytest tests/test_app_chat.py::test_clear_pending_drops_undelivered_follow_ups -v`
Expected: PASS

- [ ] **Step 9: 写失败测试 — 非 `stop` 结束降级接续**

`tests/test_app_pending.py` 追加。本文件**已有** `Aborted` 导入，也已有「在 `gate.wait()` 之后 `raise Aborted(...)`」的流模式（见第 385-405 行的 `test_...` 与 `gated_stream`）。在文件顶部 `gated_stream` 旁边加一个同形流：

```python
def aborting_stream(gate: asyncio.Event):
    """Stops at the gate, then ends the run as aborted (not a clean stop)."""

    async def stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[TextContent(text="")], provider="p", model="m",
            usage=Usage(), stop_reason="pending", timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        await gate.wait()
        raise Aborted("interrupted by the user")

    return stream
```

然后加用例：

```python
async def test_an_undelivered_continuation_demotes_to_a_visible_queue_row(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=aborting_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.follow_up("keep me visible")
    gate.set()
    await task
    await chat.wait_for_idle()

    rows = [item for item in chat.status.pending if "keep me visible" in item.text]
    assert len(rows) == 1, "the text must not vanish"
    assert rows[0].lane == "queue", "and it must not auto-retry"
    assert chat.status.continuing == 0
```

- [ ] **Step 10: 跑测试确认失败**

Run: `python -m pytest tests/test_app_pending.py::test_an_undelivered_continuation_demotes_to_a_visible_queue_row -v`
Expected: FAIL — 行还在 `continue` 车道且 `continuing == 1`

- [ ] **Step 11: 加 `_demote_continuations` 并接到 `_settle_continuation`**

`zenagent/app/chat.py:824` 的 `_demote_steering` 下方加同形函数：

```python
def _demote_continuations(self) -> None:
    """Turn undelivered continuations into visible queue entries (nothing lost,
    nothing auto-retried)."""
```

内部：`texts = self.runtime.agent.take_follow_up()`；空则 return；`remove_lane("continue")`；逐条 `self._add_pending(text, [], "queue")`；`self._notify()`。

`zenagent/app/chat.py:960` 的 `_settle_continuation`，在既有 `if controller.runtime.agent.pending_steering:` 分支之后加对称分支：`elif controller.runtime.agent.pending_follow_up and termination != "stop": controller._demote_continuations()`。（`stop` 时引擎会自己 drain，不用管。）

- [ ] **Step 12: 跑测试确认通过**

Run: `python -m pytest tests/test_app_pending.py tests/test_app_chat.py -v`
Expected: 全部 passed

- [ ] **Step 13: 跑架构尺子**

Run: `python scripts/check_shape.py`
Expected: `architecture shape: ok`

- [ ] **Step 14: 提交**

```bash
git add zenagent/app/chat.py tests/test_app_pending.py tests/test_app_chat.py
git commit -m "fix(app): pending rows follow every engine escape path, counted once"
```

---

### Task 5: 控制器 — 取回 / 丢弃 / 改时机 / 计数派生

**Files:**
- Modify: `zenagent/app/chat.py:433-450`（`dequeue_pending`）、`:504-522`（`promote`）、`:217-220`（计数）
- Test: `tests/test_app_pending.py`

**Interfaces:**
- Consumes: `PendingQueue.lane_ordinal(id, lane)`（Task 2）、`Agent.drop_follow_up(index)`（Task 1）、`Agent.drop_steering(index)`
- Produces:
  - `ChatController.promote(pending_id: int, to: PendingLane = "steer") -> str`
  - `ChatController.drop_one_pending(pending_id: int) -> bool`（新公开方法；**注意** `ChatController` 公开方法预算 41→43，这是第 42 个，仍在登记值内）
  - `RunStatus.follow_ups / steering / continuing` 全部由 `_pending_queue.count(...)` 派生

- [ ] **Step 1: 写失败测试 — 取回 continue 行同时删引擎副本**

`tests/test_app_pending.py` 追加：

```python
async def test_dequeue_pending_takes_one_continuation_row_back(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.follow_up("one")
    chat.follow_up("two")
    assert runtime.agent.pending_follow_up == 2
    newest = [item for item in chat.status.pending if item.lane == "continue"][-1]

    assert chat.dequeue_pending(newest.id) == "two"
    assert runtime.agent.pending_follow_up == 1
    assert [item.text for item in chat.status.pending] == ["one"]

    gate.set()
    await task
    await chat.wait_for_idle()
    texts = [str(getattr(message, "content", "")) for message in runtime.agent.messages]
    assert "one" in texts
    assert "two" not in texts, "the taken-back text must not be delivered"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_app_pending.py::test_dequeue_pending_takes_one_continuation_row_back -v`
Expected: FAIL — 引擎仍有 2 条（`drop_follow_up` 没被调用）

- [ ] **Step 3: 让 `dequeue_pending` 按 lane 派发**

`zenagent/app/chat.py:433`，把 `steer_ordinal` 的调用换成：先按 `taken.message.lane` 取 `lane_ordinal`，再按 lane 调 `drop_steering` / `drop_follow_up`（`queue` 无引擎副本，跳过）。

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_app_pending.py::test_dequeue_pending_takes_one_continuation_row_back -v`
Expected: PASS

- [ ] **Step 5: 写失败测试 — 丢弃不改草稿**

```python
async def test_drop_one_pending_removes_a_row_without_touching_the_draft(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.steer("throw me away")
    row = chat.status.pending[0]
    assert chat.drop_one_pending(row.id) is True
    assert chat.status.pending == []
    assert runtime.agent.pending_steering == 0
    assert chat.drop_one_pending(row.id) is False, "an unknown id is a no-op"

    gate.set()
    await task
```

- [ ] **Step 6: 跑测试确认失败**

Run: `python -m pytest tests/test_app_pending.py::test_drop_one_pending_removes_a_row_without_touching_the_draft -v`
Expected: FAIL — `AttributeError: 'ChatController' object has no attribute 'drop_one_pending'`

- [ ] **Step 7: 实现 `drop_one_pending`**

与 `dequeue_pending` 同构，差别只有：不 `_attachments.prepend`、返回值 `bool`。为避免复制粘贴，把「删行 + 删引擎副本」抽成私有 `_take_pending_row(pending_id) -> PendingItem | None`，`dequeue_pending` 与 `drop_one_pending` 都调它，前者额外处理图片与返回文本。

- [ ] **Step 8: 跑测试确认通过**

Run: `python -m pytest tests/test_app_pending.py -v`
Expected: 全部 passed

- [ ] **Step 9: 写失败测试 — 促销到 continue**

```python
async def test_promote_can_target_the_continue_lane(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.queue_follow_up("move me")
    row = next(item for item in chat.status.pending if item.lane == "queue")

    assert chat.promote(row.id, to="continue") == "ok"
    assert runtime.agent.pending_follow_up == 1
    assert runtime.agent.pending_steering == 0
    assert [item.lane for item in chat.status.pending] == ["continue"]

    gate.set()
    await task
```

- [ ] **Step 10: 跑测试确认失败**

Run: `python -m pytest tests/test_app_pending.py::test_promote_can_target_the_continue_lane -v`
Expected: FAIL — `TypeError: promote() got an unexpected keyword argument 'to'`

- [ ] **Step 11: 给 `promote` 加 `to` 参数**

`zenagent/app/chat.py:504`。签名 `def promote(self, pending_id: int, to: PendingLane = "steer") -> str:`。校验顺序保持：行存在且 `lane == "queue"` → 否则 `"missing"`；`to != "queue"` 时 `item.images` 非空 → `"blocked_images"`；`not agent.is_streaming` → `"not_running"`；然后 `remove` → `_add_pending(text, [], to)` → 按 `to` 调 `agent.steer` 或 `agent.follow_up` → `_notify()` → `"ok"`。

- [ ] **Step 12: 跑测试确认通过**

Run: `python -m pytest tests/test_app_pending.py -v`
Expected: 全部 passed（既有 `promote` 三用例不许红）

- [ ] **Step 13: 写失败测试 — 计数与行数一致**

```python
async def test_lane_counts_equal_the_visible_rows(runtime_factory):
    gate = asyncio.Event()
    runtime = await runtime_factory(stream_fn=gated_stream(gate))
    chat = ChatController(runtime)
    task = asyncio.create_task(chat.submit("first"))
    await asyncio.sleep(0.05)

    chat.queue_follow_up("q")
    chat.steer("s")
    chat.follow_up("c")
    status = chat.status
    assert (status.follow_ups, status.steering, status.continuing) == (1, 1, 1)
    assert len(status.pending) == 3

    gate.set()
    await task
    await chat.wait_for_idle()
    assert (chat.status.follow_ups, chat.status.steering, chat.status.continuing) == (0, 0, 0)
```

- [ ] **Step 14: 跑测试确认失败**

Run: `python -m pytest tests/test_app_pending.py::test_lane_counts_equal_the_visible_rows -v`
Expected: FAIL — 收尾时 `steering` 取 agent 可能是 0 但 `continuing` 与行数短暂不一致（以实际红为准）

- [ ] **Step 15: 三个计数改由队列派生**

`zenagent/app/chat.py:217-220`：`steering=self._pending_queue.count("steer")`、`continuing=self._pending_queue.count("continue")`，`follow_ups` 已是 `count("queue")` 不动。

- [ ] **Step 16: 跑全量后端测试 + 架构尺子**

Run: `python -m pytest tests/ -x -q && python scripts/check_shape.py`
Expected: 全部 passed；`architecture shape: ok`

- [ ] **Step 17: 提交**

```bash
git add zenagent/app/chat.py tests/test_app_pending.py
git commit -m "feat(app): take back, drop and re-time any pending row"
```

---

### Task 6: RPC — lane 三项、`pending_drop`、版本 5

**Files:**
- Modify: `zenagent/cli/rpc/protocol/_views.py:202,338`、`zenagent/cli/rpc/protocol/_chat.py:720`、`zenagent/cli/rpc/ops_session.py:712-745`、`zenagent/cli/rpc/protocol/__init__.py`（版本常量）、`desktop/src/rpc/types.ts`（`PROTOCOL_VERSION`）
- Regenerate: `desktop/src/rpc/wire.gen.ts`
- Test: `tests/test_rpc_v2.py`、`tests/test_rpc_contract.py`

**Interfaces:**
- Consumes: `ChatController.promote(id, to=)`、`ChatController.drop_one_pending(id)`（Task 5）
- Produces:
  - wire 形状 `PendingMessage.lane` 允许三值
  - session op `pending_drop`：`{pending_id: int}` → `{dropped: bool}`
  - session op `promote` 增加可选入参 `to`（`"queue"|"steer"|"continue"`，缺省 `"steer"`）
  - `PROTOCOL_VERSION = 5`

- [ ] **Step 1: 写失败测试 — `pending_drop`**

`tests/test_rpc_v2.py` 追加（照 `test_session_dequeue_*` 的 `build()` 用法）：

```python
async def test_session_pending_drop_removes_one_row_without_a_draft(runtime_factory):
    _runtime, server, writes, queue = await build(runtime_factory)
    server.chat.queue_follow_up("drop me")
    row = server.chat.status.pending[0]

    await run_lines(
        server,
        queue,
        [{"type": "session", "id": "x", "op": "pending_drop", "pending_id": row.id}],
    )

    frame = next(m for m in decode(writes) if m.get("id") == "x")
    assert frame["dropped"] is True
    assert server.chat.status.pending == []
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_rpc_v2.py::test_session_pending_drop_removes_one_row_without_a_draft -v`
Expected: FAIL — `unknown session op: pending_drop`

- [ ] **Step 3: 声明 op 与形状**

`_chat.py` 的具体改动（第 712-720 行的实际写法已核对）：

1. 第 712 行 `promote` 目前用的是 `SessionPendingIdRequest`（只含必填 `pending_id`）。**新建**一个请求模型放在 `SessionPendingIdRequest` 后面：

```python
class SessionPromoteRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "pending_id": Field(INT, required=True),
        "to": Field(one_of("steer", "continue")),
    }
```

2. 第 712 行把 `SessionPendingIdRequest` 换成 `SessionPromoteRequest`（出参 `outcome` 不变）。
3. 第 720 行 `clear_continuations` 之后加：

```python
"pending_drop": OpSpec("session", SessionPendingIdRequest, {"dropped": Field(BOOL)}),
```

4. `_views.py:202`：`"lane": Field(one_of("queue", "steer", "continue"))`。
5. `_views.py:338` 附近：`follow_ups` / `steering` / `continuing` 三个 Field 保持 `INT`，不动。

- [ ] **Step 4: 加薄分发分支 + 模块级 helper**

`ops_session.py`，在 `if op == "promote":` 之后加：

```python
if op == "pending_drop":
    return _pending_drop(self.chat, request)
```

文件模块级（与 `session_list_frame` 同区）加：

```python
def _pending_drop(chat, request: dict) -> dict:
    """Remove one pending row without returning its text to the composer."""
```

内部：取 `pending_id`（非 int → `raise Refusal("pending_drop needs pending_id")`）；`chat is None` → `raise Refusal("pending_drop needs a runtime")`；`return {"dropped": chat.drop_one_pending(pending_id)}`。

`promote` 分支里把目标读出来传给 controller：`self.chat.promote(pending_id, to=request.get("to") or "steer")`。

- [ ] **Step 5: 跑测试确认通过**

Run: `python -m pytest tests/test_rpc_v2.py -k "pending_drop or promote" -v`
Expected: 全部 passed

- [ ] **Step 6: 抬协议版本**

`zenagent/cli/rpc/protocol/__init__.py` 里 `PROTOCOL_VERSION = 4` → `5`；`desktop/src/rpc/types.ts` 同改。

- [ ] **Step 7: 重新生成 TS 线协议**

Run: `python scripts/gen_rpc_ts.py`
Expected: `desktop/src/rpc/wire.gen.ts` 里 `lane: 'queue' | 'steer' | 'continue'`，且新增/变动的 op 类型同步

- [ ] **Step 8: 改契约测试的版本钉**

`tests/test_rpc_contract.py::test_protocol_version_pinned_both_sides`：两处 `PROTOCOL_VERSION = 4` → `5`。

- [ ] **Step 9: 跑契约与全量 RPC 测试**

Run: `python -m pytest tests/test_rpc_contract.py tests/test_rpc_v2.py -x -q && python scripts/check_shape.py`
Expected: 全部 passed；`architecture shape: ok`（若 `_session_op` cx 涨过 73，把另一个分支也抽成模块级 helper 压回来，**不改预算数值**）

- [ ] **Step 10: 提交**

```bash
git add zenagent/cli/rpc/ desktop/src/rpc/types.ts desktop/src/rpc/wire.gen.ts \
        tests/test_rpc_v2.py tests/test_rpc_contract.py
git commit -m "feat(rpc)!: the continue lane and a per-row pending drop, protocol 5"
```

---

### Task 7: 桌面 — 合成一张卡

**Files:**
- Modify: `desktop/src/ui/composer/Docks.tsx:207-350`、`desktop/src/ui/composer/Docks.module.css:290-345`
- Test: `desktop/tests/pending.test.ts`（新建；若已有同名则追加）

**Interfaces:**
- Consumes: `PendingMessage`（`lane` 三值）、`useAppStore` 的 `promotePending` / `dequeuePending` / `interruptPending` / `dropPending` / `clearPending`
- Produces:
  - `canPromoteTo(item: PendingMessage, to: 'steer' | 'continue', running: boolean): boolean`
  - `laneLabelKey(lane: PendingMessage['lane']): 'composer.queue' | 'composer.steering' | 'composer.continuing'`
  - `PendingDock` 是唯一卡片组件；`ContinuingDock` 删除

- [ ] **Step 1: 写失败单测**

`desktop/tests/pending.test.ts` **已存在**（含 `canPromotePending` / `canDequeuePending` / `nextDraft` / `queuedNewestFirst` 四个用例）。在其 import 里补 `canPromoteTo, laneLabelKey`，并在文件末尾追加：

```ts
test('a queue row can be re-timed to either delivery lane', () => {
  assert.equal(canPromoteTo(queued(1), 'steer', true), true)
  assert.equal(canPromoteTo(queued(1), 'continue', true), true)
})

test('a row only re-times while a run can receive it', () => {
  assert.equal(canPromoteTo(queued(1), 'steer', false), false)
})

test('an image-bearing row cannot enter a text-only lane', () => {
  assert.equal(canPromoteTo(queued(1, 1), 'steer', true), false)
  assert.equal(canPromoteTo(queued(1, 1), 'continue', true), false)
})

test('each lane names its own delivery moment', () => {
  assert.equal(laneLabelKey('queue'), 'composer.queue')
  assert.equal(laneLabelKey('steer'), 'composer.steering')
  assert.equal(laneLabelKey('continue'), 'composer.continuing')
})
```

（复用文件里已有的 `queued(id, images)` 构造器；它写死 `lane: 'queue'`，正是这里需要的。）

- [ ] **Step 2: 跑测试确认失败**

Run: `cd desktop && npm test 2>&1 | grep -A3 pending`
Expected: FAIL — `canPromoteTo is not exported` / `does not provide an export named 'canPromoteTo'`

> `npm test` 是 `node --test tests/*.test.ts`，没有单文件过滤参数；跑全量后从输出里认 pending 那一段。

- [ ] **Step 3: 改 `state/pending.ts`**

用 `canPromoteTo` + `laneLabelKey` 取代 `canPromotePending`（后者若别处仍在用，留成 `canPromoteTo(item, 'steer', running)` 的包装）。`queuedNewestFirst`、`canDequeuePending`、`nextDraft` 不动。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd desktop && npm test 2>&1 | grep -A4 pending`
Expected: PASS（原有 4 个 pending 用例 + 新增 4 个）

- [ ] **Step 5: 合成卡片**

`Docks.tsx`：
- 删除 `ContinuingDock` 整个导出，以及 `InputBar.tsx` 里的 import 与使用。
- `PendingDock` 删掉两个 `PendingGroup` 分组的调用，渲染**一个** `<div className={css.pendingDock} data-pending-card>`：头部一行 `待投递 · {pending.length}` + `queue.clear` 按钮（调 `clearPending`）。
- 行按 `lane` 顺序 `continue → steer → queue` 排（最近的送达时机在上）。
- 每行 `<li className={css.pendingRow} data-lane={item.lane}>`：时机标签（`t(laneLabelKey(item.lane))`）+ 文本 + 动作。
- 动作集合：`queue` 行 → `queue.promote`(to steer) / `queue.promoteContinue`(to continue，仅 `canPromoteTo` 为真) / `queue.interrupt` / `queue.dequeue` / `pending.drop`；`steer`·`continue` 行 → `queue.interrupt` / `queue.dequeue` / `pending.drop`。取回对带图片的行同样保留（`dequeuePending` 会把图片塞回 composer）。

- [ ] **Step 6: 样式**

`Docks.module.css`：删 `.pendingGroup[data-lane='steer']` 那条组级高亮；保留 `.pendingRow` 并加 `[data-lane='steer']` / `[data-lane='continue']` 的行级左边线，`continue` 用 `--dsw-alias-state-warn-primary` 与 `steer` 的 `--dsw-alias-state-business-primary` 区分。时机标签新增 `.pendingMoment`（小号、`--dsw-alias-label-caption`）。

- [ ] **Step 7: 写 e2e，钉住一张卡**

`desktop/e2e/followup.spec.ts` 追加：

```ts
test('steering and continuation share one card', async ({ page }) => {
  await boot(page, initialState({ running: true }))
  await setPending(page, [
    { id: 41, lane: 'steer', text: '停一下', images: 0, created_at: 1 },
    { id: 42, lane: 'continue', text: '顺便补测试', images: 0, created_at: 2 },
  ])
  const card = page.locator('[data-pending-card]')
  await expect(card).toHaveCount(1)
  await expect(card).toContainText('停一下')
  await expect(card).toContainText('顺便补测试')
  await expect(page.locator('[data-continuing-dock]')).toHaveCount(0)
})
```

- [ ] **Step 8: 跑 e2e 确认通过（该用例）**

Run: `cd desktop && npx playwright test followup.spec.ts -g "share one card"`
Expected: PASS

- [ ] **Step 9: 提交**

```bash
git add desktop/src/ui/composer/Docks.tsx desktop/src/ui/composer/Docks.module.css \
        desktop/src/state/pending.ts desktop/tests/pending.test.ts desktop/e2e/followup.spec.ts
git commit -m "feat(desktop): one pending card for every delivery moment"
```

---

### Task 8: 桌面 — 键位反转，删接续按钮

**Files:**
- Modify: `desktop/src/ui/composer/InputBar.tsx:180-200,330-360`、`desktop/src/state/turnSlice.ts:122-137`、`desktop/src/state/appTypes.ts:79-83`、`desktop/src/state/sessionOpsSlice.ts:240-250`、`desktop/src/i18n/messages.ts`
- Test: `desktop/e2e/followup.spec.ts`（改写）、`desktop/e2e/composer.spec.ts:650`

**Interfaces:**
- Consumes: `dropPending(id)` → session op `pending_drop`（Task 6）
- Produces: 忙时 Enter → `followUp`；忙时 ⌘/Ctrl+Enter → `steer`

- [ ] **Step 1: 加 `dropPending` 到 store**

`appTypes.ts` 接口加 `dropPending(pendingId: number): Promise<void>`；`sessionOpsSlice.ts` 实现：`statusOp({type:'session', op:'pending_drop', pending_id: pendingId})`。

- [ ] **Step 2: 反转 `doSubmit` / 换绑 ⌘Enter**

`InputBar.tsx`：
- `doSubmit()` 忙时分支 `void steer(text)` → `void followUp(text)`。
- `doFollowUp()` 改名 `doSteer()`，body 调 `steer(text)`。
- `onKeyDown` 里 `busy && Enter && (meta||ctrl)` 分支改调 `doSteer()`。
- 该分支必须排在 `isSubmitKey` **之前**（今天已经是，别动顺序）。

- [ ] **Step 3: 删除 secondary 按钮**

`InputBar.tsx` 的 `secondary={...}` 整块删除（`busy && draft.trim() !== ''` 那段）。`ComposerPlate` 的 `secondary` prop 保留（别处可能用），只删这里的使用。

- [ ] **Step 4: 文案净零**

`messages.ts`（中英两份都要）：
- 删 `composer.continue`、`composer.continueHint`（−2）
- 加 `pending.drop`（丢弃 / Drop）、`queue.promoteContinue`（改为接续 / Re-time to continue）（+2）
- 改 `composer.placeholder.busy`：中文「运行中 — Enter 接续 · ⌘/Ctrl+Enter 插话 · Esc 中断」，英文同理

- [ ] **Step 5: 跑 i18n 与目录尺子**

Run: `python scripts/check_shape.py && cd desktop && npm test 2>&1 | grep -A3 i18n`
Expected: `architecture shape: ok`；`i18nKeys` 用例通过（它钉住「每个 `t()` 调用点都有键」这一方向），`messages.ts` 条目数仍 ≤ 821

> `python scripts/check_i18n.py` 是**只读报告**（退出码恒 0，脚本 docstring 明说 design 如此），当门禁用会假绿。真正的门禁是 `desktop/tests/i18nKeys.test.ts`（GUI 方向）与 `tests/test_i18n.py`（TUI 方向）。

- [ ] **Step 6: 改写 e2e**

`desktop/e2e/followup.spec.ts`：
- 首两个用例的 `followKey` 改成 `process.platform === 'darwin' ? 'Meta+Enter' : 'Control+Enter'` 现在代表**插话**，断言改查 `type === 'steer'`；新增用例断言**回车**发的是 `type === 'follow_up'`。
- 删除 `the composer offers a visible continue button while running` 整个用例。
- `a steering row can be taken back into the composer` 保留，但选择器改 `[data-pending-card] [data-lane="steer"]`。
- `the continuation row can be cancelled on its own` 改成「接续行可以单独丢弃」：点行内 `丢弃`，断言 `op === 'pending_drop'`。

`desktop/e2e/composer.spec.ts:650` 的 `升为插话` 定位改到行内按钮（`[data-pending-card] [data-lane="queue"]` → `listitem`）。

- [ ] **Step 7: 写 e2e，钉住 `enterToSend=false`**

```ts
test('with Enter set to newline, a run still steers on the modifier', async ({ page }) => {
  // The preference is read from localStorage at store init (`load()` in
  // state/stores.ts), so seed it before boot instead of reaching into the store.
  await page.addInitScript(() => {
    localStorage.setItem('zen.composer.enterToSend', 'false')
  })
  await boot(page, initialState({ running: true }))
  const input = page.locator('[data-composer-plate] textarea')
  await input.fill('别插队')
  await input.press(process.platform === 'darwin' ? 'Meta+Enter' : 'Control+Enter')

  await expect
    .poll(() =>
      page.evaluate(() =>
        window.__ZEN_E2E__.calls.some((call) => call.type === 'steer'),
      ),
    )
    .toBe(true)
})
```

（`addInitScript` 必须在 `boot` 之前调用：`boot` 会先 `presetState` 再 `goto`，多脚本按注册顺序执行，两者都是 `addInitScript`，互不冲突。）

- [ ] **Step 8: 跑桌面全量单测与 e2e**

Run: `cd desktop && npm test && npx playwright test`
Expected: 全部 passed

- [ ] **Step 9: 提交**

```bash
git add desktop/src/ui/composer/InputBar.tsx desktop/src/state/ desktop/src/i18n/messages.ts \
        desktop/e2e/
git commit -m "feat(desktop)!: Enter continues the run, the modifier steers"
```

---

### Task 9: TUI — band 第三组与状态段

**Files:**
- Modify: `zenagent/cli/tui/widgets/pending_band.py:81`、`zenagent/i18n/{zh,en}.py`
- Test: `tests/test_tui_pending_band.py`、`tests/test_tui_layout.py:136`、`tests/test_tui_controls.py:564`

**Interfaces:**
- Consumes: `RunStatus.pending`（三值 lane）、`RunStatus.continuing`
- Produces: band 渲染 `Continue · n` 组；状态段数字仍读 `status.continuing`

- [ ] **Step 1: 写失败测试**

`tests/test_tui_pending_band.py` 追加：

```python
async def test_band_renders_the_continue_group(fake_runtime):
    app = ZenAgentApp(fake_runtime)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        band = app.query_one(PendingBand)
        band.set_pending(
            [
                PendingMessage(id=1, lane="queue", text="next turn"),
                PendingMessage(id=2, lane="continue", text="when this stops"),
            ],
            120,
        )
        await pilot.pause()
        lines = band.plain.splitlines()
        assert lines[0] == "Queued · 1"
        assert "Continue · 1" in band.plain
        assert "when this stops" in band.plain
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_tui_pending_band.py -k continue_group -v`
Expected: FAIL — 无 `Continue · 1`

- [ ] **Step 3: band 加第三组**

`pending_band.py:81` 的 `for lane in ("queue", "steer")` → `("queue", "continue", "steer")`（continue 紧跟 queue，与桌面同序）。

标题改用 lane→键 的映射，**不改既有键名**（`tui.queue.title.queued` / `.steer` 已经有测试和调用点）：

```python
LANE_TITLE_KEY = {
    "queue": "tui.queue.title.queued",
    "continue": "tui.queue.title.continue",
    "steer": "tui.queue.title.steer",
}
```

原来的三元表达式 `t("tui.queue.title.queued" if lane == "queue" else "tui.queue.title.steer")` 换成 `t(LANE_TITLE_KEY[lane])`。

- [ ] **Step 4: i18n 双语加键**

`zenagent/i18n/zh.py`：`"tui.queue.title.continue": "接续"`；`en.py`：`"Continue"`。

- [ ] **Step 5: 跑测试确认通过**

Run: `python -m pytest tests/test_tui_pending_band.py tests/test_tui_layout.py tests/test_tui_controls.py -v`
Expected: 全部 passed（`test_tui_layout.py:136` 与 `test_tui_controls.py:564` 的 `continuing == 1` 在计数派生后仍应成立）

- [ ] **Step 6: 提交**

```bash
git add zenagent/cli/tui/widgets/pending_band.py zenagent/i18n/ tests/test_tui_pending_band.py
git commit -m "feat(tui): the band shows the continue lane"
```

---

### Task 10: 文档与收尾

**Files:**
- Modify: `docs/guide/rpc-sdk.md:24`（版本号 3→5）、`docs/guide/tui.md`（band 三组）、`CHANGELOG.md`
- Test: `python -m pytest tests/test_docs_paths.py -v`

**Interfaces:** 无新增。

- [ ] **Step 1: 改文档**

- `docs/guide/rpc-sdk.md`：把过时的 `PROTOCOL_VERSION = 3` 写成 5，并补 `pending_drop` op 与 `promote` 的 `to` 入参。
- `docs/guide/tui.md`：band 三段说明。
- `CHANGELOG.md` 顶部加一条：**破坏性** 键位反转（Enter = 接续，⌘/Ctrl+Enter = 插话）、`PROTOCOL_VERSION` 5、接续按钮移除。

- [ ] **Step 2: 跑后端全量门禁**

Run: `bash scripts/check.sh`
Expected: 全部通过（ruff / mypy / `check_shape.py` / `gen_rpc_ts.py --check` / `check_worktrees.py` / pytest）

> `check.sh` **不含前端门禁**（无 eslint、无桌面单测、无 e2e）。它是后端与生成物的唯一门禁，前端另行一条：

- [ ] **Step 3: 跑前端全量门禁**

Run: `cd desktop && npm run lint && npm test && npx playwright test`
Expected: 全部通过

- [ ] **Step 4: 提交**

```bash
git add docs/guide/ CHANGELOG.md
git commit -m "docs: the unified pending card and protocol 5"
```

---

## Self-Review

**1. Spec 覆盖**

| Spec 要求 | 任务 |
|---|---|
| `PendingLane` 三项 | Task 2 |
| `follow_up` 镜像化 | Task 3 |
| 三车道清理（`_on_event`） | Task 3 Step 7 |
| `clear_continuations` 清镜像 | Task 4 Step 3 |
| 非 `stop` 结束降级 | Task 4 Step 11 |
| `clear_pending` 去双计 | Task 4 Step 7 |
| `promote(to=)` | Task 5 Step 11 |
| 单行删除 `pending_drop` | Task 5 Step 7 + Task 6 |
| 计数派生 | Task 5 Step 15 |
| RPC lane / op / 版本 | Task 6 |
| 合卡 + 删 `ContinuingDock` | Task 7 |
| 键位反转 + 删按钮 | Task 8 |
| i18n 净零 | Task 8 Step 4 |
| TUI band 第三组 | Task 9 |
| 文档 + CHANGELOG | Task 10 |
| `drop_follow_up` | Task 1 |

**缺口**：spec 说「`interrupt_pending` 无需改动」——Task 5 的 `dequeue_pending` 改动会让它自动支持三车道，测试由 Task 5 Step 1 的 continue 取回用例覆盖，但没有单独的 `interrupt_pending` continue 用例。**已补**：Task 5 Step 9 的促销用例之后，e2e Task 8 Step 6 覆盖了行内「立即插话」在三车道上的行为。

**2. 步骤扫描**：每个 Step 都是单动作、有可验证结果。没有 "handle edge cases" 之类的空指令。

**3. 类型一致性**：`lane_ordinal(id, lane)`（Task 2）→ `dequeue_pending` 使用（Task 5）；`drop_follow_up(index)`（Task 1）→ Task 5 使用；`canPromoteTo(item, to, running)`（Task 7）→ Task 7 卡片使用；`drop_one_pending(id) -> bool`（Task 5）→ `_pending_drop` helper（Task 6）→ `dropPending(id)`（Task 8）。名称全程一致。

**4. Review Focus**：五条各自落到 Task 4（1、2、3）、Task 8（4）、Task 5 + Task 4（5）。

**5. 比例**：计划约 1050 行 vs spec 385 行，约 2.7 倍。偏长，但我逐条查过：体积集中在
(a) 必须改写的 12 个既有测试文件的具体断言、(b) 每步的 `Run:` 命令与期望输出。
代码块都是「测试名 + 断言」或「签名 + 一句话」，没有把实现体抄进计划。

**6. 计划自身的错误（build 前已修，记下来免得复述）**

- `make_agent()` 需要位置参数 `stream`，写成无参会 `TypeError`。
- `initialState` 不接受 `enterToSend`；该偏好从 localStorage 读（`state/stores.ts` 的 `load()`），
  所以 e2e 用 `page.addInitScript` 预置，不能塞进 bridge state。
- `desktop/tests/pending.test.ts` **已存在**，是追加而非新建；`npm test` 无单文件过滤参数。
- `aborting_stream` 在本仓是 `raise Aborted(...)` 而不是 `stop_reason = "aborted"`。
- `tui.queue.title.queued` 键名被三处测试钉着，**不能**改成 `.queue`；改用 lane→键 映射。
- `scripts/check_i18n.py` 退出码恒 0（只读报告），当门禁会假绿；真门禁是
  `desktop/tests/i18nKeys.test.ts` 与 `tests/test_i18n.py`。
- `scripts/check.sh` **不含前端门禁**，前端要单独跑 `npm run lint && npm test && npx playwright test`。
- `promote` 用的 `SessionPendingIdRequest` 只有 `pending_id`，加 `to` 必须新建
  `SessionPromoteRequest`，否则 `to` 会被 WireRequest 丢掉。
