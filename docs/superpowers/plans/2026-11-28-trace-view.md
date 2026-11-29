# Trace 视图（chat / trace 双 tab）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在对话栏加入 chat / trace 两个 tab，trace 页以 dsh Trajectory 的深度呈现事件账本 + 三车道时序总览。

**Architecture:** 后端只补三个采集点（毫秒时间戳、TTFT、工具墙钟起点）并把已有落盘记录经 `transcript` 的 `trace` 侧载荷透出；前端是纯投影——`project.ts` 把 `views + trace` 投影成 turn 分组，`timeline.ts` 把分组投影成三车道 span，视图层只消费这两个纯函数的输出，不持有可 drift 的状态。

**Tech Stack:** Python 3.11+（zenagent 后端）、React 18 + TypeScript + zustand（desktop）、Vite、pytest、`node --test`。

**Spec:** `docs/superpowers/specs/2026-11-28-trajectory-view-design.md`

## Global Constraints

- 单文件 800 行封顶（`scripts/check_architecture.py`，`DEFAULT_CAP = 800`）。dsh 那种 139KB 单文件在本仓不可接受。
- i18n 目录按**条目**计量；`desktop/src/i18n/messages*.ts` 每个 key 计 2 条目（双语同文件）。
- `desktop/src/rpc/wire.gen.ts` 是生成物，**绝不手改**；改 `zenagent/cli/rpc/protocol/_views.py` 或 `_chat.py` 后必须跑 `python3 scripts/gen_rpc_ts.py`，`--check` 在 `scripts/check.sh` 里。
- 不引入新依赖：虚拟化、手势全部手写。
- 时间戳一律毫秒（Integer 毫秒 epoch）。读入按量级归一：`> 1e11` 视为毫秒，否则乘 1000。
- `RECORD_VERSION` 保持 `1`，不升版本。
- chat tab 的行为在本特性前后**零变化**。

## Review Focus

- **老会话（秒级时间戳）**：归一到毫秒后低位全 0，同秒事件在时序图上重叠。期望：不重叠导致崩溃、不出现负数时长、不空屏。
- **缺失 TTFT 的消息**：老会话与部分 provider 不会有 `first_token_at`。期望：该记录画整段、不画 TTFT 段，而不是画一个 0 宽的假 TTFT。
- **缺失 `started_at` 的工具卡**：老会话回放时 `started_at` 为 `None`。期望：不画 span，账本行仍显示 `duration_ms`。
- **进行中的记录**：期望：显示开始标记，**不显示正在增长的耗时**。
- **重写过的会话**（undo/retry/compact/fork）：`keep_for_rewrite` 丢弃 `run_start`/`run_end`/`retry`。期望：账本退化为无 turn 骨架的平铺列表，而不是报错或错位分组。

---

## File Structure

**后端（Python）**

| 文件 | 职责 |
|---|---|
| `zenagent/types.py` | 消息 `timestamp` 改毫秒（含 `to_json`） |
| `zenagent/agent/loop.py` | 首个 delta 打 `first_token_at`；`tool_execution_start` 打 `started_at` |
| `zenagent/events.py` | `AgentEvent` 增 `first_token_at` / `started_at` 两个可选字段 |
| `zenagent/app/records.py` | 新增 `tool_start` 记录构造；`KINDS` / `keep_for_rewrite` 放行 |
| `zenagent/app/session_meta.py` | 落 `tool_start` |
| `zenagent/app/views.py` | `ToolCallView.started_at` 改墙钟；`MessageView` 透出 `first_token_at` |
| `zenagent/app/clock.py` | **新建**：`now_ms()` 与 `normalize_ms(value)` 两个纯函数，所有毫秒口径的唯一真源 |
| `zenagent/cli/rpc/protocol/_views.py` | `TracePayload` / `RunRecordWire` / `RetryRecordWire` 形状 |
| `zenagent/cli/rpc/protocol/_chat.py` | `transcript` OpSpec 增 `trace` 字段 |
| `zenagent/cli/rpc/ops_session.py` | `_transcript_result` 填充 `trace` |

**前端（TypeScript）**

| 文件 | 职责 |
|---|---|
| `desktop/src/rpc/clock.ts` | **新建**：`normalizeMs()`，与后端同口径 |
| `desktop/src/trace/project.ts` | **新建**：`views + trace → TrajectoryTurn[]` 纯函数 |
| `desktop/src/trace/timeline.ts` | **新建**：`TrajectoryTurn[] → TimelineModel` 纯函数，四种模式 |
| `desktop/src/state/viewMode.ts` | **新建**：`sessionPath → 'chat' \| 'trace'` zustand store |
| `desktop/src/ui/trace/ViewModeTabs.tsx` | **新建**：两个 tab 的切换条（两条渲染路径共用） |
| `desktop/src/ui/trace/TraceView.tsx` | **新建**：组合 toolbar + timeline + ledger |
| `desktop/src/ui/trace/TraceToolbar.tsx` | **新建**：模式开关 + 三级折叠 + 搜索 |
| `desktop/src/ui/trace/TraceTimeline.tsx` | **新建**：三车道总览 + 拖选/缩放/平移 |
| `desktop/src/ui/trace/TraceLedger.tsx` | **新建**：虚拟化行列表 |
| `desktop/src/ui/trace/TraceRow.tsx` | **新建**：单行 |
| `desktop/src/ui/trace/TraceInspector.tsx` | **新建**：右侧详情面板 |
| `desktop/src/ui/chat/ChatView.tsx` | 外层包 tab 条（单会话路径） |
| `desktop/src/ui/panes/PaneView.tsx` | 外层包 tab 条（分栏路径） |

---

### Task 1: 毫秒时钟的两个纯函数

**Files:**
- Create: `zenagent/app/clock.py`
- Test: `tests/test_app_clock.py`

**Interfaces:**
- Produces: `now_ms() -> int`；`normalize_ms(value: int | float | None) -> int | None`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_app_clock.py
import time

from zenagent.app.clock import normalize_ms, now_ms


def test_now_ms_is_millisecond_epoch():
    before = int(time.time() * 1000)
    value = now_ms()
    after = int(time.time() * 1000)
    assert before <= value <= after


def test_normalize_ms_passes_through_milliseconds():
    assert normalize_ms(1_764_300_000_123) == 1_764_300_000_123


def test_normalize_ms_scales_seconds():
    assert normalize_ms(1_764_300_000) == 1_764_300_000_000


def test_normalize_ms_none_stays_none():
    assert normalize_ms(None) is None


def test_normalize_ms_zero_stays_zero():
    assert normalize_ms(0) == 0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_app_clock.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'zenagent.app.clock'`

- [ ] **Step 3: Implement `clock.py`**

阈值取 `10**11`：秒级 epoch 要到公元 5138 年才会越过它，毫秒级在 1973 年就超过。

```python
"""Millisecond epoch — the one clock口径 every timestamp path shares.

Session files written before this module carry whole seconds (``int(time.time())``);
new ones carry milliseconds. ``normalize_ms`` makes the reader's job uniform:
one magnitude test, no version flags, no per-callsite branching.
"""

from __future__ import annotations

import time

__all__ = ["MILLISECOND_THRESHOLD", "normalize_ms", "now_ms"]

#: Above this a value is milliseconds; at or below it, seconds. Seconds would
#: not reach it until the year 5138, milliseconds passed it in 1973.
MILLISECOND_THRESHOLD = 10**11


def now_ms() -> int:
    """Current wall clock as integer milliseconds since the epoch."""
    return round(time.time() * 1000)


def normalize_ms(value: int | float | None) -> int | None:
    """Milliseconds for a stored timestamp, whatever precision wrote it."""
    if value is None:
        return None
    number = float(value)
    if number <= 0:
        return 0 if number == 0 else None
    return int(number) if number > MILLISECOND_THRESHOLD else int(number * 1000)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m pytest tests/test_app_clock.py -v`
Expected: 5 passed

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/clock.py tests/test_app_clock.py
git commit -m "feat(clock): millisecond epoch helpers with magnitude normalization"
```

---

### Task 2: 消息时间戳改毫秒

**Files:**
- Modify: `zenagent/types.py`（四个消息类的构造点由调用方传值；本文件只改类型注解与文档）
- Modify: `zenagent/agent/loop.py:164,197,345`
- Modify: `zenagent/agent/agent.py:305,319`
- Modify: `zenagent/providers/openai_completions.py:429`
- Modify: `zenagent/providers/openai_responses.py:190`
- Modify: `zenagent/providers/anthropic_messages.py:380`
- Modify: `zenagent/providers/registry.py:105`
- Modify: `zenagent/providers/google_generative_ai.py:218`
- Modify: `zenagent/app/compact.py:251,293`
- Modify: `zenagent/app/rewind.py:93`
- Modify: `zenagent/app/probes.py:90`
- Modify: `zenagent/app/btw.py:30`
- Modify: `zenagent/app/title.py:216`
- Modify: `zenagent/agent/session.py:488,526`
- Test: `tests/test_session.py`（新增一条）

**Interfaces:**
- Consumes: `zenagent.app.clock.now_ms`
- Produces: 所有 `Message.timestamp` 为毫秒

- [ ] **Step 1: Write the failing test**

```python
# tests/test_session.py — append this test
def test_message_timestamp_is_milliseconds(tmp_path):
    from zenagent.app.clock import MILLISECOND_THRESHOLD
    from zenagent.agent.session import Session
    from zenagent.types import UserMessage

    session = Session(tmp_path / "s.jsonl")
    session.append(UserMessage(content="hi", timestamp=1_764_300_000_123))
    loaded = session.load()
    assert loaded[0].timestamp > MILLISECOND_THRESHOLD
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_session.py::test_message_timestamp_is_milliseconds -v`
Expected: FAIL — 若 `Session.append` 尚未接毫秒，逐点改写前先确认 baseline 通过

- [ ] **Step 3: Replace every `int(time.time())` with `now_ms()`**

逐个文件把 `timestamp=int(time.time())` 换成 `timestamp=now_ms()`，并按需在导入区加
`from zenagent.app.clock import now_ms`。`session.py:488`（header `createdAt`）与
`:526`（`append_meta` 默认戳）同样处理。

`types.py` 里四个消息类的 `timestamp: int` 注解保持 `int` 不变（毫秒仍是 int），
但把 `SessionInfo` 之外的文档串里「unix seconds」改口为「unix milliseconds」。

- [ ] **Step 4: Run the full backend suite**

Run: `python3 -m pytest tests/ -x -q`
Expected: 全绿。若有测试断言了具体秒级时间戳，按其意图改为毫秒断言。

- [ ] **Step 5: Commit**

```bash
git add -A zenagent tests
git commit -m "feat(clock): write message timestamps in milliseconds"
```

---

### Task 3: `tool_start` 记录

**Files:**
- Modify: `zenagent/app/records.py:69-96`（新增常量、构造、`KINDS`、`keep_for_rewrite` 放行）
- Modify: `zenagent/app/session_meta.py:60-75`
- Test: `tests/test_app_records.py`

**Interfaces:**
- Consumes: `zenagent.app.clock.now_ms`
- Produces: `records.tool_start(call_id: str, tool_name: str, started_at: int) -> dict`；常量 `records.TOOL_START = "tool_start"`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_app_records.py — append
def test_tool_start_record_shape():
    from zenagent.app import records

    record = records.tool_start("c1", "bash", 1_764_300_000_123)
    assert record["type"] == "tool_start"
    assert record["call_id"] == "c1"
    assert record["tool_name"] == "bash"
    assert record["started_at"] == 1_764_300_000_123


def test_tool_start_is_known_and_survives_rewrite():
    from zenagent.app import records

    assert records.TOOL_START in records.KINDS
    keep = records.keep_for_rewrite()
    assert keep(records.tool_start("c1", "bash", 1)) is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_app_records.py -k tool_start -v`
Expected: FAIL with `AttributeError: module ... has no attribute 'tool_start'`

- [ ] **Step 3: Implement the record**

在 `records.py` 里：新增 `TOOL_START = "tool_start"`，加进 `KINDS`；加构造函数

```python
def tool_start(call_id: str, tool_name: str, started_at: int) -> dict:
    """One ``tool_start`` record: when the call began (wall clock, ms).

    Pairs with ``tool_end`` so a trace can draw the call's span after the fact;
    ``tool_end`` alone gives duration but no position on the clock.
    """
    return {
        "type": TOOL_START,
        "call_id": call_id,
        "tool_name": tool_name,
        "started_at": int(started_at),
    }
```

并在 `keep_for_rewrite` 里与 `TOOL_END` 同等放行：`if keep_tool_end and kind in (TOOL_END, TOOL_START): return True`。

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m pytest tests/test_app_records.py -k tool_start -v`
Expected: 2 passed

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/records.py tests/test_app_records.py
git commit -m "feat(records): tool_start record pairs with tool_end"
```

---

### Task 4: `AgentEvent` 的两个采集字段

**Files:**
- Modify: `zenagent/events.py:70-115`
- Modify: `zenagent/agent/loop.py:221-246`（turn_start 与首个 delta）
- Modify: `zenagent/agent/loop.py:279-295` 及 `355-365`（tool_execution_start 分支）
- Test: `tests/test_loop.py`（已有 loop 的 fake stream fixture）

**Interfaces:**
- Consumes: `zenagent.app.clock.now_ms`
- Produces: `AgentEvent.first_token_at: int | None`、`AgentEvent.started_at: int | None`

- [ ] **Step 1: Write the failing test**

```python
# 追加到 tests/test_loop.py（该文件已有 loop 的 fake stream fixture）
from zenagent.events import AgentEvent


def test_agent_event_new_fields_default_to_none():
    """Guard: old producers stay valid because both fields default to None."""
    event = AgentEvent(type="turn_start")
    assert event.first_token_at is None
    assert event.started_at is None
```

第二个测试用 `tests/test_loop.py` 里既有的 fake stream fixture，断言首个
`message_update` 之后的消息 `first_token_at` 非空，且不早于 `turn_start` 的
`started_at`。

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_loop.py -k agent_event_new_fields -v`
Expected: FAIL with `TypeError: __init__() got an unexpected keyword argument 'first_token_at'`

- [ ] **Step 3: Implement the fields and the two stamp points**

`events.py`：在 `AgentEvent` 里加

```python
    #: Wall clock (ms) of the first streamed delta for this message; None on
    #: `turn_start` and for providers that never stream before the terminal
    #: message. TTFT = first_token_at - the turn_start event's started_at.
    first_token_at: int | None = None
    #: Wall clock (ms) when a tool call began, attached to
    #: `tool_execution_start`. Replay needs an absolute clock: the live-only
    #: `ToolCallView.started_at` used to be monotonic and could not be stored.
    started_at: int | None = None
```

`loop.py`：在 `yield AgentEvent(type="turn_start")` 处补 `started_at=now_ms()`；
在 `if not saw_message_start:` 分支里补 `first_token_at=now_ms()`；在
`tool_execution_start` 的两处 yield 补 `started_at=now_ms()`。

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m pytest tests/test_loop.py -k agent_event_new_fields -v`
Expected: passed

- [ ] **Step 5: Commit**

```bash
git add zenagent/events.py zenagent/agent/loop.py tests/test_loop.py
git commit -m "feat(events): record first-token time and tool wall-clock start"
```

---

### Task 5: 把采集落进会话

**Files:**
- Modify: `zenagent/app/session_meta.py`（落 `tool_start`）
- Modify: `zenagent/app/views.py:625`（`started_at` 改墙钟）、`:660-670`（透出 `first_token_at`）
- Modify: `zenagent/app/views.py:71`（`MessageView` 加字段）
- Test: `tests/test_app_views.py`、`tests/test_app_session_meta.py`

**Interfaces:**
- Consumes: `events.AgentEvent.started_at` / `.first_token_at`
- Produces: `MessageView.first_token_at: int | None`；`ToolCallView.started_at` 为毫秒墙钟

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_app_session_meta.py — append
def test_tool_execution_start_writes_tool_start_record(session, recorder):
    from zenagent.events import AgentEvent

    recorder(AgentEvent(type="tool_execution_start", tool_call_id="c1",
                        tool_name="bash", args={}, started_at=1_764_300_000_123))
    starts = [r for r in session.records if r.get("type") == "tool_start"]
    assert len(starts) == 1
    assert starts[0]["started_at"] == 1_764_300_000_123
```

```python
# tests/test_app_views.py — append
def test_tool_card_started_at_is_wall_clock():
    from zenagent.app.views import TranscriptBuilder
    from zenagent.events import AgentEvent

    builder = TranscriptBuilder()
    builder.apply(AgentEvent(type="tool_execution_start", tool_call_id="c1",
                             tool_name="bash", args={}, started_at=1_764_300_000_123))
    card = builder.cards["c1"]
    assert card.started_at == 1_764_300_000_123
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m pytest tests/test_app_session_meta.py::test_tool_execution_start_writes_tool_start_record tests/test_app_views.py::test_tool_card_started_at_is_wall_clock -v`
Expected: FAIL（未写记录 / `started_at` 仍为 monotonic）

- [ ] **Step 3: Implement**

- `session_meta.py`：`__call__` 里加 `elif event.type == "tool_execution_start":` 分支，
  调 `records.tool_start(event.tool_call_id or "", event.tool_name or "", event.started_at or now_ms())`。
- `views.py:` `ToolCallView(started_at=event.started_at)` 替换 `time.monotonic()`；
  给 `MessageView` 加 `first_token_at: int | None = None`，在 `_apply_metadata` 里从
  `message` 透传（`AssistantMessage` 需相应加字段，见 Step 4 说明）。

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_app_session_meta.py tests/test_app_views.py -q`
Expected: 全绿

> 注：`AssistantMessage` 需要携带 `first_token_at` 才能经 `to_json` 回放。
> 做法与 `duration_ms` 完全一致（`types.py` 里加字段 + `to_json`/`from_json` 各一行），
> 由 Task 4 的 loop 在 `message_end` 前赋值。

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/session_meta.py zenagent/app/views.py zenagent/types.py tests
git commit -m "feat(trace): persist tool start and first-token timing"
```

---

### Task 6: `trace` 载荷的 wire 形状

**Files:**
- Modify: `zenagent/cli/rpc/protocol/_views.py`（新增三个 shape）
- Modify: `zenagent/cli/rpc/protocol/_chat.py:336-343`（`transcript` OpSpec 加字段）
- Regenerate: `desktop/src/rpc/wire.gen.ts`
- Test: `tests/test_rpc_protocol.py`（既有）+ `python3 scripts/gen_rpc_ts.py --check`

**Interfaces:**
- Produces: `TracePayload { runs: RunRecordWire[], retries: RetryRecordWire[], branches: BranchRecordWire[] }`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_rpc_protocol.py — append
def test_transcript_result_declares_trace_payload():
    from zenagent.cli.rpc import protocol

    fields = protocol.OPS["transcript"].result
    assert "trace" in fields
    assert fields["trace"].optional is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_rpc_protocol.py::test_transcript_result_declares_trace_payload -v`
Expected: FAIL with `KeyError: 'trace'`

- [ ] **Step 3: Declare the shapes and the field**

`_views.py` 里按现有 `shape(...)` 惯例加：

```python
        shape("RunRecordWire", {
            "started_at": Field(INT),
            "ended_at": Field(INT, optional=True, nullable=True),
            "duration_ms": Field(INT, optional=True, nullable=True),
            "termination": Field(STRING, optional=True, nullable=True),
            "turns": Field(INT, optional=True, nullable=True),
            "detail": Field(STRING, optional=True, nullable=True),
        }, doc="One run boundary from the session's run_start/run_end records."),
        shape("RetryRecordWire", {
            "timestamp": Field(INT),
            "attempt": Field(INT),
            "max_retries": Field(INT),
            "delay_ms": Field(INT),
            "error": Field(STRING),
            "model": Field(STRING),
        }, doc="One swallowed provider attempt."),
        shape("BranchRecordWire", {
            "timestamp": Field(INT),
            "cut": Field(INT),
            "skip": Field(INT, optional=True),
        }, doc="One durable rewind branch."),
        shape("TracePayload", {
            "runs": Field(list_of(ref("RunRecordWire"))),
            "retries": Field(list_of(ref("RetryRecordWire"))),
            "branches": Field(list_of(ref("BranchRecordWire"))),
        }, doc="Ledger skeleton records, passed through from the session file."),
```

`_chat.py` 的 `transcript` OpSpec 里，`compactions` 那行下面加：

```python
"trace": Field(ref("TracePayload"), optional=True),
```

- [ ] **Step 4: Regenerate and verify no drift**

Run: `python3 scripts/gen_rpc_ts.py && python3 scripts/gen_rpc_ts.py --check`
Expected: `--check` 无输出（exit 0）

- [ ] **Step 5: Run tests**

Run: `python3 -m pytest tests/test_rpc_protocol.py -q`
Expected: 全绿

- [ ] **Step 6: Commit**

```bash
git add zenagent/cli/rpc/protocol desktop/src/rpc/wire.gen.ts tests/test_rpc_protocol.py
git commit -m "feat(rpc): declare the transcript trace payload"
```

---

### Task 7: `transcript` 填充 `trace`

**Files:**
- Modify: `zenagent/cli/rpc/ops_session.py:100-145`
- Test: `tests/test_rpc_session_routing.py`

**Interfaces:**
- Consumes: `records.RunRecordWire` 形状（Task 6）
- Produces: 每个 `transcript` 结果都带 `trace`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_rpc_session_routing.py — append
async def test_transcript_result_includes_trace_payload(server):
    result = await server.handle({"id": 1, "method": "transcript", "params": {}})
    assert "trace" in result
    assert isinstance(result["trace"]["runs"], list)
```

（`server` fixture 用该文件已有的构造方式。）

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/test_rpc_session_routing.py::test_transcript_result_includes_trace_payload -v`
Expected: FAIL with `KeyError: 'trace'`

- [ ] **Step 3: Implement the pass-through**

在 `_transcript_result` 里，已有 `compactions` 收集的同一处：

```python
        trace = {"runs": [], "retries": [], "branches": []}
        if self.chat is not None:
            session = getattr(self.runtime, "session", None)
            if session is not None:
                trace = _trace_payload(session.records)
```

并新增模块级函数（同文件，靠近 `disk_transcript`）：

```python
def _trace_payload(records: list[dict]) -> dict:
    """The ledger's skeleton: run boundaries, retries, rewind branches.

    Not paged with the transcript — the skeleton has to line up with every
    row, so slicing it would misalign groups. These kinds are low-frequency
    (one run_start/run_end per run), so the whole set stays small.
    """
    from zenagent.app import records as rec
    from zenagent.app.clock import normalize_ms

    runs, retries, branches = [], [], []
    started_at: int | None = None
    for record in records:
        kind = rec.record_type(record)
        if kind == rec.RUN_START:
            started_at = normalize_ms(record.get("timestamp"))
        elif kind == rec.RUN_END:
            runs.append({
                "started_at": started_at or normalize_ms(record.get("timestamp")) or 0,
                "ended_at": normalize_ms(record.get("timestamp")),
                "duration_ms": record.get("duration_ms"),
                "termination": record.get("termination"),
                "turns": record.get("turns"),
                "detail": record.get("detail"),
            })
            started_at = None
        elif kind == rec.RETRY:
            retries.append({
                "timestamp": normalize_ms(record.get("timestamp")) or 0,
                "attempt": record.get("attempt", 0),
                "max_retries": record.get("max_retries", 0),
                "delay_ms": record.get("delay_ms", 0),
                "error": record.get("error", ""),
                "model": record.get("model", ""),
            })
        elif kind == rec.BRANCH:
            branches.append({
                "timestamp": normalize_ms(record.get("timestamp")) or 0,
                "cut": record.get("cut", 0),
                "skip": record.get("skip"),
            })
    return {"runs": runs, "retries": retries, "branches": branches}
```

`_transcript_result` 的返回字典里加 `"trace": trace`。

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_rpc_session_routing.py -q`
Expected: 全绿

- [ ] **Step 5: Commit**

```bash
git add zenagent/cli/rpc/ops_session.py tests/test_rpc_session_routing.py
git commit -m "feat(rpc): pass the trace skeleton through transcript"
```

---

### Task 8: 前端归一 + 投影纯函数

**Files:**
- Create: `desktop/src/rpc/clock.ts`
- Create: `desktop/src/trace/project.ts`
- Test: `desktop/tests/traceProject.test.ts`

**Interfaces:**
- Consumes: `MessageView` / `ToolCallView` / `DividerView`（`desktop/src/rpc/types.ts`）、`TracePayload`（`wire.gen.ts`）
- Produces:
  - `normalizeMs(value: number | null | undefined): number | null`
  - `projectTrajectory(input: { views: TranscriptView[]; trace?: TracePayload }): TrajectoryTurn[]`
  - `interface TrajectoryCell { index: number; kind: 'user'|'assistant'|'tool'|'notice'|'system'; id: string; text: string; startedAt: number | null; durationMs: number | null; isError: boolean; usage: MessageUsage | null; ttftMs: number | null; decodingMs: number | null; turn: number | null; step: number | null }`
  - `interface TrajectoryGroup { turn: number | null; cells: TrajectoryCell[] }`
  - `interface TrajectoryTurn { turn: number | null; groups: TrajectoryGroup[] }`

- [ ] **Step 1: Write the failing tests**

```ts
// desktop/tests/traceProject.test.ts
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { normalizeMs } from '../src/rpc/clock.ts'
import { projectTrajectory } from '../src/trace/project.ts'

test('normalizeMs passes milliseconds through', () => {
  assert.equal(normalizeMs(1_764_300_000_123), 1_764_300_000_123)
})

test('normalizeMs scales seconds', () => {
  assert.equal(normalizeMs(1_764_300_000), 1_764_300_000_000)
})

test('projectTrajectory keeps an empty session empty', () => {
  assert.deepEqual(projectTrajectory({ views: [] }), [])
})

test('projectTrajectory puts each record in index order', () => {
  const turns = projectTrajectory({
    views: [
      { kind: 'user', id: 'v1', text: 'hi', timestamp: 1_764_300_000_000 },
      { kind: 'tool', id: 'v2', call_id: 'c1', name: 'bash', args_preview: 'ls',
        args: {}, status: 'ok', is_error: false, result_text: '',
        duration_ms: 40, started_at: 1_764_300_000_500, kind_: undefined } as never,
    ],
  })
  assert.equal(turns.length, 1)
  assert.deepEqual(turns[0].groups[0].cells.map((c) => c.index), [0, 1])
})

test('projectTrajectory splits TTFT from decoding when both are known', () => {
  const turns = projectTrajectory({
    views: [
      { kind: 'assistant', id: 'v1', text: 'yo', timestamp: 1_764_300_001_000,
        duration_ms: 800, first_token_at: 1_764_300_000_200 } as never,
    ],
    trace: { runs: [{ started_at: 1_764_300_000_000 }], retries: [], branches: [] },
  })
  const cell = turns[0].groups[0].cells[0]
  assert.equal(cell.ttftMs, 200)
  assert.equal(cell.decodingMs, 800)
})

test('projectTrajectory leaves ttft null when the record has no first token', () => {
  const turns = projectTrajectory({
    views: [{ kind: 'assistant', id: 'v1', text: 'yo',
              timestamp: 1_764_300_001_000, duration_ms: 800 } as never],
  })
  assert.equal(turns[0].groups[0].cells[0].ttftMs, null)
})
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd desktop && node --test tests/traceProject.test.ts`
Expected: FAIL — `Cannot find module '../src/rpc/clock.ts'`

- [ ] **Step 3: Implement `clock.ts` and `project.ts`**

`clock.ts` 与后端 `clock.py` 同口径（同一阈值常数 `1e11`）。

`project.ts` 是纯函数：遍历 `views`，每条产出一个 cell；`turn` 来自 `trace.runs`
（用 `started_at <= cell.startedAt` 的最后一个 run 定 turn 序号），`ttftMs` =
`first_token_at - run.started_at` 且两点都存在时才算，否则 `null`；`decodingMs` =
`duration_ms - ttftMs`。**不做任何跨调用累积**——这是反目标的落点。

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd desktop && node --test tests/traceProject.test.ts`
Expected: 6 passed

- [ ] **Step 5: Commit**

```bash
git add desktop/src/rpc/clock.ts desktop/src/trace/project.ts desktop/tests/traceProject.test.ts
git commit -m "feat(trace): millisecond normalization and the projection pure functions"
```

---

### Task 9: 时间轴投影纯函数

**Files:**
- Create: `desktop/src/trace/timeline.ts`
- Test: `desktop/tests/traceTimeline.test.ts`

**Interfaces:**
- Consumes: `TrajectoryTurn[]`（Task 8）
- Produces:
  - `type TimelineMode = 'sequence' | 'duration' | 'time' | 'actual'`
  - `deriveTimeline(turns: TrajectoryTurn[], mode?: TimelineMode): TimelineModel | null`
  - `interface TimelineSpan { index: number; start: number; end: number; lane: 0|1|2; kind: string; isError: boolean }`
  - `interface TimelineModel { start: number; end: number; spans: TimelineSpan[] }`
  - `focusIndexes(turns: TrajectoryTurn[], range: {start:number; end:number}, mode?: TimelineMode): Set<number>`

- [ ] **Step 1: Write the failing tests**

```ts
// desktop/tests/traceTimeline.test.ts
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { deriveTimeline, focusIndexes } from '../src/trace/timeline.ts'

function cell(index: number, startedAt: number | null, durationMs: number | null) {
  return { index, kind: 'tool' as const, id: `v${index}`, text: '', startedAt,
           durationMs, isError: false, usage: null, ttftMs: null, decodingMs: null,
           turn: 1, step: 1 }
}

test('deriveTimeline returns null for an empty ledger', () => {
  assert.equal(deriveTimeline([]), null)
})

test('sequence mode gives every record an equal slot', () => {
  const model = deriveTimeline([{ turn: 1, groups: [{ turn: 1,
    cells: [cell(0, 1_000, 10), cell(1, 2_000, 999)] }] }], 'sequence')
  assert.equal(model!.spans.length, 2)
  assert.equal(model!.spans[0].end - model!.spans[0].start, 1)
})

test('duration mode scales a span by its recorded duration', () => {
  const model = deriveTimeline([{ turn: 1, groups: [{ turn: 1,
    cells: [cell(0, 1_000, 10), cell(1, 2_000, 100)] }] }], 'duration')
  const [a, b] = model!.spans
  assert.ok(b.end - b.start > a.end - a.start)
})

test('a record with no start time gets no span', () => {
  const model = deriveTimeline([{ turn: 1, groups: [{ turn: 1,
    cells: [cell(0, null, 50)] }] }], 'time')
  assert.equal(model, null)
})

test('focusIndexes selects records overlapping the range', () => {
  const turns = [{ turn: 1, groups: [{ turn: 1,
    cells: [cell(0, 1_000, 100), cell(1, 5_000, 100)] }] }]
  const model = deriveTimeline(turns, 'time')!
  const picked = focusIndexes(turns, { start: model.start, end: model.start + 50 }, 'time')
  assert.deepEqual([...picked], [0])
})
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd desktop && node --test tests/traceTimeline.test.ts`
Expected: FAIL — module not found

- [ ] **Step 3: Implement `timeline.ts`**

四种模式照 dsh：`sequence` 等宽按序；`duration` 起点等距、宽度按时长；`time`
真实起点、压缩空闲；`actual` 真实起点含空闲。`focusIndexes` = 「任一时刻落在区间内」。

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd desktop && node --test tests/traceTimeline.test.ts`
Expected: 5 passed

- [ ] **Step 5: Commit**

```bash
git add desktop/src/trace/timeline.ts desktop/tests/traceTimeline.test.ts
git commit -m "feat(trace): timeline projection with four dsh modes"
```

---

### Task 10: tab 状态与 tab 条

**Files:**
- Create: `desktop/src/state/viewMode.ts`
- Create: `desktop/src/ui/trace/ViewModeTabs.tsx` + `.module.css`
- Modify: `desktop/src/i18n/messages.ts`（加 `trace.tab.chat` / `trace.tab.trace` 两条）
- Test: `desktop/tests/viewMode.test.ts`

**Interfaces:**
- Produces: `useViewModeStore` 带 `mode(path: string): ViewMode`、`setMode(path: string, mode: ViewMode): void`；`ViewMode = 'chat' | 'trace'`

- [ ] **Step 1: Write the failing test**

```ts
// desktop/tests/viewMode.test.ts
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { useViewModeStore } from '../src/state/viewMode.ts'

test('an unvisited session defaults to chat', () => {
  assert.equal(useViewModeStore.getState().mode('/a.jsonl'), 'chat')
})

test('the mode is remembered per session', () => {
  const store = useViewModeStore.getState()
  store.setMode('/a.jsonl', 'trace')
  assert.equal(useViewModeStore.getState().mode('/a.jsonl'), 'trace')
  assert.equal(useViewModeStore.getState().mode('/b.jsonl'), 'chat')
})
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd desktop && node --test tests/viewMode.test.ts`
Expected: FAIL — module not found

- [ ] **Step 3: Implement the store and the tabs**

zustand store，`Record<string, ViewMode>` 作 state，`mode()` 缺省返回 `'chat'`。

`ViewModeTabs.tsx`：两个 `role="tab"` 按钮，`aria-selected`，窄宽度下只留图标
（用 `container` 查询或 `data-narrow` 传入）。i18n 两条 key 同时补 en/zh。

- [ ] **Step 4: Run tests and the i18n guard**

Run: `cd desktop && node --test tests/viewMode.test.ts && node --test tests/i18nKeys.test.ts`
Expected: 全绿

- [ ] **Step 5: Commit**

```bash
git add desktop/src/state/viewMode.ts desktop/src/ui/trace desktop/src/i18n desktop/tests/viewMode.test.ts
git commit -m "feat(trace): per-session chat/trace tab state and the tab strip"
```

---

### Task 11: `TraceLedger` 与 `TraceRow`

**Files:**
- Create: `desktop/src/ui/trace/TraceLedger.tsx` + `.module.css`
- Create: `desktop/src/ui/trace/TraceRow.tsx` + `.module.css`
- Test: `desktop/tests/traceLedger.test.ts`

**Interfaces:**
- Consumes: `TrajectoryTurn[]`（Task 8）
- Produces: `flattenTurns(turns: TrajectoryTurn[], options: { collapsedTurns: Set<number|null>; collapsedCalls: Set<string> }): FlatRow[]`

- [ ] **Step 1: Write the failing test**

```ts
// desktop/tests/traceLedger.test.ts
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { flattenTurns } from '../src/ui/trace/TraceLedger.tsx'

test('a collapsed turn hides its rows but keeps the header', () => {
  const turns = [{ turn: 1, groups: [{ turn: 1, cells: [
    { index: 0, kind: 'tool' as const, id: 'v1', text: 'a', startedAt: 1,
      durationMs: 1, isError: false, usage: null, ttftMs: null, decodingMs: null,
      turn: 1, step: 1 }] }] }]
  const rows = flattenTurns(turns, { collapsedTurns: new Set([1]), collapsedCalls: new Set() })
  assert.equal(rows.filter((r) => r.kind === 'header').length, 1)
  assert.equal(rows.filter((r) => r.kind === 'cell').length, 0)
})
```

- [ ] **Step 2: Run it, expect failure**

Run: `cd desktop && node --test tests/traceLedger.test.ts`
Expected: FAIL — module not found

- [ ] **Step 3: Implement**

`flattenTurns` 纯函数产出扁平行数组（header 行 + cell 行），供虚拟化消费。
`TraceLedger` 用手写窗口化（照 `transcriptWindow.ts` 的 15/60/40 惯例），
`TraceRow` 渲染 `#index + 类型标签 + 截断正文 + 耗时`。

- [ ] **Step 4: Run it, expect pass**

Run: `cd desktop && node --test tests/traceLedger.test.ts`
Expected: passed

- [ ] **Step 5: Commit**

```bash
git add desktop/src/ui/trace/TraceLedger.tsx desktop/src/ui/trace/TraceRow.tsx desktop/tests/traceLedger.test.ts
git commit -m "feat(trace): virtualized ledger and rows"
```

---

### Task 12: `TraceTimeline` 组件

**Files:**
- Create: `desktop/src/ui/trace/TraceTimeline.tsx` + `.module.css`

**Interfaces:**
- Consumes: `deriveTimeline`（Task 9）
- Produces: 组件 props `{ model: TimelineModel | null; mode: TimelineMode; range: {start:number;end:number} | null; onRangeChange(r): void; onRecordSelect(index: number): void }`

- [ ] **Step 1: Implement the 50px three-lane plot**

三条车道（input / model / tools）绝对定位 span；指针手势：左键拖选区间、
滚轮缩放域、右键拖拽平移、右键单击清除；点击 span 选中对应行；点击空白聚焦最近行。
`data-timeline-record-index` 挂在 span 上供命中测试。

- [ ] **Step 2: Verify it builds**

Run: `cd desktop && pnpm build`
Expected: 类型检查通过，无输出错误

- [ ] **Step 3: Commit**

```bash
git add desktop/src/ui/trace/TraceTimeline.tsx desktop/src/ui/trace/TraceTimeline.module.css
git commit -m "feat(trace): three-lane timing overview with drag/zoom/pan"
```

---

### Task 13: `TraceToolbar` 与 `TraceInspector`

**Files:**
- Create: `desktop/src/ui/trace/TraceToolbar.tsx` + `.module.css`
- Create: `desktop/src/ui/trace/TraceInspector.tsx` + `.module.css`

**Interfaces:**
- Produces: `TraceToolbar` props `{ mode, onModeChange, collapsedTurns, onToggleAllTurns, collapsedCalls, onToggleAllCalls, query, onQueryChange }`；`TraceInspector` props `{ cell: TrajectoryCell | null; onClose(): void }`

- [ ] **Step 1: Implement both**

Toolbar：四个模式按钮（`aria-pressed`）+ 两个折叠开关 + 搜索框。
Inspector：token / duration / input / output / timing 分页；`cell` 为 `null` 时不渲染。

- [ ] **Step 2: Verify it builds**

Run: `cd desktop && pnpm build`
Expected: 通过

- [ ] **Step 3: Commit**

```bash
git add desktop/src/ui/trace/TraceToolbar.tsx desktop/src/ui/trace/TraceInspector.tsx \
  desktop/src/ui/trace/TraceToolbar.module.css desktop/src/ui/trace/TraceInspector.module.css
git commit -m "feat(trace): toolbar and record inspector"
```

---

### Task 14: `TraceView` 组合

**Files:**
- Create: `desktop/src/ui/trace/TraceView.tsx` + `.module.css`

**Interfaces:**
- Consumes: 前面全部前端单元
- Produces: `<TraceView sessionPath={string} />`

- [ ] **Step 1: Compose it**

读 `useChatStore` 的节点（已有快照）+ `trace` 载荷 → `projectTrajectory` →
`deriveTimeline` → 渲染 toolbar / timeline / ledger / inspector，持有选中区间、
折叠集合、选中行这些**视图局部**状态。

- [ ] **Step 2: Verify it builds**

Run: `cd desktop && pnpm build`
Expected: 通过

- [ ] **Step 3: Commit**

```bash
git add desktop/src/ui/trace/TraceView.tsx desktop/src/ui/trace/TraceView.module.css
git commit -m "feat(trace): compose the trajectory view"
```

---

### Task 15: 挂到两条渲染路径

**Files:**
- Modify: `desktop/src/ui/chat/ChatView.tsx`（外层包 `ViewModeTabs`，按 `viewMode` 切换）
- Modify: `desktop/src/ui/panes/PaneView.tsx`
- Modify: `desktop/src/state/chatStore.ts:279,298`（`timestamp` 过 `normalizeMs`）
- Test: `desktop/e2e/trace-tab.spec.ts`（新建）

**Interfaces:**
- Consumes: `useViewModeStore`（Task 10）、`TraceView`（Task 14）

- [ ] **Step 1: Write the failing e2e**

```ts
// desktop/e2e/trace-tab.spec.ts
import { test, expect } from '@playwright/test'
import { boot, initialState } from './harness'

test('the conversation has chat and trace tabs', async ({ page }) => {
  await boot(page, initialState)
  await expect(page.getByRole('tab', { name: /chat/i })).toBeVisible()
  await expect(page.getByRole('tab', { name: /trace/i })).toBeVisible()
})

test('switching to trace paints the ledger', async ({ page }) => {
  await boot(page, initialState)
  await page.getByRole('tab', { name: /trace/i }).click()
  await expect(page.locator('[data-trace-ledger]')).toBeVisible()
})
```

用共享 harness 的 `boot()`（它预置脚本化 bridge 并等 topbar 就位）而不是裸
`page.goto('/')`——见 `desktop/e2e/harness.ts`。

- [ ] **Step 2: Run it, expect failure**

Run: `cd desktop && pnpm e2e trace-tab`
Expected: FAIL — 没有 tab

- [ ] **Step 3: Wire both paths**

`ChatView` 与 `PaneView` 各自按 `useViewModeStore.mode(sessionPath)` 在
`ChatView`/`TraceView` 之间切换，`ViewModeTabs` 放两者之上。
`chatStore` 的 `timestamp` 在 `buildNodes` 入口统一过 `normalizeMs`。

- [ ] **Step 4: Run it, expect pass**

Run: `cd desktop && pnpm e2e trace-tab`
Expected: 2 passed

- [ ] **Step 5: Commit**

```bash
git add desktop/src/ui/chat/ChatView.tsx desktop/src/ui/panes/PaneView.tsx \
  desktop/src/state/chatStore.ts desktop/e2e/trace-tab.spec.ts
git commit -m "feat(trace): chat/trace tabs on both single and split layouts"
```

---

### Task 16: 全量门禁

**Files:** 无新增；修所有门禁报出的问题。

- [ ] **Step 1: Run every gate**

```bash
cd /Users/mac/zen-agent
python3 -m pytest tests/ -q
python3 scripts/check_architecture.py
python3 scripts/check_i18n.py
python3 scripts/gen_rpc_ts.py --check
cd desktop && pnpm build && node --test tests/*.test.ts && pnpm lint:tokens && pnpm lint:motion
```

Expected: 全绿

- [ ] **Step 2: Fix anything red, then commit**

```bash
git add -A
git commit -m "chore(trace): pass every repository gate"
```

---

## Self-Review

**Spec coverage:** 毫秒（Task 1-2）、TTFT + 工具起点（Task 4-5）、`tool_start`（Task 3）、
trace 载荷（Task 6-7）、前端归一 + 投影（Task 8）、四种模式（Task 9）、tab（Task 10, 15）、
账本/行（Task 11）、时序图（Task 12）、工具栏/检查器（Task 13）、组合（Task 14）、
门禁（Task 16）。设计里的「已知降级」五条全部对应 Review Focus 的五条，各自在
Task 9（缺起点、缺 TTFT）与 Task 11（重写过的会话）有测试。

**比例：** 计划正文短于规格正文，代码块只出现在签名与断言处。
