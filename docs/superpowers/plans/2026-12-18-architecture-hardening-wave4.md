# ZenAgent Architecture Hardening Wave 4 Implementation Plan — Bot Trigger Control Plane

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 关闭架构评估 P1-5：Bot 触发器的运行主键必须带 `bot_id`，日历按 Bot 的时区计算，并发计划项并发执行，失败/跳过结果不能记成 completed，启动时回收 stale `running`。

**Architecture:** `TriggerScheduler` 的 in-memory active map、anchor、幂等 key、审计和 store 查询全部改为 `(bot_id, trigger_id)` 复合作用域；`Schedule.next_slot` 增加可选 tz（旧默认本地时间不变），触发器传入自身 `timezone`；`tick_once` 用 gather 分派 due 项（同一个 semaphore 生效）；`_execute` 把 gateway 的 `failed:`/`skipped:` 字符串结果映射为失败/跳过状态；`TriggerScheduler.start` 回收上次进程遗留的 running 行。

**Spec:** [2026-12-18 架构评估](../../reviews/2026-12-18-architecture-assessment.md) — P1-5。

## Global Constraints

- 只在 `architecture-hardening` worktree 提交；不合并 main、不 push。
- TDD：每个 task 先写 RED、再实现、跑相邻回归、单独提交。
- 不改 Bot 的外部 spec schema/协议；现有单 bot 调用保持兼容（新增参数必须有默认值）。
- 不改 `every` 等 interval 的本地时钟语义；只有显式传 tz 的 calendar schedule 使用 ZoneInfo。
- 不抬高 `check_shape` 预算；大函数抽 helper。跑完每 task 看 ruff/mypy/shape。

## Review Focus

- **命名空间**：两个 Bot 同名 trigger 都可到期并各写一条 run，幂等 key 不同，active/skip/replace/queue 和 anchor 查询不串 bot；`get_trigger("id")` 可选 bot_id，CLI 的 `--bot` 传下去。Store 旧无 bot_id 参数调用保持可用（但 scheduler 全部显式传 bot）。
- **时区**：UTC 主机上 `daily 09:30` + `Asia/Shanghai` 应在 01:30 UTC 到期；`list_triggers.next_fire_at` 也按该时区计算。无 tz 的既有 local-time schedule 测试必须保持。
- **并发/状态机**：`tick_once` 同时分派多个 due item，semaphore 限制真正生效；skip 看到一个 bot/trigger 的 active 不挡另一个 bot 同名 trigger；replace 取消自己那条而已；gateway 返回 `failed: reason` 记录 state=failed/error，返回 `skipped: ...` 记 skipped_busy；`start()` 把上次进程 stale running 标记 failed，之后同一 trigger 不再永久 skipped_busy。
- **兼容/失败路径**：`_execute` 的异常/取消路径仍正确；任务失败不 raise 出 `tick_once`；同 tick 重复 key 幂等；stop 取消 active 后 active map 清空。
- **测试真实性**：新 test 对旧实现会失败；不要只测 mock helper。

---

### Task 1: `(bot_id, trigger_id)` 命名空间贯穿调度器与 store

**Files:**
- Modify: `zenagent/bot/store.py`, `zenagent/bot/triggers.py`, `zenagent/cli/bot_cmd.py`
- Test: `tests/bot/test_triggers.py`, `tests/bot/test_store.py`

**Interfaces:**
- `BotStore.get_active_trigger_run(trigger_id, *, bot_id: str | None = None)` / `get_last_trigger_run(trigger_id, *, bot_id=None)`：有 bot_id 时 WHERE 同时按 bot_id；旧调用不传保持原行为。
- `TriggerScheduler._active: dict[tuple[str, str], _ActiveRun]`；所有 `_is_busy/_cancel_active/_wait_active/_anchor_for` 接受 `item` 或 `(bot_id, trigger_id)`，不只看 trigger id。
- `TriggerScheduler.get_trigger(trigger_id, *, bot_id: str | None = None)`；`run_trigger_now(trigger_id, *, bot_id=None, now=None)`；`enqueue_event(trigger_id, *, bot_id=None, ...)`。
- 幂等 key 统一为 `trigger:{bot_id}:{trigger_id}:{slot}`（manual 加 `:manual`，event 加 `:{origin}`）；`make_envelope` 默认 key 同格式。审计 `session_key` 已有 bot id 保持。
- CLI `_triggers_run` 把 `args.bot_id` 传给 `run_trigger_now`。

- [ ] **Step 1: RED 测试**
  在 `tests/bot/test_triggers.py` 加：
  ```python
  async def test_same_trigger_id_on_two_bots_fires_both(tmp_path):
      # [ _bot("bot-a", triggers=[_trigger()]), _bot("bot-b", triggers=[_trigger()]) ]
      # now = 10:00:10 UTC; tick_once 在 +120s 应返回 2 条 completed，gateway 2 次调用，
      # bot_id 集合 == {"bot-a","bot-b"}，两条 idempotency_key 不同且都包含各自 bot_id。
  ```
  并断言 bot-a 有一条完成记录后，bot-b 首次 tick 仍能 fire（anchor/last 不串）。  
  更新旧 key 断言：`startswith("trigger:daily-check:")` → `startswith("trigger:ops-bot:daily-check:")`，manual 同理。
  在 `tests/bot/test_store.py` 加：
  ```python
  def test_trigger_run_queries_can_scope_by_bot(tmp_path):
      # 同一 trigger_id 写 bot-a/bot-b 两条 running；get_active(bot_id=...) 各自取到；
      # get_last(bot_id=...) 各自取到；不传 bot_id 保持旧返回（最新一条）。
  ```
- [ ] **Step 2: 运行 RED**
  `uv run pytest -q tests/bot/test_triggers.py tests/bot/test_store.py`
  Expected: 双 bot 同名测试只 fire 1 个 / key 断言失败；store 新关键字不支持。
- [ ] **Step 3: 实现**
  store 两个 getter 加可选 `bot_id` 并拼 WHERE。  
  scheduler：所有 key 改复合键；`_anchor_for(item)`、`_due_slot`、`list_triggers`、`_fire_item`、`_record_skip`、`_is_busy`、`_cancel_active`、`_wait_active` 全部用 item 的 `(bot_id, trigger.id)`；`_fire_item` 默认 key、manual/event key 加 bot_id；`get_trigger`/`run_trigger_now`/`enqueue_event` 加 bot_id 可选。CLI run 传 `args.bot_id`。
- [ ] **Step 4: GREEN + 静态**
  `uv run pytest -q tests/bot/test_triggers.py tests/bot/test_store.py tests/bot/test_cli_and_e2e.py`
  然后 ruff/mypy/shape。
- [ ] **Step 5: 提交**
  `git commit -m "fix(bot): namespace trigger identity by bot and trigger"`

---

### Task 2: 日历 schedule 用 TriggerSpec.timezone 的 ZoneInfo 计算

**Files:**
- Modify: `zenagent/automations/schedule.py`, `zenagent/bot/triggers.py`
- Test: `tests/test_automation_schedule.py`, `tests/bot/test_triggers.py`

**Interfaces:**
- `Schedule.next_slot(after: float, tz: str | tzinfo | None = None) -> float | None`
  和 `slots_between(start,end,tz=None)`：`tz=None` 完全沿用当前 `time.localtime/mktime`；tz 为 str 用 `ZoneInfo`（空串当 UTC/None 规则见实现），显式 tz 时按该区日历算候选；DST gap 跳过，DST fold 取首个合法实例。
- `TriggerScheduler` 对 `item.schedule` 的 `next_slot` 调用都传 `tz=item.trigger.timezone or "UTC"`（list_triggers、_due_slot、catch-up loop）。
- `once` 字符串在显式 tz 下解释为该 tz 的本地时间；无 tz 保持 mktime。

- [ ] **Step 1: RED 测试**
  `tests/test_automation_schedule.py` 加：
  ```python
  def test_daily_uses_explicit_timezone():
      after = datetime(2025, 12, 31, 16, 0, tzinfo=UTC).timestamp()  # 上海 2026-01-01 00:00
      slot = Schedule.parse("daily 09:30").next_slot(after, tz="Asia/Shanghai")
      assert datetime.fromtimestamp(slot, tz=UTC) == datetime(2026, 1, 1, 1, 30, tzinfo=UTC)
      assert datetime.fromtimestamp(slot, tz=UTC) == datetime(2026, 1, 1, 1, 30, tzinfo=UTC)
  ```
  加 America/New_York 春令时 gap（如 `daily 02:30` 在 2026-03-08 02:30 不存在）：期望跳到次日合法 02:30 或按现实现 skip 到下一个合法 slot（实现后在测试里写明确切预期）；无 tz 的旧 local 测试原样保留。  
  `tests/bot/test_triggers.py` 加 `_trigger(timezone="Asia/Shanghai")` 的 test：anchor 在 2026-01-01 00:00 UTC，advance 到 01:31 UTC，tick 应 fire；在 01:00 UTC 不应 fire（旧 UTC 时钟实现会在 09:30 才 fire）。
- [ ] **Step 2: RED**
  `uv run pytest -q tests/test_automation_schedule.py tests/bot/test_triggers.py`
- [ ] **Step 3: 实现**
  `schedule.py` 引入 `datetime/UTC/ZoneInfo` helper：显式 tz 的 day 与候选用 `datetime.fromtimestamp(after,tz)` 和 `datetime(...,tzinfo=tz).timestamp()`（gap round-trip 不返回同一墙钟则 skip）；默认 UTC/None 分支沿用 `time.localtime/mktime`。`next_slot`/`slots_between` 加可选 tz；`once` 分支按 tz。  
  `triggers.py` 三处 `next_slot` 传入 trigger.timezone（空则 `"UTC"`）。`_register_spec` 可校验无效 timezone 记 warning 并跳过（不 crash）。
- [ ] **Step 4: GREEN + 静态**
  `uv run pytest -q tests/test_automation_schedule.py tests/bot/test_triggers.py`
- [ ] **Step 5: 提交**
  `git commit -m "fix(bot): evaluate trigger calendars in their timezone"`

---

### Task 3: 并发 tick、结构化失败状态与启动时 stale-running 回收

**Files:**
- Modify: `zenagent/bot/store.py`, `zenagent/bot/triggers.py`
- Test: `tests/bot/test_triggers.py`, `tests/bot/test_store.py`

**Interfaces:**
- `BotStore.fail_running_trigger_runs(*, summary="interrupted before completion", now=None) -> int`：把 `trigger_runs.state='running'` 全部置 `failed`，写 `ended_at`、`summary`、`error=summary`，返回行数。
- `TriggerScheduler.start()` 在起 loop 前调用该回收并 warning；`stop` 后 active map 清空（现有语义）。
- `tick_once` 对 due items 用 `asyncio.gather` 并行执行并把非 None 结果按 due 顺序返回；不因单个 fire 异常卡住其他；semaphore 继续限制并发数。
- `_execute` 把 `gateway.handle_trigger` 返回字符串分类：`failed: ...` → state=failed，error 是 reason（不是摘要 `failed: ...` 也算成功）；`skipped: ...` → state=skipped_busy；普通字符串 completed。异常/取消路径保持。
- 保持 `_fire_item` 的 skip/replace/queue 语义和同 key 幂等。

- [ ] **Step 1: RED 测试**
  `tests/bot/test_triggers.py` 加：
  ```python
  async def test_tick_once_runs_due_items_concurrently(tmp_path):
      # 同 bot 两个不同 trigger 同槽到期，gateway 记录进入了两项才返回；
      # 旧串行实现会卡住第一项直到 timeout -> 至少一项 failed/超时；新实现两项 completed。
  async def test_failed_outcome_string_marks_run_failed(tmp_path):
      # gateway 返回 "failed: quota exhausted" -> record.state == "failed",
      # record.error == "quota exhausted" (或包含 reason)；skipped 同理。
  async def test_start_recovers_stale_running_runs(tmp_path):
      # 手工写入一条 state=running 的旧 run；await scheduler.start() 后该 run state=failed,
      # ended_at 非空、summary 非空；再 tick 同一 trigger 不受 _is_busy 永久阻塞。
  ```
  `tests/bot/test_store.py` 加 `fail_running_trigger_runs` 直接测试（只改 running，不改 completed/failed，返回行数）。
- [ ] **Step 2: RED**
  `uv run pytest -q tests/bot/test_triggers.py tests/bot/test_store.py`
- [ ] **Step 3: 实现**
  store 新增 `fail_running_trigger_runs`（用 `_utc_now/_fmt_dt` 相似格式，注意行数）。scheduler `start` 调回收（先于 create_task；已运行则不重复）；`tick_once` 用 tasks + gather 返回顺序结果，异常策略见上；`_execute` 分类 `summary.startswith("failed:")`/`"skipped:"`；必要时抽 helper 控制 shape/noqa。
- [ ] **Step 4: GREEN + 静态**
  `uv run pytest -q tests/bot/test_triggers.py tests/bot/test_store.py tests/bot/test_delegation.py tests/bot/test_cli_and_e2e.py`
- [ ] **Step 5: 提交**
  `git commit -m "fix(bot): run due triggers concurrently and recover stale runs"`

---

## 收尾验证

- `bash scripts/check.sh` 全绿；`git diff --check`。
- 独立 reviewer 审 `f8bce07d..HEAD`，修 Important 后重跑全量。
- 删除 `.superpowers/sdd/2026-12-18-architecture-hardening-wave4/`。

## 明确不在本波

P1-4 的 token_budget/委派并发/配额/审批 mode；桌面 P1-8；治理 P1-9；job/subagent 生命周期；cwd/跨进程锁；Wave3 留下的 minor（render、pending boundary 展示、NON_INTERACTIVE_ENV 策略）。
