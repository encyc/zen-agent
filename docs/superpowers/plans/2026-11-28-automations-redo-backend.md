# 自动化任务重做（后端）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把自动化任务改成由桌面端后端调度和执行：机器级的任务存储、六种时间表、host 内的调度器与专用槽执行器、rpc 操作、CLI 与 agent 工具，并删除 v1 的 daemon。

**Architecture:** 纯逻辑（时间表、存储、到期规则、保持唤醒）放在 `zenagent/app/automation_*.py`，不依赖 Runtime，离线可测。调度器与执行器放在 `zenagent/cli/rpc/`，通过 host 的内部入口开一块专用后台槽跑一轮。桌面端只通过 `automations` 这一域的 rpc 操作和一帧推送事件与它交互。

**Tech Stack:** Python 3.11+，标准库 only（flock / msvcrt、asyncio、argparse、ctypes）；pytest（`asyncio_mode = "auto"`，单测 120 秒超时）；仓库自己的 wire 注册表与 `scripts/gen_rpc_ts.py`。

**Spec:** `docs/superpowers/specs/2026-11-28-automations-redo-design.md`

**与 spec 的五处出入（都是落点，不是行为）：**

- `origin` 在 `app/sessions.py` 的 `SessionEntry` 上算，不加到 `Session.read_info`：`agent/` 不能 import `app/records`，且 `agent/session.py` 的预算只剩 6 行。
- `keep_awake` 开关复用已有的 `prefs` / `set_pref` op（`zenagent/cli/rpc/server.py:551`），不新增 `automations settings`。
- 多一个只读操作 `automations preview {schedule}`：详情页里未保存的时间表要预览下次运行，而校验与计算只能有一份实现（Python 的 `Schedule.next_slot`），前端不重复实现 cron。
- 推送帧沿用仓库事件帧的形状 `{"type": "event", "event": {"type": "automation_changed", …}}`，不是 spec §7.7 草图里的 `{"type": "automation"}`（桌面端的 `handleFrame` 只认前者）。
- `cli/rpc/host.py`（796/800 行）一行不动：专用槽的入口做成 `cli/rpc/slot_pool.py` 里接收 `host` 的函数，调度器用模块级的登记处而不是往 host 上挂属性。

## Global Constraints

- 不引入任何第三方 Python 依赖；不用 sqlite；所有时间用本机本地时间。
- 分层：`agent/`、`plugins/` 不得向上 import；`app/` 不得 import `cli/`；`tools/` 不得 import 前端（`tests/test_layering.py`）。
- 每个代码文件 ≤ 800 行（`scripts/check_architecture.py`，`DEFAULT_CAP = 800`）。已经贴线的文件不许再加：`zenagent/cli/rpc/host.py`、`zenagent/agent/session.py`。
- 新模块必须通过 mypy（棘轮：已登记的模块冻结，新模块必须干净）。
- `desktop/src/rpc/wire.gen.ts` 只能用 `uv run python scripts/gen_rpc_ts.py` 重新生成，不得手改。
- 测试全部离线、不花 token。现有夹具：`app_env`（隔离环境）、`prepared_runtime`（真的 Runtime + 假的模型流）、`sequenced_stream`；`project.zenagent_home`、settings、cwd 都已被 autouse 夹具隔离。
- 不改 `ChatController` / `Runtime` 的公开方法。需要的新行为放在新模块或 `RuntimeSlot` 上。
- 不得用 `asyncio.wait_for` 去包 `chat.wait_for_idle()`。
- 每个任务结束时 `uv run pytest -q` 全绿。最后一个任务跑完整的 `bash scripts/check.sh`。
- 提交信息沿用仓库风格：英文、祈使句、`feat(automations): …` / `test(…)` / `refactor(…)`。

## Review Focus

1. `tasks.json` 被手改坏 → 读到上一次的好结果加一条警告，没有任何人按垃圾去跑。→ Task 2。
2. 两个进程同时写（CLI 的 `run` 与调度器撞上）→ 不丢更新，同一个时间点不会被跑两遍。→ Task 2、Task 8。
3. 任务的项目目录在应用开着时被删 → 记一条 `failed`（"项目目录不存在"），调度器继续走。→ Task 8。
4. 运行会话的文件建不出来（目录只读、磁盘满）→ 记 `failed`，槽被放开，调度器继续走。→ Task 7。
5. 夏令时空缺里的本地时间（2027-03-14 02:30 在 America/New_York 不存在）→ `next_slot` 返回有效的未来时刻，不抛异常。→ Task 1。

---

### Task 1: 六种时间表

**Files:**
- Create: `zenagent/app/automation_schedule.py`
- Modify: `zenagent/i18n/zh.py`、`zenagent/i18n/en.py`（`describe` 用的 8 个 key）
- Test: `tests/test_automation_schedule.py`

**Interfaces:**
- Produces:
  - `SCHEDULE_KINDS: tuple[str, ...]` = `("interval", "daily", "weekly", "monthly", "once", "cron")`
  - `@dataclass(frozen=True) class Schedule`，字段：`kind: str`、`every: int = 0`、`unit: str = "minute"`、`at_minute: int = 0`、`at: str = "09:00"`、`days: tuple[int, ...] = ()`、`day: int | str = 1`、`on: str = ""`、`expr: str = ""`
  - `Schedule.parse(raw: str) -> Schedule`（不合法抛 `ValueError`）
  - `Schedule.from_json(raw: object) -> Schedule`、`Schedule.to_json() -> dict`
  - `Schedule.next_slot(after: float) -> float | None`：`after` 之后（严格大于）的第一个时间点；`once` 已经过去时返回 `None`
  - `Schedule.slots_between(start: float, end: float) -> int`：`(start, end]` 内的时间点个数，上限 999
  - `Schedule.describe() -> str`：走 `zenagent.i18n.t`
  - `parse_schedule(raw: str) -> Schedule`：`Schedule.parse` 的别名，给 CLI 与工具用

`parse` 接受的写法（只接受这些）：

| 写法 | 含义 |
| --- | --- |
| `every 5m` / `every 5min` | 每小时的 0、5、10…分 |
| `every 3h` / `every 3h@30` | 每天的 0、3、6…点的 00 分（或 30 分） |
| `daily 08:30` | |
| `weekly mon-fri@09:00`、`weekly mon,wed,fri@09:00` | 星期写 `mon…sun`（不分大小写）或 `1…7` |
| `monthly 1@10:00`、`monthly last@10:00` | 号数 1–28 |
| `once 2026-12-01 09:00` | |
| `cron 0 9 * * 1-5`；或直接给 5 段的表达式 | 5 段，本地时间 |

校验：`every ≥ 1`，小时的 `every ≤ 23`，`at_minute` 0–59，`days` 非空且 ⊂ 1–7，`day` 是 1–28 或 `last`。

- [ ] **Step 1: 写失败的测试** `tests/test_automation_schedule.py`

```python
import time
import pytest
from zenagent.app.automation_schedule import Schedule

def _local(y, mo, d, h, mi):  # 本地时间 → epoch
    return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))

def test_interval_minutes_align_to_the_clock_edge():
    s = Schedule.parse("every 7m")
    assert s.next_slot(_local(2026, 11, 28, 9, 56)) == _local(2026, 11, 28, 10, 0)
    assert s.next_slot(_local(2026, 11, 28, 9, 0)) == _local(2026, 11, 28, 9, 7)

def test_interval_hours_restart_each_day():
    assert Schedule.parse("every 5h@30").next_slot(_local(2026, 11, 28, 20, 30)) == _local(2026, 11, 29, 0, 30)

def test_daily_weekly_monthly():
    assert Schedule.parse("daily 08:30").next_slot(_local(2026, 11, 28, 8, 30)) == _local(2026, 11, 29, 8, 30)
    # 2026-11-27 是周五
    assert Schedule.parse("weekly mon-fri@09:00").next_slot(_local(2026, 11, 27, 10, 0)) == _local(2026, 11, 30, 9, 0)
    assert Schedule.parse("monthly last@10:00").next_slot(_local(2026, 2, 1, 0, 0)) == _local(2026, 2, 28, 10, 0)

def test_once_is_strictly_after_and_none_once_passed():
    at = _local(2026, 12, 1, 9, 0)
    assert Schedule.parse("once 2026-12-01 09:00").next_slot(at - 1) == at
    assert Schedule.parse("once 2026-12-01 09:00").next_slot(at) is None

def test_cron_lists_ranges_steps_and_sunday():
    assert Schedule.parse("cron 0 9 * * 1-5").next_slot(_local(2026, 11, 27, 10, 0)) == _local(2026, 11, 30, 9, 0)
    assert Schedule.parse("*/15 */2 * * *").next_slot(_local(2026, 11, 28, 9, 16)) == _local(2026, 11, 28, 10, 0)
    # 7 也是周日；2026-11-30 是周一
    assert Schedule.parse("0 0 * * 7").next_slot(_local(2026, 11, 30, 1, 0)) == _local(2026, 12, 6, 0, 0)

def test_slots_between_counts_and_caps():
    s = Schedule.parse("daily 08:30")
    assert s.slots_between(_local(2026, 11, 25, 8, 30), _local(2026, 11, 28, 9, 0)) == 2
    assert Schedule.parse("every 1m").slots_between(0, 1e12) == 999

@pytest.mark.parametrize("raw", ["every 5m", "daily 09:00", "weekly mon,wed@09:00", "monthly 1@10:00",
                                 "once 2026-12-01 09:00", "cron 0 9 * * *"])
def test_json_round_trip(raw):
    s = Schedule.parse(raw)
    assert Schedule.from_json(s.to_json()) == s

@pytest.mark.parametrize("bad", ["every 0m", "daily 25:00", "weekly @09:00", "monthly 32@10:00",
                                "once 2026-13-01 09:00", "cron 0 9 * *", "tomorrow"])
def test_rejections(bad):
    with pytest.raises(ValueError):
        Schedule.parse(bad)

def test_a_local_time_inside_a_dst_gap_never_raises(monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        first = Schedule.parse("daily 02:30").next_slot(_local(2027, 3, 13, 12, 0))
        assert first is not None and first > _local(2027, 3, 13, 12, 0)
        assert Schedule.parse("daily 02:30").next_slot(first) == _local(2027, 3, 15, 2, 30)
    finally:
        monkeypatch.undo()
        time.tzset()
```

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run pytest -q tests/test_automation_schedule.py` — Expected: 全部 FAIL（`ModuleNotFoundError`）
- [ ] **Step 3: 实现 `zenagent/app/automation_schedule.py`**

`next_slot` 的做法：从 `time.localtime(after)` 那一天起按本地日历逐天走（最多 5 年），每天列出候选的本地时刻，用 `time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))` 转成 epoch，返回第一个严格大于 `after` 的。候选怎么来：`interval` 取每小时里 `分钟 % every == 0` 的分钟，或每天里 `小时 % every == 0` 的 `at_minute`；`weekly` 看星期；`monthly` 看号数（`last` 取当月最后一天）；`cron` 用标准 5 段匹配（`*`、`*/n`、`a-b`、逗号列表；`0` 和 `7` 都是周日；日与星期都不是 `*` 时二者取或）。`once` 直接比较。`slots_between` 反复调用 `next_slot`，数到 999 为止。

`describe` 的 key（两种语言都加，`tests/test_i18n.py` 会校验 key 一一对应）：`automation.schedule.interval_minute`（`{n}`）、`.interval_hour`（`{n}`、`{minute}`）、`.daily`（`{at}`）、`.weekly`（`{days}`、`{at}`）、`.monthly`（`{day}`、`{at}`）、`.monthly_last`（`{at}`）、`.once`（`{at}`）、`.cron`（`{expr}`）。中文示例：「每 5 分钟」「每 3 小时（00 分）」「每天 08:30」「每周一至周五 09:00」「每月 1 号 10:00」。

- [ ] **Step 4: 跑测试确认通过** — Run: `uv run pytest -q tests/test_automation_schedule.py tests/test_i18n.py` — Expected: PASS
- [ ] **Step 5: Commit** — `git add zenagent/app/automation_schedule.py tests/test_automation_schedule.py zenagent/i18n/zh.py zenagent/i18n/en.py && git commit -m "feat(automations): six schedule kinds with one next-slot rule"`

---

### Task 2: 任务与运行记录的存储

**Files:**
- Create: `zenagent/app/file_lock.py`、`zenagent/app/automation_store.py`
- Test: `tests/test_file_lock.py`、`tests/test_automation_store.py`

**Interfaces:**
- Produces（`file_lock.py`）:
  - `try_lock(path: Path) -> int | None`：非阻塞的跨进程独占锁；被别人持有返回 `None`
  - `unlock(fd: int | None) -> None`
  - `exclusive_lock(path: Path, *, wait_s: float = 5.0)`：上下文管理器，最多等 `wait_s` 秒后抛 `BlockingIOError`
- Produces（`automation_store.py`）:
  - `automations_dir() -> Path` = `project.zenagent_home() / "automations"`；`tasks_path()`、`runs_path()`、`scheduler_lock_path()`
  - `TASK_STATUSES = ("active", "paused", "completed", "expired")`、`PERMISSIONS = ("auto", "read-only")`
  - `RUN_STATUSES = ("running", "done", "failed", "stopped", "timeout", "interrupted")`、`TRIGGERS = ("schedule", "catchup", "manual")`
  - `new_task_id() -> str`（`"a_"` + 8 位十六进制）、`new_run_id() -> str`（`"r_"` 开头）
  - `@dataclass(frozen=True) class Task`，字段与默认值同 spec §7.1（`id, title, prompt, project, schedule, status="active", permission="auto", model=None, thinking=None, timeout_minutes=30, max_runs=None, keep_runs=20, run_count=0, anchor_at=0, created_at=0, updated_at=0`），`to_json()` / `from_json(raw)`（不合法抛 `ValueError`）
  - `find_task(tasks: list[Task], key: str) -> Task | None`：先按 `id`，再按唯一的 `title`；标题撞车返回 `None`
  - `class TaskStore(path: Path | None = None)`：`warnings: list[str]`、`load() -> list[Task]`、`stamp() -> int | None`、`changed_since(stamp) -> bool`、`mutate(fn: Callable[[list[Task]], list[Task]]) -> list[Task]`、`add(task) -> Task`、`update(key, **changes) -> Task`、`remove(key) -> bool`
  - `@dataclass(frozen=True) class RunRecord`，字段同 spec §7.3，`to_json()` 输出 camelCase
  - `class RunLog(path: Path | None = None)`：`warnings`、`load() -> dict[str, RunRecord]`（`run_id` → 最后一条）、`append(record)`、`history(task_id) -> list[RunRecord]`（最新在前）、`running() -> list[RunRecord]`、`prune(task_id, keep) -> list[RunRecord]`（返回被移除的行）

`mutate` 的做法：在 `tasks.lock` 上拿 `exclusive_lock`，**从磁盘重新读一遍**，把 `fn` 作用于最新列表，校验（`id` 唯一、`title` 唯一），临时文件 + `os.replace` 原子写，再更新自己记的 mtime。文件损坏时 `load` 返回上一次的好结果并往 `warnings` 里加一条，不清空重建。`update` 遇到未知字段抛 `ValueError`，找不到抛 `KeyError`，并且总是把 `updated_at` 设为当下。

- [ ] **Step 1: 写失败的测试**

`tests/test_file_lock.py`：
```python
def test_try_lock_is_exclusive_and_unlock_releases(tmp_path): ...   # 第二次 try_lock 返回 None；unlock 之后又能拿到
def test_exclusive_lock_times_out(tmp_path): ...                     # 先 try_lock 占住；exclusive_lock(wait_s=0.1) 抛 BlockingIOError
```

`tests/test_automation_store.py`：
```python
def test_task_round_trip_and_defaults(tmp_path):
    task = Task(id=new_task_id(), title="日报", prompt="跑", project=str(tmp_path), schedule=Schedule.parse("daily 08:30"))
    assert Task.from_json(task.to_json()) == task
    assert (task.permission, task.timeout_minutes, task.keep_runs, task.status) == ("auto", 30, 20, "active")

def test_add_rejects_duplicate_title_and_id(tmp_path): ...            # ValueError；文件内容不变
def test_update_unknown_field_and_missing_key(tmp_path): ...          # ValueError / KeyError
def test_corrupt_file_keeps_the_last_good_snapshot_and_warns(tmp_path): ...  # Review Focus 1
def test_two_processes_do_not_lose_updates(tmp_path):
    # ProcessPoolExecutor(max_workers=2)，spawn 上下文；每个进程各加 10 个任务 → 共 20 个
def test_run_log_last_row_wins_and_history_is_newest_first(tmp_path): ...
def test_run_log_prune_drops_the_oldest_rows(tmp_path): ...
def test_torn_tail_is_skipped_with_a_warning(tmp_path): ...
```

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run pytest -q tests/test_file_lock.py tests/test_automation_store.py` — Expected: FAIL（`ModuleNotFoundError`）
- [ ] **Step 3: 实现 `file_lock.py`**

POSIX 用 `fcntl.flock(LOCK_EX | LOCK_NB)`，每 50ms 重试直到 `wait_s`；Windows 用 `msvcrt.locking`（写法照 `zenagent/app/session_lease.py` 里的 `_acquire_file_lock`）。拿不到抛 `BlockingIOError`，文件系统不支持锁抛 `OSError`。
- [ ] **Step 4: 实现 `automation_store.py`**
- [ ] **Step 5: 跑测试确认通过** — Run: `uv run pytest -q tests/test_file_lock.py tests/test_automation_store.py tests/test_layering.py` — Expected: PASS
- [ ] **Step 6: Commit** — `git commit -m "feat(automations): machine-level task store and run log"`

---

### Task 3: 到期规则

**Files:**
- Create: `zenagent/app/automation_due.py`
- Test: `tests/test_automation_due.py`

**Interfaces:**
- Consumes: Task 1 的 `Schedule`；Task 2 的 `Task`、`RunRecord`
- Produces:
  - `CATCHUP_LATE_S = 60.0`、`ONCE_EXPIRY_S = 86400.0`
  - `@dataclass(frozen=True) class Due`：`task: Task`、`slot: float`、`missed: int`、`trigger: str`（`schedule` 或 `catchup`）
  - `effective_anchor(task, runs: dict[str, RunRecord]) -> float`：`task.anchor_at` 与该任务最近一轮的 `ended_at` 中较大的那个
  - `due_tasks(tasks, runs, now) -> list[Due]`：只看 `status == "active"` 的任务，按 `slot` 升序
  - `expired_once_tasks(tasks, runs, now) -> list[Task]`

规则（spec §7.2）：`slot = schedule.next_slot(effective_anchor)`；`slot` 在未来或有运行正在进行 → 不到期；`slot` 已过 → 到期，`now - slot > 60` 记 `catchup`，`missed = schedule.slots_between(slot, now)`。`once` 的 `slot` 已过超过 24 小时的任务不进 `due_tasks`，进 `expired_once_tasks`。

- [ ] **Step 1: 写失败的测试** `tests/test_automation_due.py`

```python
def _task(schedule, *, anchor_at=0, status="active", run_id="a_1"): ...
def _run(task_id, *, started_at, ended_at=None, status="running"): ...

def test_a_fresh_task_waits_for_its_first_slot():          # anchor_at = 08:31，daily 08:30，now = 09:00 → 不到期
def test_an_overrunning_run_supersedes_its_next_slot():    # every 5m；一轮 12:00 开始、12:07 结束；12:08 不到期，12:11 到期（slot 12:10）
def test_a_slot_missed_while_closed_is_caught_up():         # 日报上一轮昨天 08:40 结束；今天 09:00 → 到期，missed == 0；三天后 → missed == 2，trigger == "catchup"
def test_resuming_or_editing_never_runs_at_once():          # anchor_at = now → 不到期
def test_a_task_with_a_run_in_flight_is_never_due(): ...
@pytest.mark.parametrize("status", ["paused", "completed", "expired"])
def test_only_active_tasks_are_due(status): ...
def test_once_is_caught_up_within_a_day_and_expires_after():  # 20 小时 → due；25 小时 → 不在 due 里，在 expired_once_tasks 里
def test_due_list_is_ordered_by_slot(): ...
```

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run pytest -q tests/test_automation_due.py` — Expected: FAIL
- [ ] **Step 3: 实现 `automation_due.py`**
- [ ] **Step 4: 跑测试确认通过** — Run: `uv run pytest -q tests/test_automation_due.py` — Expected: PASS
- [ ] **Step 5: Commit** — `git commit -m "feat(automations): one due rule covers supersede and catch-up"`

---

### Task 4: 保持电脑唤醒

**Files:**
- Create: `zenagent/app/power.py`
- Test: `tests/test_power.py`

**Interfaces:**
- Produces:
  - `class KeepAwake(enabled: Callable[[], bool] | None = None)`：`enabled` 默认读 `settings.get_pref("keep_awake", True)`
  - `KeepAwake.hold() -> None`、`KeepAwake.release() -> None`：都幂等；`enabled()` 为假时 `hold` 什么都不做
  - `KeepAwake.held`（只读属性）
  - 模块级的可打桩 seam：`_hold_platform() -> object | None`、`_release_platform(handle) -> None`

平台：macOS 起一个 `/usr/bin/caffeinate -i` 子进程，放开时结束它；Windows 用 ctypes 调 `SetThreadExecutionState(0x80000000 | 0x00000001)`，放开时调 `SetThreadExecutionState(0x80000000)`；其它平台 `_hold_platform` 返回 `None`。

- [ ] **Step 1: 写失败的测试** `tests/test_power.py`

```python
def test_hold_and_release_are_idempotent(monkeypatch): ...   # 打桩两个平台函数，记录调用次数：各 1 次
def test_a_disabled_preference_never_holds(monkeypatch): ...
def test_release_without_hold_is_harmless(monkeypatch): ...
def test_an_unsupported_platform_is_a_no_op(monkeypatch): ...  # _hold_platform 返回 None；held 仍为 False，release 不报错
```

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run pytest -q tests/test_power.py` — Expected: FAIL
- [ ] **Step 3: 实现 `power.py`**
- [ ] **Step 4: 跑测试确认通过** — Run: `uv run pytest -q tests/test_power.py` — Expected: PASS
- [ ] **Step 5: Commit** — `git commit -m "feat(power): hold the machine awake while a run is going"`

---

### Task 5: 会话的来源标记

**Files:**
- Modify: `zenagent/app/records.py`、`zenagent/app/sessions.py`、`zenagent/cli/rpc/protocol/_views.py`、`zenagent/cli/rpc/server.py:709`（`_run_prompt`）、`desktop/src/rpc/wire.gen.ts`（生成）
- Test: `tests/test_automation_origin.py`

**Interfaces:**
- Produces（`records.py`）:
  - `AUTOMATION = "automation"`
  - `automation_start(*, task_id: str, title: str, run_id: str, run_number: int, at: int) -> dict`：`{"type": "automation", "kind": "start", …}`
  - `automation_claim(*, at: int) -> dict`：`{"type": "automation", "kind": "claim", "at": …}`
  - `is_automation(record: dict) -> bool`
  - `automation_origin(records: list[dict]) -> str`：有 `start` 且其后没有 `claim` → `"automation"`，否则 `""`
  - `session_origin(path: Path) -> str`：读一个会话文件的记录后调用上面这个
  - `claim_if_automation(session) -> bool`：这个会话的来源是未认领的自动化时追加一条 `claim` 并返回 `True`
- Produces（`sessions.py`）: `SessionEntry.origin: str = ""`，`as_wire()` 多出 `"origin"`。在把 `SessionInfo` 变成 `SessionEntry` 的地方算出来
- Produces（wire）: `shape("SessionSummary", …)` 多一个 `"origin": Field(STRING)`；TS 侧 `SessionSummary.origin: string`

- [ ] **Step 1: 写失败的测试** `tests/test_automation_origin.py`

```python
def test_origin_is_automation_until_claimed(tmp_path): ...        # automation_origin 的三种情况
def test_session_origin_reads_a_file(tmp_path): ...
def test_a_listing_carries_origin(tmp_path): ...                   # list_sessions 的 as_wire() 里有 origin
def test_claiming_appends_once(tmp_path): ...                      # 第二次 claim_if_automation 返回 False
```

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run pytest -q tests/test_automation_origin.py` — Expected: FAIL
- [ ] **Step 3: 实现**，并在 `RpcServer._run_prompt` 调 `chat.submit` 之前加一行 `records.claim_if_automation(self.runtime.session)`
- [ ] **Step 4: 重新生成 wire 并确认无漂移** — Run: `uv run python scripts/gen_rpc_ts.py && uv run python scripts/gen_rpc_ts.py --check` — Expected: 第二条命令无输出、退出码 0
- [ ] **Step 5: 跑测试确认通过** — Run: `uv run pytest -q tests/test_automation_origin.py tests/test_rpc_contract.py` — Expected: PASS
- [ ] **Step 6: Commit** — `git commit -m "feat(automations): mark run sessions with their origin and claim them on first prompt"`

---

### Task 6: 专用后台槽

**Files:**
- Create: `zenagent/cli/rpc/slot_pool.py`、`tests/automation_helpers.py`
- Modify: `zenagent/cli/rpc/slot.py`
- Test: `tests/test_slot_pool.py`

`host.py` 不改。下面的函数都接收 `host`，用它的 `_slots`、`_spawn`、`_drop`、`_make_room`、`_active`、`_active_by_project`、`_options`。

**Interfaces:**
- Produces（`slot.py`）:
  - `RuntimeSlot.set_unattended(unattended: bool) -> None`。`True`：`runtime.guard.set_confirm(None)`、`runtime.ask_handler = None`——需要确认的调用当场被拒并保留原因，`ask` 得到"没有交互界面"。`False`：接回 `server.confirm` 与 `server.ask`
  - `RuntimeSlot.reset_settings(options: RuntimeOptions) -> None`：模式、只读、模型、思考强度回到一块新槽从 `options` 得到的值（先 `set_mode`，再设 `read_only`，因为 `set_mode` 会解除只读）
- Produces（`slot_pool.py`）:
  - `WARM_S = 900.0`
  - `async def spawn_private_slot(host, root: Path, session: Path) -> RuntimeSlot`：`session` 必须已存在；槽满时先让 host 腾位置，全是 `pinned` 时抛 `Refusal(code="project_busy")`；**不调用 `_activate`**
  - `def slot_is_claimed(host, slot) -> bool`：`host._active is slot` 或 `host._active_by_project.get(slot.project_key) is slot`
  - `def take_warm_slot(host, root: Path) -> RuntimeSlot | None`：属于 `root`、空闲、没被认领的留着槽
  - `async def release_private_slot(host, slot, *, keep_warm_s: float = 0.0) -> None`：被认领 → 什么都不做；`keep_warm_s > 0` 且空闲 → 切到一张新的懒会话（`runtime.use_new_session()`）并记下留到何时；否则 `host._drop(slot.key)`
  - `def evict_cold_warm_slots(host, now: float | None = None) -> int`：关掉留过头的槽，返回关了几个
- Produces（`tests/automation_helpers.py`）: 假的 `prepare`（返回 `_Runtime` / `_Chat` / `_Broker` 的 `PreparedFrontend`）、`make_host(tmp_path, *, max_slots=4, prepare=None) -> tuple[RpcHost, list[dict]]`（返回 host 与它的输出帧）、`call(host, writes, request) -> dict`、`real_prepare(stream_fn)`（用真的 `bootstrap.prepare`）、`hanging_stream()`（永不结束的模型流）。写法照现在的 `tests/test_automations_rpc.py`，那份文件在 Task 12 删除。

- [ ] **Step 1: 写失败的测试** `tests/test_slot_pool.py`

```python
async def test_a_private_slot_never_becomes_active(tmp_path): ...        # host.active 不变；_active_by_project 里没有新项目
async def test_a_private_slot_needs_a_free_slot(tmp_path): ...           # max_slots=2 且都 busy → Refusal，code == "project_busy"
async def test_an_unattended_slot_refuses_confirmations_at_once(prepared_runtime, app_env):
    # 用 tests/test_permissions.py 里的假工具构造一次读受保护凭证的调用
    # set_unattended(True) 后 gate.check 立刻返回 (False, reason)
    # set_unattended(False) 后同一个调用不再立刻返回（asyncio.wait_for(..., 0.2) 超时）
async def test_an_unattended_ask_says_there_is_no_ui(prepared_runtime, app_env): ...
async def test_reset_settings_matches_a_fresh_slot(prepared_runtime, app_env): ...
def test_slot_is_claimed_only_after_activation(tmp_path): ...
async def test_release_keeps_a_warm_slot_then_evicts_it(tmp_path): ...
```

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run pytest -q tests/test_slot_pool.py` — Expected: FAIL
- [ ] **Step 3: 实现 `slot.py` 的两个方法与 `slot_pool.py`**
- [ ] **Step 4: 跑测试确认通过** — Run: `uv run pytest -q tests/test_slot_pool.py tests/test_automations_rpc.py` — Expected: PASS（v1 的 rpc 测试此时还在，也要绿）
- [ ] **Step 5: Commit** — `git commit -m "feat(rpc): private background slots for unattended runs"`

---

### Task 7: 跑一轮

**Files:**
- Create: `zenagent/app/automation_run.py`（无头运行与在槽里跑一轮共用的东西）、`zenagent/cli/rpc/automation_exec.py`
- Modify: `zenagent/app/run_wiring.py`（把 `_terminal_error` 提升为公开的 `terminal_error`，保留旧名作别名）
- Test: `tests/test_automation_run.py`、`tests/test_automation_exec.py`

**Interfaces:**
- Consumes: Task 2 的 `Task`、`RunRecord`、`TaskStore`、`RunLog`、`new_run_id`；Task 5 的 `records.automation_start`；Task 6 的 `spawn_private_slot` / `take_warm_slot` / `release_private_slot` / `set_unattended` / `reset_settings` / `WARM_S`
- Produces（`app/automation_run.py`——在 `app/` 下，所以无头运行也能用，不必 import `cli/`）:
  - `class RunSetupError(Exception)`，属性 `error: str`
  - `wrap_prompt(task: Task, run_number: int, now: float) -> str`
  - `prepare_run_session(task: Task, run_number: int, now: float) -> Path`：铸会话路径（`zenagent.agent.session.unique_session_path(root=Path(task.project))`）、建目录、建空文件、写标题 `<标题> · 第 N 次`；项目目录不存在或 `OSError` 时抛 `RunSetupError`
  - `classify_outcome(runtime, chat, *, stopped: bool, timed_out: bool, now: float) -> dict`：终态那一行的字段 `{status, termination, error, summary, cost, ended_at, duration_ms}`
- Produces（`cli/rpc/automation_exec.py`）:
  - `@dataclass class LiveRun`：`row: RunRecord`、`slot: RuntimeSlot`、`idle: asyncio.Task`、`watchdog: asyncio.Task`、`stop: asyncio.Event`
  - `async def begin(host, task: Task, *, trigger: str, missed: int, anchor: int, now: float) -> LiveRun`。没有空闲槽时抛 `Refusal(code="project_busy")`；项目目录不存在、会话建不出来、模型解析不了时抛 `RunSetupError`
  - `async def settle(host, live: LiveRun, *, timeout_s: float, keep_warm_s: float, now: Callable[[], float]) -> RunRecord`：返回终态的那一行，**不写盘**
  - `def request_stop(live: LiveRun) -> None`
  - `def warm_window(tasks: list[Task], project: str, now: float) -> float`：该项目有启用中的任务在 900 秒内到期 → `900.0`，否则 `0.0`

`begin` 的顺序（spec §7.5 第 1–6 步）：`prepare_run_session` → 拿槽（先 `take_warm_slot`，命中就 `runtime.switch_session(session)`；否则 `spawn_private_slot`）→ `set_unattended(True)`、`runtime.auto_titler = None` → 追加 `automation_start` 元记录 → 模型（`apply_model_switch`，不成功就 `RunSetupError`）、`runtime.set_mode("auto")`、`runtime.guard.read_only = (task.permission == "read-only")`、思考强度 → `update_run_scope(runtime, kind="automation", label=task.title)` → 追加一行 `running`、把任务的 `run_count` 与 `anchor_at` 写下去 → `chat.submit(wrap_prompt(...))`。

`settle` 的做法：`asyncio.wait({idle, watchdog, stop 的等待}, FIRST_COMPLETED)`。`stop` 被置位或看门狗到点 → `chat.abort()`，然后 `asyncio.wait_for(asyncio.shield(idle), timeout=60)` 等它收尾。然后调 `classify_outcome`。收尾时 `set_unattended(False)`、`reset_settings(host._options)`、`release_private_slot(...)`。

`classify_outcome`：`stopped` → `stopped`；`timed_out` → `timeout`；否则按 `status_for_termination(runtime.agent.termination)`，`aborted` 记成 `stopped`。`error` 取 `terminal_error(runtime.agent.messages)`；`summary` 只在 `done` 时取 `chat.last_assistant_text()[:500]`；`cost` 取账本里这一轮那一行的 `cost`；`duration_ms` 由 `now` 与 `started_at` 相减。

`wrap_prompt` 的意思沿用 v1：一行 `[automation] <标题> · 第 N 次 · <时间>`，一段"这个会话由自动化任务启动，没人在看，`ask` 会直接返回，结论写成可以直接读的汇报"，然后是用户的原文，一字不改。

- [ ] **Step 1: 写失败的测试** `tests/test_automation_exec.py`（`make_host(..., prepare=real_prepare(sequenced_stream(["结论"])))`）

```python
async def test_begin_opens_a_private_slot_and_starts_the_run(tmp_path): ...   # 有一行 running；会话有 automation start；用户当前槽没变
async def test_settle_records_done_with_a_summary_and_restores_the_slot(tmp_path): ...
async def test_the_watchdog_aborts_and_records_timeout(tmp_path): ...          # hanging_stream，timeout_s=0.05
async def test_stop_aborts_and_records_stopped(tmp_path): ...
async def test_a_provider_error_is_failed_with_its_reason(tmp_path): ...       # prepared_runtime 的 fail 流
async def test_a_missing_project_is_a_failed_run_without_a_slot(tmp_path): ... # RunSetupError，error 含 "project directory"
@pytest.mark.skipif(sys.platform == "win32", reason="chmod")
async def test_an_unwritable_session_dir_frees_the_slot(tmp_path): ...         # Review Focus 4：目录 chmod 0o500 → RunSetupError；槽没有被留下
async def test_a_warm_slot_is_reused_by_the_next_run(tmp_path): ...
def test_warm_window(tmp_path): ...
async def test_the_run_session_is_titled_and_the_auto_titler_is_off(tmp_path): ...   # 标题 == "日报 · 第 1 次"；runtime.auto_titler is None
async def test_an_auto_run_keeps_the_three_hard_refusals(prepared_runtime, app_env):
    # 用 tests/test_permissions.py 的假工具：指向 / 的删除被拒；读受保护凭证当场被拒；
    # [tools] deny 的工具被拒；rm -rf ./build 被放行（把这个边界如实钉住）
async def test_a_read_only_run_cannot_write(prepared_runtime, app_env): ...
```

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run pytest -q tests/test_automation_exec.py` — Expected: FAIL
- [ ] **Step 3: 实现 `automation_exec.py`**，并把 `terminal_error` 提升为公开
- [ ] **Step 4: 跑测试确认通过** — Run: `uv run pytest -q tests/test_automation_exec.py` — Expected: PASS
- [ ] **Step 5: Commit** — `git commit -m "feat(automations): run one round in a private unattended slot"`

---

### Task 8: 调度器

**Files:**
- Create: `zenagent/cli/rpc/automations.py`
- Test: `tests/test_automation_scheduler.py`

**Interfaces:**
- Consumes: Task 2–3、Task 7 的全部接口；`file_lock.try_lock` / `unlock`
- Produces:
  - `WAKE_CAP_S = 5.0`、`MAX_CONCURRENT_RUNS = 1`、`STOP_GRACE_S = 5.0`
  - `@dataclass class Queued`：`task: Task`、`trigger: str`、`missed: int`、`anchor: int`、`slot: float`、`reason: str = ""`（`""` 或 `"no-slot"`）
  - `class AutomationScheduler(host, *, clock=time.time, sleep=asyncio.sleep)`：`active`（只读属性）、`async start() -> bool`、`async stop() -> None`、`wake() -> None`、`async tick(now: float | None = None) -> int`、`async run_now(key: str) -> tuple[Task, RunRecord | None, bool]`（任务、已经开始的那一行或 `None`、是否在排队）、`async stop_run(key: str) -> bool`、`in_flight() -> dict[str, RunRecord]`、`queued() -> list[Queued]`、`notify(reason, *, task_id="", run_id="", status="") -> None`
  - 模块级登记处：`active_scheduler() -> AutomationScheduler | None`、`set_scheduler(scheduler | None) -> None`（rpc 操作从这里找调度器；测试可以放一个桩）
  - `async def attach(host, *, enabled: bool) -> None`、`async def detach() -> None`：`attach` 调用迁移与清理（Task 10 接上，此任务先是空操作）、建调度器、`set_scheduler`、`enabled` 时 `await start()`；`detach` 调 `set_scheduler(None)` 与 `stop()`

推送帧（经 `host._send`）：`{"type": "event", "event": {"type": "automation_changed", "reason": "run_started" | "run_finished" | "tasks_changed", "task_id": …, "run_id": …, "status": …}}`。

`tick` 的顺序：

1. `tasks.json` 的 mtime 变了且不是自己写的 → 重新读，推 `tasks_changed`。
2. `start()` 之后的第一次：把遗留的 `running` 行改写成 `interrupted`（`ended_at` 取会话文件的修改时间，没有文件就用 `started_at`），任务的 `anchor_at` 退回那一行的 `anchor`；把 `expired_once_tasks` 标成 `expired`。
3. `due_tasks(...)`。项目目录不存在的任务不排队，直接记一行 `failed`（错误"project directory does not exist"），把 `anchor_at` 挪到当下。
4. 其余到期的进队列；已经有运行在跑或已在队列里的不重复进。
5. 只要没到 `MAX_CONCURRENT_RUNS` 且队列非空，就取队首（手动的最前，其余按时间点）：`begin` 抛 `Refusal(project_busy)` → 标 `reason="no-slot"` 留在队列；抛 `RunSetupError` → 记一行 `failed`、挪 `anchor_at`；成功 → 登记、起一个 `_run_to_end` 任务、推 `run_started`。
6. `evict_cold_warm_slots`。返回这次启动了几轮。

`_run_to_end`：`settle(...)` → `RunLog.append(row)` → `done` 且（`once` 或 `run_count >= max_runs`）时把任务标成 `completed` → `RunLog.prune(task.id, task.keep_runs)`，把被移除的行里**未被认领**（`records.session_origin(path) == "automation"`）的会话文件移进回收目录（与 `session delete` 同一个去处）→ 推 `run_finished`。

循环：`while not stopped: await tick(); await sleep(min(最近到期距离, WAKE_CAP_S))`；`wake()` 置一个事件把 `sleep` 提前打断。`start()` 用 `try_lock(scheduler_lock_path())`，拿不到就 `active = False` 并返回 `False`。`stop()` 对每个在跑的运行 `request_stop`，最多等 `STOP_GRACE_S`，然后取消并放锁。

- [ ] **Step 1: 写失败的测试** `tests/test_automation_scheduler.py`（用一个记录 `delay`、由测试放行的假 `sleep`；`clock` 也用假的，由测试推进）

```python
async def test_a_due_task_runs_and_the_user_slots_stay_put(tmp_path): ...
async def test_run_now_starts_within_the_call(tmp_path): ...          # 返回的那一行 status == "running"
async def test_stop_run_records_stopped(tmp_path): ...
async def test_no_free_slot_queues_then_runs_when_one_frees(tmp_path): # queued()[0].reason == "no-slot"
async def test_two_due_tasks_run_one_at_a_time(tmp_path): ...
async def test_startup_marks_interrupted_and_catches_up(tmp_path):     # 先写一行 running；start 之后它是 interrupted，anchor 退回，随后补跑
async def test_a_second_scheduler_stays_inactive(tmp_path):            # 先 try_lock 占住；start() 返回 False；run_now 抛 Refusal
async def test_a_vanished_project_is_failed_and_the_loop_survives(tmp_path): ...   # Review Focus 3；下一个 tick 照常
async def test_an_external_edit_is_seen_on_the_next_tick(tmp_path): ...            # 改文件 mtime → 推 tasks_changed
async def test_push_frames_on_start_finish_and_change(tmp_path): ...
async def test_a_finished_once_task_completes_and_old_runs_are_pruned(tmp_path): ...
```

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run pytest -q tests/test_automation_scheduler.py` — Expected: FAIL
- [ ] **Step 3: 实现 `automations.py`**
- [ ] **Step 4: 跑测试确认通过** — Run: `uv run pytest -q tests/test_automation_scheduler.py` — Expected: PASS
- [ ] **Step 5: Commit** — `git commit -m "feat(automations): the in-host scheduler"`

---

### Task 9: rpc 操作、启动接线、保持唤醒

**Files:**
- Modify: `zenagent/cli/rpc/ops_automations.py`（重写）、`zenagent/cli/rpc/protocol/_host.py`（替换 v1 的 `automations` 声明并加三个形状）、`zenagent/cli/rpc/cli.py`、`desktop/src/rpc/wire.gen.ts`（生成）
- Create: `zenagent/cli/rpc/power_watch.py`
- Delete（保持桌面端可编译）: `desktop/src/ui/AutomationsPanel.tsx`、`desktop/src/ui/AutomationsPanel.module.css`、`desktop/src/state/automations.ts`、`desktop/src/state/automationsStore.ts`、`desktop/tests/automations.test.ts`
- Delete（测的是旧 op）: `tests/test_automations_rpc.py`
- Modify: `desktop/src/ui/rightbar/RightPanel.tsx`（去掉 tab）、`desktop/src/state/stores.ts:213,249`（`showTab` 的联合类型去掉 `'automations'`）、`desktop/src/i18n/messages.ts` 的 `'panel.automations'` 两个 key
- Test: `tests/test_automations_ops.py`（新）、`tests/test_power_watch.py`

**Interfaces:**
- Consumes: Task 8 的 `active_scheduler()`；Task 2、3 的读取接口
- Produces（wire，camelCase；请求字段 snake_case）:
  - 形状 `AutomationRunView`（`RunRecord.to_json()` 的键）、`AutomationTaskView`（任务的全部字段 + `status`、`nextDue: float | null`、`lastRun: AutomationRunView | null`、`current: AutomationCurrent | null`）、`AutomationCurrent`（`run: AutomationRunView | null`、`queued: bool`、`reason: string`）
  - `automations list` → `{tasks: [AutomationTaskView], warnings: [string], schedulerActive: bool}`
  - `automations get {task_id}` → `{task, runs: [AutomationRunView]}`（最近 50 条）
  - `automations create {title, prompt, project, schedule, permission?, model?, thinking?, timeout_minutes?, max_runs?, keep_runs?}` → `{task}`
  - `automations update {task_id, …同上的可选字段}` → `{task}`
  - `automations delete {task_id}` → `{removed: bool}`、`set_enabled {task_id, enabled}` → `{task}`、`run_now {task_id}` → `{task}`、`stop {task_id}` → `{stopped: bool}`
  - `automations preview {schedule}` → `{valid: bool, problem: string | null, next: [float]}`：用 `Schedule.from_json` 与 `next_slot` 算出从现在起接下来的三个时间点（`once` 已经过去的可以不足三个）；`schedule` 不合法时 `valid` 为假、`problem` 是一句人话
- Produces（`cli.py`）: `zen rpc --automations`；`_run` 里调 `attach(host, enabled=args.automations)`，`finally` 里 `detach()`
- Produces（`power_watch.py`）: `class PowerWatcher(host, *, keep_awake=None, interval_s=2.0)`，`poll() -> None`（有槽在跑就 `hold`，一个都没有且正持有就 `release`）、`async run()`

操作的语义：

- `create`：`project` 必须是存在的目录；`title` 唯一；`anchor_at`、`created_at` 设为当下；其余默认值同 Task 2。
- `update`：改了 `schedule` → `anchor_at` 设为当下；把已完成或已过期的 `once` 任务改回 `active`。其它字段的修改不动 `anchor_at`。
- `set_enabled`：开 → `active`，从 `paused` 来时 `anchor_at` 设为当下；关 → `paused`，正在跑的那一轮照跑完。
- `run_now` / `stop`：没有活动的调度器（`schedulerActive` 为假）时抛 `Refusal(code="scheduler_inactive", message="another Zen instance is scheduling")`，不假装成功。
- 每个写操作（`create` / `update` / `delete` / `set_enabled`）成功之后调一次活动调度器的 `wake()`，它不必等到下一个 5 秒的节拍。
- `delete`：移进回收目录的规则与 `_run_to_end` 的清理相同（未认领的运行会话）。
- `list` / `get` 不需要调度器也能用。

- [ ] **Step 1: 写失败的测试** `tests/test_automations_ops.py`（用 `tests/automation_helpers.py`）

```python
async def test_ops_work_with_no_project_open(tmp_path): ...
async def test_create_validates_the_project_and_unique_title(tmp_path): ...
async def test_update_moves_the_anchor_only_when_the_schedule_changes(tmp_path): ...
async def test_set_enabled_pauses_and_resumes(tmp_path): ...
async def test_run_now_and_stop_need_a_scheduler(tmp_path): ...      # 放一个桩调度器：被调用；拿掉后 Refusal
async def test_delete_trashes_unclaimed_run_sessions(tmp_path): ...
async def test_list_reports_next_due_and_last_run(tmp_path): ...
async def test_preview_reports_three_slots_or_a_problem(tmp_path): ...   # daily → 三个递增的时间点；{"kind": "nope"} → valid is False
async def test_every_write_wakes_the_scheduler(tmp_path): ...             # 桩调度器记录 wake() 的次数
```

`tests/test_power_watch.py`：
```python
def test_poll_holds_while_any_slot_is_busy_and_releases_after(): ...
def test_poll_respects_a_disabled_preference(): ...
```

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run pytest -q tests/test_automations_ops.py tests/test_power_watch.py` — Expected: FAIL
- [ ] **Step 3: 重写 `ops_automations.py` 与协议声明，改 `cli.py`，实现 `power_watch.py`**（`_run` 里 `asyncio.create_task(PowerWatcher(host).run())`，`finally` 里取消）
- [ ] **Step 4: 重新生成 wire，删除上面列出的 v1 桌面文件与 `tests/test_automations_rpc.py`**（它测的是旧 op，新的覆盖在 `tests/test_automations_ops.py`），去掉右栏的 tab — Run: `uv run python scripts/gen_rpc_ts.py`
- [ ] **Step 5: 桌面端仍然可编译** — Run: `cd desktop && pnpm exec tsc --noEmit && pnpm test` — Expected: 无类型错误；`node --test` 全绿
- [ ] **Step 6: Python 侧** — Run: `uv run pytest -q && uv run python scripts/gen_rpc_ts.py --check` — Expected: 全绿；第二条命令无输出、退出码 0
- [ ] **Step 7: Commit** — `git commit -m "feat(rpc): automations ops over the in-host scheduler; drop the v1 panel"`

---

### Task 10: CLI、无头运行、迁移、清理旧单元

**Files:**
- Create: `zenagent/app/automation_migrate.py`、`zenagent/cli/legacy_daemon.py`
- Modify: `zenagent/app/automation_run.py`（加 `run_headless` 与登记处）、`zenagent/cli/automationscmd.py`（重写）、`zenagent/cli/main.py:433`、`zenagent/cli/rpc/automations.py`（`attach` 里接上迁移）
- Delete: `zenagent/cli/daemon.py`、`zenagent/cli/daemon_service.py`、`tests/test_automations_cli.py`、`tests/test_daemon_loop.py`、`tests/test_daemon_install.py`
- Test: `tests/test_automation_headless.py`、`tests/test_automation_migrate.py`、`tests/test_automations_cli.py`（新）

**Interfaces:**
- Produces（`automation_run.py`）:
  - `async def run_headless(task: Task, *, trigger: str = "manual", now: float | None = None, timeout_s: float | None = None) -> RunRecord`：在当前进程里无头跑一轮——`bootstrap.prepare(RuntimeOptions(root=…, model_id=…, thinking=…, read_only=…, mode="auto"), assume_yes=True, views=False)`，复用 `prepare_run_session` 与 `classify_outcome`（新会话、标题、`automation_start` 元记录、`automation` 的账本标记、看门狗），行已经追加进 `runs.jsonl`，任务的 `run_count` 与 `anchor_at` 已经更新
  - `set_live_runner(hook: Callable[[Task], Awaitable[RunRecord | None]] | None) -> None`、`live_runner() -> … | None`：同进程里有调度器时，"运行"交给它
- Produces（`automation_migrate.py`）:
  - `needs_migration() -> bool`：`tasks.json` 不存在且 `projects_root()` 下至少有一个 v1 的 `automations.json`
  - `migrate_v1(now: float) -> list[Task]`
  - `legacy_units() -> list[Path]`、`remove_legacy_units(units: list[Path]) -> list[str]`（返回清掉的标签）
- Produces（`legacy_daemon.py`）: `def farewell() -> int`：打印"调度器现在内置于 Zen 桌面应用"，清掉旧单元，返回 0
- CLI（spec §7.11 的命令与 flag，不变）：`list [--all] [--json]`、`show <id|标题>`、`add --title … --prompt … [--project 目录] <时间表 flag 之一> [--model] [--thinking] [--read-only] [--timeout 30m] [--max-runs N]`、`edit`、`enable` / `disable` / `rm`、`history`、`run`。默认作用于当前目录所属的项目，不在项目根时只有 `--project` 或 `--all` 可用。

迁移的对应关系：`title` ← `name`；项目根取同目录 `meta.json` 的 `root`（读不到就跳过这一条）；`daily HH:MM` 原样；`every Nm` → `every Nm`；`every Nh` → `every Nh@00`；`timeout_s` 换算成分钟（向上取整）；`enabled` → `active` / `paused`；权限 `auto`；`anchor_at` = 迁移时刻。旧文件原地保留、从此不读。清单元：launchd 的 `~/Library/LaunchAgents/com.zenagent.daemon*.plist`（`launchctl bootout gui/<uid>/<label>` 后删除），systemd 的 `~/.config/systemd/user/zenagent-daemon-*.service`（`systemctl --user disable --now` 后删除）；只在对应平台上执行，路径通过参数注入以便测试。

- [ ] **Step 1: 写失败的测试**

`tests/test_automation_headless.py`：
```python
async def test_run_headless_writes_a_session_a_row_and_updates_the_task(tmp_path, app_env): ...
async def test_a_live_runner_hook_replaces_the_headless_run(tmp_path): ...
def test_a_headless_run_moves_the_anchor_so_the_scheduler_waits(tmp_path): ...   # Review Focus 2：跑完后 due_tasks 里没有它
```

`tests/test_automation_migrate.py`：
```python
def test_v1_jobs_become_tasks_and_old_files_stay(tmp_path): ...
def test_migration_runs_once(tmp_path): ...
def test_legacy_units_are_unloaded_and_removed(tmp_path): ...      # launchctl / systemctl 调用打桩
```

`tests/test_automations_cli.py`（在进程内调 `automationscmd.main([...])`）：
```python
def test_add_list_show_history(tmp_path, capsys): ...
def test_list_says_the_desktop_app_schedules(tmp_path, capsys): ...   # 输出含 "desktop app"
def test_enable_disable_rm_edit(tmp_path): ...
def test_zen_daemon_says_goodbye_and_cleans_up(tmp_path): ...         # zenagent.cli.main.main(["daemon"])
```

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run pytest -q tests/test_automation_headless.py tests/test_automation_migrate.py` — Expected: FAIL
- [ ] **Step 3: 实现三个新模块、重写 CLI**；`cli/main.py` 的 `daemon` 分支改调 `legacy_daemon.farewell()`；`attach()` 在建调度器之前 `if needs_migration(): migrate_v1(time.time())`，并 `remove_legacy_units(legacy_units())`
- [ ] **Step 4: 跑测试确认通过** — Run: `uv run pytest -q` — Expected: 全绿。删掉 `cli/daemon.py` 之后还引用它的只剩本任务已删除的三份测试；其余 v1 测试只依赖 `app/automations.py` 与 `app/automation_runner.py`，它们到 Task 12 才删
- [ ] **Step 5: Commit** — `git commit -m "feat(automations): CLI over the new store, headless runs, v1 migration"`

---

### Task 11: agent 工具与提示词

**Files:**
- Modify: `zenagent/tools/automations.py`、`zenagent/prompts/blocks/tools/automations.md`、`zenagent/prompts/blocks/tools/automation_edit.md`、`zenagent/prompts/spec.py`（`PROMPT_VERSION` 加一）、`zenagent/prompts/CHANGELOG.md`、`tests/golden/prompts/tools.json`（生成）、`zenagent/cli/rpc/automations.py`（`attach` 时 `set_live_runner`）
- Test: `tests/test_tools_automations.py`（重写）

**Interfaces:**
- Consumes: `TaskStore`、`find_task`、`Schedule.parse`、`RunLog`、`run_headless` / `live_runner`
- Produces: 工具名不变（`automations` 只读、`automation_edit` 可写），参数改为：
  - `automations`：`action: list | show`，`id`（show 用，可以是 id 或标题）。只列本工具所在项目的任务
  - `automation_edit`：`action: create | update | delete | run`，`id`（create 之外必填），`title`、`prompt`、`schedule`（Task 1 的字符串写法）、`permission: auto | read-only`、`model`、`thinking`、`timeout_minutes`、`max_runs`、`enabled`
  - `PERMISSION_NOTICE` 换成两档的原文（spec §7.10 的那两行）

两段工具描述各不超过 600 字符，必须写明：任务只在 Zen 桌面应用运行期间按计划执行；`run` 在桌面端的会话里立刻可见，在终端里是当场无头跑一轮。

- [ ] **Step 1: 重写失败的测试** `tests/test_tools_automations.py`

```python
async def test_list_and_show_are_scoped_to_the_project(tmp_path): ...
async def test_create_update_delete(tmp_path): ...
async def test_run_uses_the_live_runner_when_present(tmp_path): ...
async def test_create_reports_a_bad_schedule(tmp_path): ...
def test_descriptions_say_the_desktop_app_schedules(): ...
```

- [ ] **Step 2: 跑测试确认失败** — Run: `uv run pytest -q tests/test_tools_automations.py tests/test_permissions.py tests/test_prompts_budget.py` — Expected: FAIL
- [ ] **Step 3: 实现工具与两段描述**；`attach()` 调 `set_live_runner(...)`，`detach()` 清掉
- [ ] **Step 4: 重新生成 golden 并确认通过** — Run: `uv run python scripts/prompt_goldens.py && uv run pytest -q tests/test_tools_automations.py tests/test_permissions.py tests/test_prompts_budget.py` — Expected: PASS
- [ ] **Step 5: Commit** — `git commit -m "feat(tools): automation tools over the new store"`

---

### Task 12: 删除 v1、文档、全量门禁

**Files:**
- Delete: `zenagent/app/automations.py`、`zenagent/app/automation_runner.py`、`tests/test_automation_runner.py`、`tests/test_automations_due.py`、`tests/test_automations_schedule.py`、`tests/test_automations_store.py`
- Modify: `docs/guide/automations.md`（重写）、`tests/test_docs_automations.py`、`docs/guide/commands.md`、`docs/guide/rpc-sdk.md`、`docs/frontend-matrix.md`、`docs/README.md`、`CHANGELOG.md`
- Modify（历史文档保留，只在顶部加一行「已由 `2026-11-28-automations-redo-design.md` 取代」）: `docs/superpowers/specs/2026-11-26-automations-design.md`、`docs/superpowers/specs/2026-11-26-automations-tool-design.md`
- Test: `tests/test_docs_automations.py`（重写）

- [ ] **Step 1: 重写文档测试**（子命令清单换成新的：`add`、`list`、`show`、`edit`、`enable`、`disable`、`rm`、`history`、`run`；并断言 `zen daemon install` 不再出现在指南里、`tasks.json` 与 `runs.jsonl` 出现）
- [ ] **Step 2: 重写 `docs/guide/automations.md`**：一句话（调度在桌面端，关了就停，错过补跑）、任务字段、六种时间表、到期规则的四条结果、两档权限的原文、CLI 用法、agent 工具、`automations` 这一域的 op 与推送帧、v1 迁移
- [ ] **Step 3: 同步其它文档与 `CHANGELOG.md`**（按文件里现有条目的格式，在顶部加一条）
- [ ] **Step 4: 删除上面列出的 v1 文件**；`grep -rn "app.automations import\|cli.daemon\|automation_runner" zenagent tests docs --include='*.py' --include='*.md'` 应当只剩 `docs/superpowers/` 下的历史文档
- [ ] **Step 5: 全量门禁** — Run: `bash scripts/check.sh` — Expected: 全绿
- [ ] **Step 6: Commit** — `git commit -m "refactor(automations): remove the v1 daemon and document the in-host scheduler"`

---

## Self-Review 记录

- **规格覆盖**：§7.1 Task 2；§7.2 Task 1、3；§7.3 Task 2；§7.4 Task 8、9；§7.5 Task 6、7、8；§7.6 的后端部分 Task 5、7、8、9；§7.7 Task 8、9；§7.9 Task 4、9；§7.10 Task 7（`begin` 设置权限）与 Task 11（工具的提示）；§7.11 Task 10、11；§7.12 Task 10、12。§7.8（桌面端界面）与 §7.6 的导航在桌面端计划里。
- **留给桌面端计划的验收项**：spec §11 的 20–26。
