# Core Usage 监控与桌面端 Usage 页面实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 `zenagent` core 建立面向下游计费的统一 LLM Usage 监控机制与按月分片本地账本，通过 Host 级 RPC 暴露统计数据，并在桌面端引入按需打包的 `echarts` 通用封装与 Settings「使用统计 / Usage」页面。

**Architecture:** 所有 LLM 调用均汇聚于 `zenagent/providers/registry.py` 的 `safe_stream`，在终态统一构造不可变 `UsageRecord` 并结合 `contextvars` 归属上下文派发给已注册的 `UsageSink`；Zen Agent 自身通过按月 JSONL 账本持久化并在首次查询时幂等回填历史会话，由 Host 级 `usage_stats` RPC 异步聚合返回给桌面端懒加载的 `UsageSettings` 页面及主题感知 `<EChart />` 组件渲染。

**Tech Stack:** Python 3.11+ (`contextvars`, `asyncio`, `dataclasses`, `pytest`), React 18 + TypeScript + CSS Modules, `echarts` (`echarts/core` 按需导入), Node test runner (`node --test`).

**Spec:** [docs/superpowers/specs/2026-12-08-usage-tracking-design.md](file:///Users/mac/zen-agent/docs/superpowers/specs/2026-12-08-usage-tracking-design.md)

## Global Constraints

- **监控异常零侵入**：任何 `UsageSink` 异常、磁盘 IO 失败或账本损坏行都必须隔离吞掉（仅 warning 日志），绝不中断 `safe_stream` 或主对话。
- **不改现有契约**：`AssistantMessage` 会话 `.jsonl` 格式不变；现有 `_chat.py` 会话级 `usage` op、`zenagent usage` CLI 及 TUI `/usage` 行为与单测保持兼容不变。
- **不做时长与套餐**：本期不统计或展示 `duration_ms`、TTFT、“最长聊天时长”或“个人套餐”。
- **按需引入 ECharts**：桌面端仅从 `echarts/core` 按需导入所需图表/组件/渲染器，不导入全量 `echarts`。
- **Lumen 样式规范**：桌面端新增 CSS 全部使用 `desktop/src/styles/tokens.css` 变量，必须通过 `npm run lint`、`lint:tokens`、`lint:radius`、`lint:scales`、`lint:motion`、`lint:refs`。
- **中英文双语一致**：`desktop/src/i18n/messages-settings.ts` 中英文 key 必须严格镜像。

## Review Focus

1. **实时写入后才首次打开 Usage 页导致双倍统计**：账本在启动时已开始实时写入，数日后首次查询触发历史回填，必须以账本最早非 backfill 实时记录的 `timestamp_ms` 为截断线且在边界去重（Task 3 单测锁定）。
2. **异步多用户并发与子代理协程串标签**：两个并发协程分别处于不同 `usage_scope(user_id=...)` 且各自派生子任务，必须互不污染归属标签（Task 1 单测锁定）。
3. **网络重试产生大量全 0 噪音记录 vs 中途断流保留真实消耗**：`stop_reason in ("error", "aborted")` 且全 0 token/cost 时不派发；但断流前已有非零 token 消耗时必须正常派发（Task 2 单测锁定）。
4. **未打开任何项目/会话时打开 Settings → Usage**：`usage_stats` 必须作为 Host 级 op 无需活跃会话槽即可正常返回数据（Task 4 单测锁定）。
5. **账本损坏行与空账本场景**：账本目录不存在、为空或包含截断 JSON 行时，后端聚合与前端展示均不得崩溃，且连续天数严格按本地自然日计算（Task 3 & Task 6 单测锁定）。

---

## File Structure

- **Create**: `zenagent/usage_hook.py` — `UsageRecord`、`usage_scope`、`current_usage_context`、`register_usage_sink`、`emit_usage`、`clear_usage_sinks`。
- **Modify**: `zenagent/__init__.py` — 导出 `UsageRecord`、`UsageSink`、`register_usage_sink`、`usage_scope`。
- **Modify**: `zenagent/providers/registry.py` — 在 `safe_stream` 终态调用 `emit_usage`。
- **Modify**: `zenagent/agent/loop.py`, `zenagent/agent/subagents_runtime.py`, `zenagent/app/compact.py`, `zenagent/app/title.py`, `zenagent/app/btw.py`, `zenagent/app/goal_verifier.py`, `zenagent/llm_hints.py`, `zenagent/app/probes.py` — 包裹 `usage_scope(source=...)`。
- **Create**: `zenagent/usage_ledger.py` — `JsonlUsageLedger`、`default_usage_dir`、`ensure_default_ledger_registered`、`backfill_from_sessions`、`aggregate_usage_stats`。
- **Modify**: `zenagent/app/runtime_assembly.py` — runtime 启动时幂等挂载默认本地账本。
- **Modify**: `zenagent/cli/rpc/protocol/_host.py`, `zenagent/cli/rpc/host.py`, `desktop/src/rpc/wire.gen.ts` — 新增 Host 级 `usage_stats` op 与 TS 线类型生成。
- **Modify**: `desktop/src/dev/bridgeSettings.ts`, `desktop/src/dev/bridge.ts` — dev 模式下 mock `usage_stats`。
- **Modify**: `desktop/package.json` — 新增 `echarts` 依赖。
- **Create**: `desktop/src/ui/charts/EChart.tsx`, `desktop/src/ui/charts/chartTheme.ts` — 主题感知通用 `<EChart />` 组件与 CSS token 读取工具。
- **Create**: `desktop/src/ui/pages/usageModel.ts` — Token 格式化、热力图网格与 3 模式色阶、7/30 日趋势序列与模型明细纯计算逻辑。
- **Create**: `desktop/src/ui/pages/UsageSettings.tsx`, `desktop/src/ui/pages/UsageSettings.module.css` — Settings「使用统计 / Usage」页面。
- **Modify**: `desktop/src/ui/pages/settingsNav.tsx`, `desktop/src/ui/pages/SettingsPage.tsx`, `desktop/src/i18n/messages-settings.ts` — 注册导航、懒加载页面与双语文案。

---

### Task 1: Core Usage Hook 与协程级归属上下文

**Files:**
- Create: `zenagent/usage_hook.py`
- Modify: `zenagent/__init__.py`
- Test: `tests/test_usage_hook.py`

**Interfaces:**
- Consumes: `zenagent.types.AssistantMessage`
- Produces:
  - `UsageRecord` (frozen dataclass: `timestamp_ms`, `provider`, `model`, `input`, `output`, `cache_read`, `cache_write`, `reasoning`, `cost_input`, `cost_output`, `cost_cache_read`, `cost_cache_write`, `cost_total`, `stop_reason`, `session_id`, `source`, `tags`, 含 `to_json()` / `from_json()` 及 `total_tokens` property)
  - `UsageSink = Callable[[UsageRecord], Awaitable[None] | None]`
  - `usage_scope(*, source: str | None = None, session_id: str | None = None, **tags: str) -> ContextManager[None]`
  - `register_usage_sink(sink: UsageSink) -> Callable[[], None]`
  - `emit_usage(message: AssistantMessage, *, session_id: str | None = None) -> Awaitable[bool]`
  - `clear_usage_sinks() -> None`

- [ ] **Step 1: Write the failing tests in `tests/test_usage_hook.py`**

```python
import asyncio
import pytest
from zenagent.types import AssistantMessage, Cost, Usage
from zenagent.usage_hook import (
    UsageRecord,
    clear_usage_sinks,
    emit_usage,
    register_usage_sink,
    usage_scope,
)

@pytest.fixture(autouse=True)
def _clean_sinks():
    clear_usage_sinks()
    yield
    clear_usage_sinks()

def _msg(input_t=10, output_t=5, stop_reason="stop", cost=0.01):
    return AssistantMessage(
        content=[],
        provider="openai",
        model="gpt-4o",
        usage=Usage(input=input_t, output=output_t, cost=Cost(total=cost)),
        stop_reason=stop_reason,
        timestamp=1_700_000_000_000,
    )

@pytest.mark.asyncio
async def test_scope_nesting_and_concurrent_isolation():
    seen: list[UsageRecord] = []
    register_usage_sink(seen.append)

    async def worker(uid: str):
        with usage_scope(source="agent", user_id=uid, project="p1"):
            await asyncio.sleep(0.01)
            with usage_scope(source="subagent", step="2"):
                await emit_usage(_msg(), session_id=f"s-{uid}")

    await asyncio.gather(worker("u1"), worker("u2"))
    by_user = {r.tags["user_id"]: r for r in seen}
    assert set(by_user) == {"u1", "u2"}
    assert by_user["u1"].source == "subagent"
    assert by_user["u1"].tags == {"user_id": "u1", "project": "p1", "step": "2"}
    assert by_user["u2"].session_id == "s-u2"

@pytest.mark.asyncio
async def test_sink_exception_is_isolated_and_async_sink_runs():
    seen: list[UsageRecord] = []

    def bad_sink(_r: UsageRecord) -> None:
        raise RuntimeError("boom")

    async def good_sink(r: UsageRecord) -> None:
        await asyncio.sleep(0)
        seen.append(r)

    unreg = register_usage_sink(bad_sink)
    register_usage_sink(good_sink)
    emitted = await emit_usage(_msg())
    assert emitted is True
    assert len(seen) == 1
    unreg()

@pytest.mark.asyncio
async def test_zero_token_error_is_skipped_but_partial_error_is_emitted():
    seen: list[UsageRecord] = []
    register_usage_sink(seen.append)
    assert await emit_usage(_msg(input_t=0, output_t=0, stop_reason="error", cost=0.0)) is False
    assert await emit_usage(_msg(input_t=12, output_t=0, stop_reason="aborted", cost=0.0)) is True
    assert len(seen) == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_usage_hook.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'zenagent.usage_hook'`

- [ ] **Step 3: Implement `zenagent/usage_hook.py` and export from `zenagent/__init__.py`**

在 `zenagent/usage_hook.py` 实现 `UsageRecord`（`to_json`/`from_json` 容错解析）、基于 `contextvars.ContextVar` 的 `usage_scope`（合并 `tags`，覆写显式传入的 `source`/`session_id`）、`register_usage_sink`（返回幂等注销函数）、`emit_usage`（按零 token error/aborted 规则过滤、逐一调用同步/异步 sink 并在 `try/except Exception` 中记录 warning 隔离异常）和 `clear_usage_sinks`。在 `zenagent/__init__.py` 导出 `UsageRecord`、`UsageSink`、`register_usage_sink`、`usage_scope`。

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_usage_hook.py -v`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add zenagent/usage_hook.py zenagent/__init__.py tests/test_usage_hook.py
git commit -m "feat(usage): add core usage hook and contextvars scope"
```

---

### Task 2: `safe_stream` 统一埋点与内置调用点 `source` 标注

**Files:**
- Modify: `zenagent/providers/registry.py:128-166`
- Modify: `zenagent/agent/loop.py` (`source="agent"`)
- Modify: `zenagent/agent/subagents_runtime.py` (`source="subagent"`)
- Modify: `zenagent/app/compact.py` (`source="compact"`)
- Modify: `zenagent/app/title.py` (`source="title"`)
- Modify: `zenagent/app/btw.py` (`source="btw"`)
- Modify: `zenagent/app/goal_verifier.py` (`source="goal_verifier"`)
- Modify: `zenagent/llm_hints.py` (`source="llm_hints"`)
- Modify: `zenagent/app/probes.py` (`source="probe"`)
- Test: `tests/test_usage_stream_hook.py`

**Interfaces:**
- Consumes: `zenagent.usage_hook.emit_usage`, `zenagent.usage_hook.usage_scope`
- Produces: `safe_stream` 在每个终态事件（正常 `done`/`error` 或异常兜底 `_terminal_error`）自动触发一次 `emit_usage(terminal.partial, session_id=options.session_id)`。

- [ ] **Step 1: Write the failing tests in `tests/test_usage_stream_hook.py`**

```python
import pytest
from zenagent.events import Aborted, AssistantEvent
from zenagent.providers.catalog import Model
from zenagent.providers.registry import safe_stream
from zenagent.providers.stream_options import StreamOptions
from zenagent.types import AssistantMessage, Usage
from zenagent.usage_hook import clear_usage_sinks, register_usage_sink, usage_scope

@pytest.fixture(autouse=True)
def _clean():
    clear_usage_sinks()
    yield
    clear_usage_sinks()

def _model():
    return Model(id="demo-model", name="Demo", api="openai-completions", provider="openai", base_url="http://x", context_window=8192, max_tokens=1024)

@pytest.mark.asyncio
async def test_safe_stream_emits_once_on_done_with_scope():
    seen = []
    register_usage_sink(seen.append)

    async def fake_stream(model, messages, tools, options):
        msg = AssistantMessage(content=[], provider=model.provider, model=model.id, usage=Usage(input=100, output=40), stop_reason="stop", timestamp=1_700_000_000_000)
        yield AssistantEvent(type="done", partial=msg, reason="stop")

    with usage_scope(source="compact", user_id="u9"):
        events = [e async for e in safe_stream(fake_stream, _model(), [], [], StreamOptions(session_id="sess-1"))]

    assert len(events) == 1
    assert len(seen) == 1
    assert seen[0].source == "compact"
    assert seen[0].session_id == "sess-1"
    assert seen[0].tags["user_id"] == "u9"
    assert seen[0].input == 100 and seen[0].output == 40

@pytest.mark.asyncio
async def test_safe_stream_skips_zero_token_exception_but_records_partial_abort():
    seen = []
    register_usage_sink(seen.append)

    async def boom_stream(model, messages, tools, options):
        raise ConnectionError("reset")
        yield  # pragma: no cover

    async def partial_abort_stream(model, messages, tools, options):
        msg = AssistantMessage(content=[], provider=model.provider, model=model.id, usage=Usage(input=50, output=10), stop_reason="pending", timestamp=1_700_000_000_000)
        yield AssistantEvent(type="text_delta", partial=msg, delta="hi")
        raise Aborted("cancelled")

    _ = [e async for e in safe_stream(boom_stream, _model(), [], [], StreamOptions())]
    _ = [e async for e in safe_stream(partial_abort_stream, _model(), [], [], StreamOptions())]
    assert len(seen) == 1
    assert seen[0].stop_reason == "aborted"
    assert seen[0].input == 50
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_usage_stream_hook.py -v`
Expected: FAIL with `assert len(seen) == 1` (0 == 1)

- [ ] **Step 3: Wire `emit_usage` in `safe_stream` and wrap built-in callers with `usage_scope`**

在 `zenagent/providers/registry.py` 的 `safe_stream` 中，于终态 `event` 产生时以及 `Aborted` / `Exception` 构造 `_terminal_error` 后（`yield` 前）调用 `await emit_usage(terminal_event.partial, session_id=options.session_id)`。在 `loop.py`、`subagents_runtime.py`、`compact.py`、`title.py`、`btw.py`、`goal_verifier.py`、`llm_hints.py`、`probes.py` 调用 `safe_stream` 或 `agent_loop` 的位置包裹对应的 `usage_scope(source=...)`（注意 `subagents_runtime.py` 需在内层覆写 `source="subagent"`，避免被 `loop.py` 的 `"agent"` 覆盖——做法是 `loop.py` 仅当当前上下文 `source == "unknown"` 时设为 `"agent"`）。

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_usage_stream_hook.py tests/test_retry.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/providers/registry.py zenagent/agent/loop.py zenagent/agent/subagents_runtime.py zenagent/app/compact.py zenagent/app/title.py zenagent/app/btw.py zenagent/app/goal_verifier.py zenagent/llm_hints.py zenagent/app/probes.py tests/test_usage_stream_hook.py
git commit -m "feat(usage): emit usage records from safe_stream and tag built-in sources"
```

---

### Task 3: 按月分片 JSONL 本地账本、幂等回填与聚合引擎

**Files:**
- Create: `zenagent/usage_ledger.py`
- Modify: `zenagent/app/runtime_assembly.py`
- Test: `tests/test_usage_ledger.py`

**Interfaces:**
- Consumes: `zenagent.usage_hook.UsageRecord`, `zenagent.usage_hook.register_usage_sink`, `zenagent.usage.session_paths`
- Produces:
  - `default_usage_dir() -> Path`（默认 `~/.zenagent/usage`，支持 `ZENAGENT_USAGE_DIR` 覆盖）
  - `JsonlUsageLedger(directory: Path | None = None)`：提供 `record(r: UsageRecord) -> None`、`backfill_if_needed(session_files: list[Path] | None = None) -> int`、`summarize(*, days: int = 30, today: date | None = None) -> dict`
  - `ensure_default_ledger_registered(directory: Path | None = None) -> JsonlUsageLedger`
  - `summarize` 返回结构：
    ```python
    {
        "overview": {
            "total_tokens": int,
            "peak_day_tokens": int,
            "peak_day_date": str | None,        # "YYYY-MM-DD"
            "current_streak_days": int,
            "longest_streak_days": int,
        },
        "daily_activity": [                     # 截至 today 的完整 53 周日序列（约 371 天，按日期升序）
            {"date": str, "tokens": int, "calls": int}
        ],
        "daily_by_model": [                     # 最近 `days` 天（默认 30 天）内非零的 (date, model) 明细
            {"date": str, "model": str, "input": int, "output": int, "cache_read": int, "cache_write": int, "total": int, "calls": int}
        ],
        "models": [                             # 全历史（或交由前端按 daily_by_model 切 7/30 日，同时附带全量 models）
            {"model": str, "calls": int, "input": int, "output": int, "cache_read": int, "cache_write": int, "total": int}
        ],
    }
    ```

- [ ] **Step 1: Write the failing tests in `tests/test_usage_ledger.py`**

```python
import json
from datetime import date, datetime
from pathlib import Path
from zenagent.types import AssistantMessage, Usage
from zenagent.usage_hook import UsageRecord
from zenagent.usage_ledger import JsonlUsageLedger

def _ts(y, m, d, h=12):
    return int(datetime(y, m, d, h, 0, 0).timestamp() * 1000)

def _rec(ts_ms, model="glm-5.3-flash", inp=100, out=50, cr=20, cw=10, source="agent", session_id="s1"):
    return UsageRecord(
        timestamp_ms=ts_ms, provider="zai", model=model,
        input=inp, output=out, cache_read=cr, cache_write=cw, reasoning=None,
        cost_input=0.0, cost_output=0.0, cost_cache_read=0.0, cost_cache_write=0.0, cost_total=0.0,
        stop_reason="stop", session_id=session_id, source=source, tags={},
    )

def test_backfill_respects_earliest_live_cutoff_and_is_idempotent(tmp_path: Path):
    ledger_dir = tmp_path / "usage"
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()
    sess = sessions_dir / "20261201-100000.jsonl"
    old_msg = AssistantMessage(content=[], provider="zai", model="m1", usage=Usage(input=100, output=20), stop_reason="stop", timestamp=_ts(2026, 12, 1))
    live_msg = AssistantMessage(content=[], provider="zai", model="m1", usage=Usage(input=300, output=40), stop_reason="stop", timestamp=_ts(2026, 12, 5))
    sess.write_text("\n".join([json.dumps(old_msg.to_json()), json.dumps(live_msg.to_json())]) + "\n", encoding="utf-8")

    ledger = JsonlUsageLedger(ledger_dir)
    # 模拟升级后先实时写入 12 月 5 日的对话，之后才首次打开 Usage 页
    ledger.record(_rec(_ts(2026, 12, 5), model="m1", inp=300, out=40, cr=0, cw=0))

    imported1 = ledger.backfill_if_needed([sess])
    imported2 = ledger.backfill_if_needed([sess])
    assert imported1 == 1
    assert imported2 == 0
    stats = ledger.summarize(days=30, today=date(2026, 12, 8))
    assert stats["overview"]["total_tokens"] == 120 + 340

def test_streaks_peak_and_corrupt_line_tolerance(tmp_path: Path):
    ledger = JsonlUsageLedger(tmp_path / "usage")
    for d, inp in [(1, 100), (2, 200), (3, 500), (6, 50), (7, 60)]:
        ledger.record(_rec(_ts(2026, 12, d), inp=inp, out=0, cr=0, cw=0))
    # 注入损坏行
    (tmp_path / "usage" / "2026-12.jsonl").open("a", encoding="utf-8").write("{broken json\n")

    stats = ledger.summarize(days=30, today=date(2026, 12, 8))
    assert stats["overview"]["peak_day_tokens"] == 500
    assert stats["overview"]["peak_day_date"] == "2026-12-03"
    assert stats["overview"]["longest_streak_days"] == 3
    assert stats["overview"]["current_streak_days"] == 0  # 12月8日为0 -> 严格连续为0

    ledger.record(_rec(_ts(2026, 12, 8), inp=10, out=0, cr=0, cw=0))
    stats2 = ledger.summarize(days=30, today=date(2026, 12, 8))
    assert stats2["overview"]["current_streak_days"] == 3  # 6, 7, 8 三天连续

def test_empty_ledger_returns_zero_overview(tmp_path: Path):
    ledger = JsonlUsageLedger(tmp_path / "empty_usage")
    stats = ledger.summarize(days=7, today=date(2026, 12, 8))
    assert stats["overview"] == {
        "total_tokens": 0,
        "peak_day_tokens": 0,
        "peak_day_date": None,
        "current_streak_days": 0,
        "longest_streak_days": 0,
    }
    assert stats["daily_by_model"] == []
    assert stats["models"] == []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_usage_ledger.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'zenagent.usage_ledger'`

- [ ] **Step 3: Implement `zenagent/usage_ledger.py` and mount in `zenagent/app/runtime_assembly.py`**

在 `zenagent/usage_ledger.py` 实现 `JsonlUsageLedger`（线程锁保护按月 `YYYY-MM.jsonl` 追加写、扫描现有非 backfill 实时记录最小 `timestamp_ms` 作为 `cutoff_ms` 执行一次性回填并落盘 `.backfill.json`、容错解析 JSONL、计算 overview 4 指标与 53 周 `daily_activity` 及近 `days` 天 `daily_by_model` 和全量 `models`）及进程级幂等挂载函数 `ensure_default_ledger_registered()`。在 `zenagent/app/runtime_assembly.py` 启动路径调用 `ensure_default_ledger_registered()`（仅在非测试自定义 fake stream 或常规 runtime 路径挂载，避免污染单测用户的真实 `~/.zenagent/usage`——可参考 `metrics_target` 或 `ZENAGENT_USAGE_DIR` 策略，并在 `tests/conftest.py` 确认环境隔离）。

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_usage_ledger.py tests/test_usage.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/usage_ledger.py zenagent/app/runtime_assembly.py tests/test_usage_ledger.py
git commit -m "feat(usage): add monthly JSONL ledger, idempotent backfill, and stats aggregator"
```

---

### Task 4: Host 级 `usage_stats` RPC 协议、Handler、TS 线类型与 Dev Mock

**Files:**
- Modify: `zenagent/cli/rpc/protocol/_host.py`
- Modify: `zenagent/cli/rpc/host.py`
- Regenerate: `desktop/src/rpc/wire.gen.ts`
- Modify: `desktop/src/dev/bridgeSettings.ts`
- Modify: `desktop/src/dev/bridge.ts`
- Test: `tests/test_rpc_usage_stats.py`

**Interfaces:**
- Consumes: `zenagent.usage_ledger.JsonlUsageLedger`, `zenagent.usage_ledger.default_usage_dir`
- Produces:
  - Host RPC op `"usage_stats"`，请求 `{ type: "usage_stats", days?: number }`，响应 `{ type: "result", ok: true, overview, daily_activity, daily_by_model, models }`
  - `desktop/src/rpc/wire.gen.ts` 中的 `UsageStatsOverview`、`UsageDailyActivity`、`UsageDailyModelRow`、`UsageModelSummary` 类型及 `HostRequest` / `HostResponse` 联合类型成员。

- [ ] **Step 1: Write the failing test in `tests/test_rpc_usage_stats.py`**

```python
import asyncio
import json
from datetime import datetime
from pathlib import Path
import pytest
from zenagent.cli.rpc.host import RpcHost
from zenagent.usage_hook import UsageRecord
from zenagent.usage_ledger import JsonlUsageLedger

@pytest.mark.asyncio
async def test_host_usage_stats_works_without_active_session(tmp_path: Path, monkeypatch):
    usage_dir = tmp_path / "usage"
    monkeypatch.setenv("ZENAGENT_USAGE_DIR", str(usage_dir))
    ledger = JsonlUsageLedger(usage_dir)
    ts = int(datetime.now().timestamp() * 1000)
    ledger.record(UsageRecord(
        timestamp_ms=ts, provider="zai", model="glm-5.3-flash",
        input=200, output=50, cache_read=10, cache_write=0, reasoning=None,
        cost_input=0.0, cost_output=0.0, cost_cache_read=0.0, cost_cache_write=0.0, cost_total=0.0,
        stop_reason="stop", session_id="s1", source="agent", tags={},
    ))
    frames: list[dict] = []
    host = RpcHost(send=frames.append)
    handled = await host._handle_line(json.dumps({"type": "usage_stats", "id": "u1", "days": 30}))
    assert handled is True
    res = next(f for f in frames if f.get("id") == "u1")
    assert res["ok"] is True
    assert res["overview"]["total_tokens"] == 260
    assert len(res["models"]) == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_rpc_usage_stats.py -v`
Expected: FAIL (unhandled / unknown op)

- [ ] **Step 3: Declare `usage_stats` in `_host.py`, handle in `host.py`, regenerate `wire.gen.ts`, and add dev bridge mock**

1. 在 `zenagent/cli/rpc/protocol/_host.py` 新增 `HostUsageStatsRequest`（`days: Field(INT)`）、4 个响应 shape（`UsageStatsOverview`、`UsageDailyActivity`、`UsageDailyModelRow`、`UsageModelSummary`），并在 `HOST_OPS` 注册 `"usage_stats"`。
2. 在 `zenagent/cli/rpc/host.py` 的 `_handle_line` 中处理 `kind == "usage_stats"`：调用 `await asyncio.to_thread(_collect_usage_stats, days)`（内部 `ledger = JsonlUsageLedger(); ledger.backfill_if_needed(); return ledger.summarize(days=days)`）并返回 `result` 帧。
3. 运行 `uv run python scripts/gen_rpc_ts.py` 更新 `desktop/src/rpc/wire.gen.ts`。
4. 在 `desktop/src/dev/bridgeSettings.ts` 与 `desktop/src/dev/bridge.ts` 增加 `usage_stats` 的 mock 响应数据（含多模型近 30 天曲线与全年活动数据）。

- [ ] **Step 4: Run backend RPC contract tests and desktop wire parity test**

Run: `uv run pytest tests/test_rpc_usage_stats.py tests/test_rpc_contract.py -v && npm --prefix desktop test -- tests/wireTypeParity.test.ts`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/cli/rpc/protocol/_host.py zenagent/cli/rpc/host.py desktop/src/rpc/wire.gen.ts desktop/src/dev/bridgeSettings.ts desktop/src/dev/bridge.ts tests/test_rpc_usage_stats.py
git commit -m "feat(rpc): add host-level usage_stats op and regenerate TS wire types"
```

---

### Task 5: 桌面端通用主题感知 `<EChart />` 封装

**Files:**
- Modify: `desktop/package.json` (and lockfile)
- Create: `desktop/src/ui/charts/chartTheme.ts`
- Create: `desktop/src/ui/charts/EChart.tsx`
- Test: `desktop/tests/chartTheme.test.ts`

**Interfaces:**
- Consumes: `desktop/src/state/stores.ts` (`useSettingsStore` 的 `theme` / `themeId` / `fontScale`), `echarts/core`
- Produces:
  - `ChartThemeTokens` (`text`, `textMuted`, `gridLine`, `surface`, `border`, `fontFamily`, `palette: string[]`)
  - `resolveChartTheme(readVar: (name: string) => string): ChartThemeTokens`
  - `EChart(props: { option: EChartsCoreOption; className?: string; height?: number; ariaLabel?: string }): JSX.Element`

- [ ] **Step 1: Install `echarts` in `desktop/`**

Run: `npm --prefix desktop install echarts`
Expected: `echarts` added to `desktop/package.json` dependencies.

- [ ] **Step 2: Write the failing test in `desktop/tests/chartTheme.test.ts`**

```ts
import assert from 'node:assert/strict'
import test from 'node:test'
import { resolveChartTheme } from '../src/ui/charts/chartTheme.ts'

test('resolveChartTheme reads CSS variables with safe fallbacks', () => {
  const vars: Record<string, string> = {
    '--ds-text-primary': '#111111',
    '--ds-text-tertiary': '#888888',
    '--ds-border-subtle': 'rgba(0,0,0,0.08)',
    '--ds-bg-surface': '#ffffff',
    '--ds-font-family-sans': 'Avenir Next, sans-serif',
  }
  const theme = resolveChartTheme((k) => vars[k] ?? '')
  assert.equal(theme.text, '#111111')
  assert.equal(theme.textMuted, '#888888')
  assert.ok(theme.palette.length >= 6)
})
```

- [ ] **Step 3: Run test to verify it fails**

Run: `npm --prefix desktop test -- tests/chartTheme.test.ts`
Expected: FAIL with module not found

- [ ] **Step 4: Implement `chartTheme.ts` and `EChart.tsx`**

在 `desktop/src/ui/charts/chartTheme.ts` 实现 `resolveChartTheme` 与 `readDocumentChartTheme()`（从 `desktop/src/styles/tokens.css` 实际存在的语义变量读取颜色和字体，提供清晰的多曲线色板）；在 `desktop/src/ui/charts/EChart.tsx` 仅从 `echarts/core` 按需引入并注册 `LineChart`、`GridComponent`、`TooltipComponent`、`LegendComponent`、`CanvasRenderer`，使用 `ResizeObserver` 自适应尺寸、响应 `theme`/`themeId`/`fontScale` 变化重设 option，卸载时安全 `dispose()`。

- [ ] **Step 5: Run tests and TypeScript check**

Run: `npm --prefix desktop test -- tests/chartTheme.test.ts && npm --prefix desktop run build`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add desktop/package.json desktop/package-lock.json desktop/src/ui/charts/chartTheme.ts desktop/src/ui/charts/EChart.tsx desktop/tests/chartTheme.test.ts
git commit -m "feat(desktop): add reusable theme-aware EChart component"
```

---

### Task 6: Usage 数据转换与图表/热力图纯逻辑

**Files:**
- Create: `desktop/src/ui/pages/usageModel.ts`
- Test: `desktop/tests/usageModel.test.ts`

**Interfaces:**
- Consumes: `desktop/src/rpc/wire.gen.ts` 中的 `UsageDailyActivity`、`UsageDailyModelRow`
- Produces:
  - `formatCompactTokens(value: number, locale: 'zh' | 'en'): string`
  - `buildHeatmapGrid(activity: UsageDailyActivity[], mode: 'daily' | 'weekly' | 'cumulative'): { weeks: HeatmapCell[][]; monthLabels: { col: number; month: number }[] }`
  - `buildTrendSeries(rows: UsageDailyModelRow[], days: 7 | 30, todayIso: string, maxModels?: number): { dates: string[]; series: { model: string; values: number[] }[] }`
  - `aggregateModelBreakdown(rows: UsageDailyModelRow[], days: 7 | 30, todayIso: string): ModelBreakdownRow[]`

- [ ] **Step 1: Write the failing tests in `desktop/tests/usageModel.test.ts`**

```ts
import assert from 'node:assert/strict'
import test from 'node:test'
import {
  aggregateModelBreakdown,
  buildHeatmapGrid,
  buildTrendSeries,
  formatCompactTokens,
} from '../src/ui/pages/usageModel.ts'

test('formatCompactTokens formats zh and en scales cleanly', () => {
  assert.equal(formatCompactTokens(0, 'zh'), '0')
  assert.equal(formatCompactTokens(12_500, 'zh'), '1.3 万')
  assert.equal(formatCompactTokens(6_410_000_000, 'zh'), '64.1 亿')
  assert.equal(formatCompactTokens(1_500_000, 'en'), '1.5M')
})

test('buildTrendSeries zero-fills missing days and groups overflow models into Other', () => {
  const rows = [
    { date: '2026-12-07', model: 'm1', input: 100, output: 0, cache_read: 0, cache_write: 0, total: 100, calls: 1 },
    { date: '2026-12-07', model: 'm2', input: 80, output: 0, cache_read: 0, cache_write: 0, total: 80, calls: 1 },
    { date: '2026-12-07', model: 'm3', input: 20, output: 0, cache_read: 0, cache_write: 0, total: 20, calls: 1 },
  ]
  const trend = buildTrendSeries(rows, 7, '2026-12-08', 2)
  assert.equal(trend.dates.length, 7)
  assert.equal(trend.dates[0], '2026-12-02')
  assert.equal(trend.dates[6], '2026-12-08')
  assert.deepEqual(trend.series.map((s) => s.model), ['m1', 'm2', 'Other'])
  assert.equal(trend.series[0].values[5], 100)
  assert.equal(trend.series[0].values[6], 0)
})

test('buildHeatmapGrid computes weekly and cumulative levels without crashing on empty input', () => {
  const empty = buildHeatmapGrid([], 'daily')
  assert.equal(empty.weeks.length, 0)
  const activity = [
    { date: '2026-12-01', tokens: 0, calls: 0 },
    { date: '2026-12-02', tokens: 100, calls: 1 },
    { date: '2026-12-03', tokens: 400, calls: 2 },
  ]
  const cum = buildHeatmapGrid(activity, 'cumulative')
  const cells = cum.weeks.flat().filter((c) => c.date !== '')
  assert.equal(cells[cells.length - 1].displayValue, 500)
})

test('aggregateModelBreakdown filters by window and sorts descending', () => {
  const rows = [
    { date: '2026-11-20', model: 'old', input: 999, output: 0, cache_read: 0, cache_write: 0, total: 999, calls: 1 },
    { date: '2026-12-06', model: 'a', input: 100, output: 50, cache_read: 10, cache_write: 0, total: 160, calls: 2 },
    { date: '2026-12-08', model: 'b', input: 300, output: 0, cache_read: 0, cache_write: 0, total: 300, calls: 1 },
  ]
  const breakdown = aggregateModelBreakdown(rows, 7, '2026-12-08')
  assert.deepEqual(breakdown.map((r) => r.model), ['b', 'a'])
  assert.equal(breakdown[0].share, 300 / 460)
})
```

- [ ] **Step 2: Run test to verify it fails**

Run: `npm --prefix desktop test -- tests/usageModel.test.ts`
Expected: FAIL with module not found

- [ ] **Step 3: Implement `desktop/src/ui/pages/usageModel.ts`**

实现上述 4 个纯函数：中文支持 `万`/`亿`、英文支持 `K`/`M`/`B`；热力图按周列（7 行）组织并按非零四分位映射到 `level: 0 | 1 | 2 | 3 | 4`，`weekly` 模式同一周共享周汇总值，`cumulative` 模式按累计前缀和映射色阶；趋势图按 `days` 补齐连续日期零值，按总量保留前 `maxModels`（默认 6）个模型，超出归入 `Other`；模型明细过滤时间窗口并按 `total` 降序计算占比 `share`。

- [ ] **Step 4: Run test to verify it passes**

Run: `npm --prefix desktop test -- tests/usageModel.test.ts`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add desktop/src/ui/pages/usageModel.ts desktop/tests/usageModel.test.ts
git commit -m "feat(desktop): add usage stats formatting, heatmap, and trend data transforms"
```

---

### Task 7: Settings「使用统计 / Usage」页面接入与全量验证

**Files:**
- Create: `desktop/src/ui/pages/UsageSettings.tsx`
- Create: `desktop/src/ui/pages/UsageSettings.module.css`
- Modify: `desktop/src/ui/pages/settingsNav.tsx`
- Modify: `desktop/src/ui/pages/SettingsPage.tsx`
- Modify: `desktop/src/i18n/messages-settings.ts`

**Interfaces:**
- Consumes: `useAppStore().client().send({ type: 'usage_stats', days: 30 })`, `<EChart />`, `usageModel.ts`
- Produces: Settings 导航新增 `usage` tab（中文「使用统计」、英文「Usage」），懒加载渲染 4 区域页面：
  1. 顶部 4 列概览卡（累计 Token 数、峰值 Token 数、当前连续天数、最长连续天数）
  2. Token 活动热力图卡（右上角 `每日 | 每周 | 累计` 切换、CSS Grid 圆角方格、1~12 月标签、hover 提示）
  3. 时间范围栏（`近 7 日 | 近 30 日`）+ 每日 Token 趋势图卡（`<EChart />` 平滑多曲线折线图 + 图例显隐 + tooltip）
  4. 模型用量明细卡（模型色点与名称、调用次数、Input、Cache、Output、总 Token 与占比条）

- [ ] **Step 1: Add i18n keys to `desktop/src/i18n/messages-settings.ts` and register tab in `settingsNav.tsx` & `SettingsPage.tsx`**

在 `messages-settings.ts` 的 `settingsZh` 和 `settingsEn` 镜像添加所有 Usage 相关文案 key；在 `settingsNav.tsx` 的 `Tab` 联合类型与 `NAV_ITEMS` 中加入 `usage`；在 `SettingsPage.tsx` 懒加载 `UsageSettings` 并渲染 `effectiveTab === 'usage'`。

- [ ] **Step 2: Implement `UsageSettings.tsx` and `UsageSettings.module.css`**

遵循 `desktop/src/styles/tokens.css` 变量（不写死非法色值/圆角/字号/间距字面量），实现加载态、空态、错误重试、手动刷新按钮以及 4 个展示区块。

- [ ] **Step 3: Run locale parity, desktop build, unit tests, and all style linters**

Run:
```bash
npm --prefix desktop run build
npm --prefix desktop test
npm --prefix desktop run lint
npm --prefix desktop run lint:tokens
npm --prefix desktop run lint:radius
npm --prefix desktop run lint:scales
npm --prefix desktop run lint:motion
npm --prefix desktop run lint:refs
```
Expected: 全部 0 errors、0 warnings PASS。

- [ ] **Step 4: Run backend test suite for all touched modules**

Run: `uv run pytest tests/test_usage_hook.py tests/test_usage_stream_hook.py tests/test_usage_ledger.py tests/test_rpc_usage_stats.py tests/test_usage.py tests/test_rpc_contract.py -v`
Expected: 全部 PASS。

- [ ] **Step 5: Commit**

```bash
git add desktop/src/ui/pages/UsageSettings.tsx desktop/src/ui/pages/UsageSettings.module.css desktop/src/ui/pages/settingsNav.tsx desktop/src/ui/pages/SettingsPage.tsx desktop/src/i18n/messages-settings.ts
git commit -m "feat(desktop): add Usage statistics page in Settings"
```
