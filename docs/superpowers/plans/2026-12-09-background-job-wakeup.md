# 后台作业唤醒 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 后台 `bash async` / `task async` 作业跑完后，自动把已收尾的 run 叫回来接着干——agent 不再"等着"，而是干完手里的活就被结果唤醒。

**Architecture:** `agent_loop` 一行不改，照旧在没 tool_use 且无 follow-up 时 break。唤醒发生在 `ChatController._run` 的收尾段：那里已经有 `create_task(self._run(None))` 的续跑路径（今日为 `pending_steering` 服务），本次往触发条件里再加一项"有刚完成、未收的作业"。作业的完成状态读自进程级 `JobManager` / `TaskManager`（它们本来就是唯一事实来源），唤醒前把结果作为一条带边界标记的 `UserMessage` 写进 transcript，并标记 `delivered` 防止重复投递。

**Tech Stack:** Python 3.11+ / asyncio, pytest + pytest-asyncio, dataclasses

**Spec:** `docs/superpowers/specs/2026-12-09-background-job-wakeup-design.md`

## Global Constraints

- `zenagent/agent/loop.py` **不得修改**。串行回合结构是正确设计：一个 assistant 回合的 `tool_calls` 必须在下一个请求前结算完（loop.py:329 的硬规则）。若发现必须改动它，停下来报告，不要擅自改。
- 唤醒只在 `termination == "stop"` 时发生。`aborted` / `error` / `terminate` / cost 上限四种终止一律不唤醒（与现有 continuation 同一条规矩）。
- 注入内容**不得**走 steering 通道装成用户发言。bash 输出是不受信数据，必须带明确边界标记。
- 每用户回合自动唤醒上限 `MAX_AUTO_WAKES = 3`，防止作业生作业把 session 变成常驻守护进程。
- `wait` 对已自动注入过的作业必须**仍然有效**，且**不得重复投递**已完成结果。
- headless（无 `ChatController`）不唤醒。

## Review Focus

- **注入内容被当指令执行**：模型把 `<background-result>` 里的 shell 输出当成用户命令执行。期望：边界块明确标注 untrusted 数据来源，模型只读不当指令。→ Task 2 的测试钉住渲染格式与 `background` 标记。
- **重复投递**：同一作业结果被注入两次（一次自动、一次手动 `wait`）。期望：每个作业结果只进 transcript 一次。→ Task 3 的 `delivered` 测试钉住。
- **唤醒风暴**：作业不断生新作业，run 永不停。期望：每回合最多 3 次自动唤醒后停。→ Task 5 的 counter 测试钉住。
- **错误终止被唤醒**：provider 报错后仍被后台结果拉起。期望：只有 `stop` 唤醒。→ Task 5 的 termination 测试钉住。
- **无 controller 宿主被唤醒**：headless `-p` 一次性调用被拉起。期望：不唤醒，结果留待下次 run。→ Task 5 的宿主门测试钉住。
- **环境性测试失败**：本机 sandbox 限制使 `test_jobs.py` / `test_tools_wait.py` / `test_tools_bash.py` / `test_sandbox.py` 的 33 个测试在 main 上即失败（`sandbox-exec: operation not permitted` / `out of pty devices`）。新增测试必须用桩，不依赖真实 sandbox 或 pty。

---

### Task 1: `UserMessage.background` 标记与 JSONL round-trip

**Files:**
- Modify: `zenagent/types.py:142-162`（`UserMessage` 与 `to_json`）
- Modify: `zenagent/types.py:~330-348`（`from_json` 的 user 分支）
- Test: `tests/test_types.py`

**Interfaces:**
- Produces: `UserMessage.background: bool = False`；`to_json()` 在 True 时输出 `payload["background"] = True`；`from_json` 读回 `d.get("background") is True`。

- [ ] **Step 1: Write the failing test**

在 `tests/test_types.py` 末尾追加：

```python
def test_user_message_background_flag_round_trips():
    message = UserMessage(content="<background-result job=\"bg_1\"/>", timestamp=1,
                          background=True)
    payload = message.to_json()
    assert payload["background"] is True
    assert from_json(payload) == message


def test_user_message_background_defaults_false_and_is_omitted():
    message = UserMessage(content="plain", timestamp=1)
    assert "background" not in message.to_json()
    assert from_json(message.to_json()) == message
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_types.py -k background -v`
Expected: FAIL — `TypeError: __init__() got an unexpected keyword argument 'background'`

- [ ] **Step 3: Implement the flag**

`zenagent/types.py` 的 `UserMessage`，在 `goal: bool = False` 之后加：

```python
    #: True when a background job result was injected by the controller
    #: (provenance only; adapters never read it).
    background: bool = False
```

`to_json()` 里，在 `if self.goal:` 之后加：

```python
        if self.background:
            payload["background"] = True
```

`from_json` 的 user 分支，在 `goal=d.get("goal") is True,` 之后加：

```python
            background=d.get("background") is True,
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_types.py -v`
Expected: PASS（含既有测试无回归）

- [ ] **Step 5: Commit**

```bash
git add zenagent/types.py tests/test_types.py
git commit -m "feat(types): UserMessage.background provenance flag"
```

---

### Task 2: 作业结果的边界块渲染

**Files:**
- Create: `zenagent/app/background_result.py`
- Test: `tests/test_background_result.py`

**Interfaces:**
- Produces: `render_background_result(*, job_id: str, status: str, body: str, exit_code: int | None = None, duration_ms: int | None = None) -> str`；`background_user_message(rendered: str, *, timestamp: int) -> UserMessage`。
- 消费方（Task 5）用这两个函数构造注入消息。

- [ ] **Step 1: Write the failing test**

`tests/test_background_result.py`：

```python
from zenagent.app.background_result import (
    background_user_message,
    render_background_result,
)


def test_render_marks_the_payload_as_untrusted_background_data():
    text = render_background_result(
        job_id="bg_1", status="ok", body="hello", exit_code=0, duration_ms=1234
    )
    assert text.startswith('<background-result job="bg_1"')
    assert 'status="ok"' in text
    assert 'exit_code="0"' in text
    assert text.endswith("</background-result>")
    assert "hello" in text
    assert "untrusted" in text.lower()


def test_render_omits_absent_optional_attributes():
    text = render_background_result(job_id="bg_2", status="failed", body="")
    assert 'exit_code=' not in text
    assert 'duration=' not in text
    assert "</background-result>" in text


def test_message_carries_background_provenance_not_steering():
    message = background_user_message("rendered", timestamp=7)
    assert message.background is True
    assert message.steering is False
    assert message.timestamp == 7
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_background_result.py -v`
Expected: FAIL — `ModuleNotFoundError: zenagent.app.background_result`

- [ ] **Step 3: Implement the renderer**

`zenagent/app/background_result.py`：用 f-string 拼属性（跳过为 `None` 的可选属性），body 原样放块内，块前加一行明确的 untrusted 提示；`background_user_message` 返回 `UserMessage(content=rendered, timestamp=timestamp, background=True)`。

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_background_result.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/background_result.py tests/test_background_result.py
git commit -m "feat(app): render background job results as bounded untrusted blocks"
```

---

### Task 3: `Job.delivered` 与未收作业查询

**Files:**
- Modify: `zenagent/tools/jobs.py`（`Job` dataclass ~line 93-108；`JobManager` 新增方法）
- Test: `tests/test_jobs_delivered.py`

**Interfaces:**
- Produces:
  - `Job.delivered: bool = False`
  - `JobManager.undelivered() -> list[Job]`：返回所有 `status != "running"` 且 `delivered is False` 的作业，按 `started_at` 升序。
  - `JobManager.mark_delivered(job_id: str) -> None`：置位，未知 id 静默忽略。
- 消费方（Task 5）用 `undelivered()` 判断是否该唤醒、用 `mark_delivered()` 收口。

- [ ] **Step 1: Write the failing test**

`tests/test_jobs_delivered.py`（用桩作业，不 spawn 进程、不依赖 sandbox）：

```python
import asyncio

from zenagent.tools.jobs import Job, JobManager


def _job(job_id: str, *, status: str = "ok") -> Job:
    job = Job(id=job_id, command="true", timeout_s=600.0, cwd=".")
    job.status = status
    return job


async def test_undelivered_lists_only_finished_and_unmarked_jobs():
    manager = JobManager()
    running = _job("bg_1", status="running")
    finished = _job("bg_2", status="ok")
    already = _job("bg_3", status="ok")
    already.delivered = True
    manager._jobs.update({"bg_1": running, "bg_2": finished, "bg_3": already})

    assert [job.id for job in manager.undelivered()] == ["bg_2"]


async def test_mark_delivered_clears_it_and_ignores_unknown_ids():
    manager = JobManager()
    job = _job("bg_1")
    manager._jobs["bg_1"] = job

    manager.mark_delivered("bg_1")
    assert job.delivered is True
    assert manager.undelivered() == []
    manager.mark_delivered("nope")  # no raise
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_jobs_delivered.py -v`
Expected: FAIL — `AttributeError: 'JobManager' object has no attribute 'undelivered'`

- [ ] **Step 3: Implement**

`Job` 加字段（`finished_at` 附近）：

```python
    #: True once the controller injected this result into the transcript (or a
    #: wait collected it); guards against double delivery.
    delivered: bool = False
```

`JobManager` 加两个方法：

```python
    def undelivered(self) -> list[Job]:
        """Finished jobs whose result has not reached the transcript yet."""
        return sorted(
            (
                job
                for job in self._jobs.values()
                if not job.running and not job.delivered
            ),
            key=lambda job: (job.started_at, job.id),
        )

    def mark_delivered(self, job_id: str) -> None:
        """Record that a result reached the transcript; unknown ids are ignored."""
        job = self._jobs.get(str(job_id))
        if job is not None:
            job.delivered = True
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_jobs_delivered.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/tools/jobs.py tests/test_jobs_delivered.py
git commit -m "feat(jobs): track delivered results for wakeup"
```

---

### Task 4: `TaskManager` 同样的未收查询

**Files:**
- Modify: `zenagent/agent/task_registry.py`（`TaskRun` ~line 109-140；`TaskManager` 加方法）
- Test: `tests/test_task_delivered.py`

**Interfaces:**
- Produces:
  - `TaskRun.delivered: bool = False`
  - `TaskManager.undelivered() -> list[TaskRun]`：`status != "running"` 且未 delivered，按 `started_at` 升序。
  - `TaskManager.mark_delivered(task_id: str) -> None`
- 说明：`TaskRun` 已有 `spend_reported`，两者职责不同——`spend_reported` 防重复计账，`delivered` 防重复**注入**。不要合并。

- [ ] **Step 1: Write the failing test**

`tests/test_task_delivered.py`：

```python
from zenagent.agent.task_registry import TaskManager, TaskRun


def _run(task_id: str, *, status: str = "ok") -> TaskRun:
    return TaskRun(
        task_id=task_id,
        call_id=f"call_{task_id}",
        name="worker",
        model_id="test/model",
        started_at=1.0,
        status=status,
        envelope="<task-result/>",
    )


def test_undelivered_lists_only_finished_runs():
    manager = TaskManager()
    manager._runs.update(
        {
            "task_1": _run("task_1", status="running"),
            "task_2": _run("task_2"),
        }
    )
    assert [run.task_id for run in manager.undelivered()] == ["task_2"]


def test_mark_delivered_is_idempotent_and_ignores_unknown():
    manager = TaskManager()
    run = _run("task_1")
    manager._runs["task_1"] = run
    manager.mark_delivered("task_1")
    manager.mark_delivered("task_1")
    assert run.delivered is True
    assert manager.undelivered() == []
    manager.mark_delivered("nope")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_task_delivered.py -v`
Expected: FAIL — no attribute `undelivered`

- [ ] **Step 3: Implement**

`TaskRun` 在 `spend_reported` 之后加：

```python
    #: True once the controller injected the envelope into the transcript.
    #: Distinct from ``spend_reported``: that one guards accounting, this one
    #: guards delivery.
    delivered: bool = False
```

`TaskManager` 加：

```python
    def undelivered(self) -> list[TaskRun]:
        """Finished runs whose envelope has not reached the transcript yet."""
        return sorted(
            (
                run
                for run in self._runs.values()
                if run.status != "running" and not run.delivered
            ),
            key=lambda run: (run.started_at, run.task_id),
        )

    def mark_delivered(self, task_id: str) -> None:
        """Record that an envelope reached the transcript; unknown ids ignored."""
        run = self._runs.get(str(task_id))
        if run is not None:
            run.delivered = True
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_task_delivered.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/agent/task_registry.py tests/test_task_delivered.py
git commit -m "feat(task): track delivered envelopes for wakeup"
```

---

### Task 5: `Agent.inject_background_results()` —— 收集、注入、标记

**Files:**
- Modify: `zenagent/agent/agent.py`（`_drive` 附近新增方法）
- Test: `tests/test_agent_background_injection.py`

**Interfaces:**
- Consumes: `render_background_result` / `background_user_message`（Task 2）、`JobManager.undelivered` / `mark_delivered`（Task 3）、`TaskManager.undelivered` / `mark_delivered`（Task 4）。
- Produces: `Agent.inject_background_results() -> int`——同步方法（不 await），把每个未收结果 append 成 `UserMessage` 进 `self._state.messages` 并标记 delivered，返回注入条数。要求 `self.is_idle`，否则返回 0 且不注入。

- [ ] **Step 1: Write the failing test**

`tests/test_agent_background_injection.py`：用 `get_job_manager()` / `get_task_manager()` 的真单例（它们是进程级、可按 loop 重建），塞桩作业进去，断言注入后的 transcript 形态：

```python
import pytest

from zenagent.agent.agent import Agent
from zenagent.app.background_result import render_background_result
from zenagent.tools.jobs import Job, get_job_manager


@pytest.fixture
async def agent_with_job():
    manager = get_job_manager()
    job = Job(id="bg_test_1", command="echo hi", timeout_s=600.0, cwd=".")
    job.status = "ok"
    job.output_buffer_push("hi")   # 按实际 OutputBuffer API 调整
    manager._jobs["bg_test_1"] = job
    yield job
    manager._jobs.pop("bg_test_1", None)


async def test_injects_one_background_message_and_marks_delivered(agent_with_job):
    agent = Agent(...)             # 按 test_agent_class.py 既有构造方式
    count = agent.inject_background_results()

    assert count == 1
    injected = agent.messages[-1]
    assert injected.background is True
    assert '<background-result job="bg_test_1"' in injected.content
    assert agent_with_job.delivered is True
    assert agent.inject_background_results() == 0   # 不重复注入


async def test_does_not_inject_while_running(agent_with_job):
    agent = Agent(...)
    agent._run = object()          # 伪造 running 状态，按实际内部字段
    assert agent.inject_background_results() == 0
    assert agent_with_job.delivered is False
    agent._run = None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_agent_background_injection.py -v`
Expected: FAIL — `AttributeError: 'Agent' object has no attribute 'inject_background_results'`

- [ ] **Step 3: Implement**

`zenagent/agent/agent.py`，在 `continue_` 附近加：

```python
    def inject_background_results(self) -> int:
        """Append finished background results to the transcript; return count.

        Called by the controller after a run ends cleanly: the result of a job
        nobody waited for is data the model did not have, so it re-enters as a
        bounded, non-user message. Delivering it marks the job so a later
        ``wait`` cannot deliver the same result twice.
        """
        if self._run is not None:
            return 0
        injected = 0
        for job in get_job_manager().undelivered():
            self._state.messages.append(
                background_user_message(
                    render_background_result(
                        job_id=job.id,
                        status=job.status,
                        body=job.output,
                        exit_code=job.exit_code,
                        duration_ms=job.duration_ms,
                    ),
                    timestamp=now_ms(),
                )
            )
            get_job_manager().mark_delivered(job.id)
            injected += 1
        for run in get_task_manager().undelivered():
            self._state.messages.append(
                background_user_message(
                    render_background_result(
                        job_id=run.task_id,
                        status=run.status,
                        body=run.envelope,
                    ),
                    timestamp=now_ms(),
                )
            )
            get_task_manager().mark_delivered(run.task_id)
            injected += 1
        return injected
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_agent_background_injection.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/agent/agent.py tests/test_agent_background_injection.py
git commit -m "feat(agent): inject finished background results into the transcript"
```

---

### Task 6: `ChatController` 收尾时唤醒

**Files:**
- Modify: `zenagent/app/chat.py:780-810`（`_run` 的收尾段）
- Test: `tests/test_chat_background_wakeup.py`

**Interfaces:**
- Consumes: `Agent.inject_background_results()`（Task 5）、`Agent.termination`。
- Produces: `ChatController._auto_wakes: int`（每回合计数）、`ChatController.MAX_AUTO_WAKES = 3`（类属性，便于测试覆盖）。

- [ ] **Step 1: Write the failing test**

`tests/test_chat_background_wakeup.py`：参照 `tests/test_app_chat.py` 既有的 fake-runtime 构造方式，覆盖四种判定：

```python
async def test_a_finished_job_wakes_the_run(chat_with_pending_job): ...
    # 断言：收尾后 _task 被重开、transcript 多一条 background 消息

async def test_an_error_termination_is_not_woken(chat_with_pending_job): ...
    # termination="error" → 不注入、不重开

async def test_wakeup_is_capped_at_three_per_turn(chat_with_many_jobs): ...
    # 连续唤醒不超过 MAX_AUTO_WAKES 次

async def test_headless_host_never_wakes(...): ...
    # 无 controller 的路径不调用注入
```

（每个测试用桩 `Job`，不 spawn 进程；具体构造沿用 `test_app_chat.py` 里的 runtime/chat 夹具。）

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_chat_background_wakeup.py -v`
Expected: FAIL — 无唤醒行为

- [ ] **Step 3: Implement**

在 `chat.py` 收尾段的条件里加一项。现有结构：

```python
            continuation = False
            if self.runtime.agent.pending_steering:
                if termination == "stop":
                    continuation = True
                else:
                    self._demote_steering()
```

改为：

```python
            continuation = False
            wake_budget_left = self._auto_wakes < self.MAX_AUTO_WAKES
            if termination == "stop" and wake_budget_left:
                injected = self.runtime.agent.inject_background_results()
                if injected:
                    self._auto_wakes += 1
                    continuation = True
                    self._notify()
            if self.runtime.agent.pending_steering:
                if termination == "stop":
                    continuation = True
                else:
                    self._demote_steering()
```

并在 `submit()`（chat.py:298）里重置 `self._auto_wakes = 0`——新用户回合重新给预算。`__init__` 里初始化 `self._auto_wakes = 0`。

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_chat_background_wakeup.py tests/test_app_chat.py -v`
Expected: PASS（`test_app_chat.py` 无回归）

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/chat.py tests/test_chat_background_wakeup.py
git commit -m "feat(chat): wake a finished run when a background job completes"
```

---

### Task 7: 派发策略提示词

**Files:**
- Modify: `zenagent/prompts/blocks/tools/wait.md`
- Modify: `zenagent/prompts/blocks/tools/bash.md`
- Modify: `zenagent/prompts/blocks/tools/task.md`
- Test: `tests/test_prompt_blocks.py`（若不存在则新建 `tests/test_prompt_dispatch_policy.py`）

**Interfaces:**
- 无代码接口；产出一段模型可读的约束文本。

- [ ] **Step 1: Write the failing test**

断言三份块里各含关键句：

```python
def test_wait_block_states_that_waiting_blocks_the_turn():
    text = tool_description("wait").lower()
    assert "cannot call another tool" in text or "不产" in text or "blocks the turn" in text


def test_wait_results_also_arrive_on_their_own():
    text = tool_description("wait").lower()
    assert "arrive on its own" in text or "wake" in text
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_prompt_dispatch_policy.py -v`
Expected: FAIL

- [ ] **Step 3: Write the prompt text**

`wait.md` 追加（英文，与既有风格一致）：`wait` 阻塞整个回合、期间不产 token 也不能发新调用；后台结果会在 run 收尾后自己回到上下文，只有需要它才能往下走时才 `wait`。

`bash.md` 追加一行：短小确定性命令别 `async`——前台跑同样时间、少一个回合。

`task.md` 追加一行：异步派发后不必立刻 `wait`，先做确定有用的事。

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_prompt_dispatch_policy.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/prompts/blocks/tools/{wait,bash,task}.md tests/test_prompt_dispatch_policy.py
git commit -m "docs(prompts): state the real cost of wait and when to stay async"
```

---

### Task 8: 整支验证与文档

**Files:**
- Modify: `CHANGELOG.md`（Unreleased）
- Modify: `docs/internals/tools-internals.md:140-160`（后台作业章节）

- [ ] **Step 1: 更新 CHANGELOG 与内部文档**

CHANGELOG Unreleased 加一条：后台作业完成后会唤醒已收尾的 run（每回合上限 3 次，仅 stop 终止，headless 不唤醒）。`tools-internals.md` 的后台作业小节补一段说明 `delivered` 语义与注入路径。

- [ ] **Step 2: 跑相关测试面**

Run: `.venv/bin/pytest tests/test_types.py tests/test_background_result.py tests/test_jobs_delivered.py tests/test_task_delivered.py tests/test_agent_background_injection.py tests/test_chat_background_wakeup.py tests/test_app_chat.py -v`
Expected: PASS

- [ ] **Step 3: 跑全量（报告环境性失败）**

Run: `.venv/bin/pytest -q --timeout=180`
Expected: 除本机 sandbox/pty 已知失败（main 上同样 33 个）外无新增失败。**若有新增失败，停下报告，不要提交。**

- [ ] **Step 4: Commit**

```bash
git add CHANGELOG.md docs/internals/tools-internals.md
git commit -m "docs: background job wakeup changelog and internals"
```

---

## Self-Review

**Spec coverage:**
- 待收账 → Task 3 + 4 ✅
- 唤醒（注入 + 续跑）→ Task 5 + 6 ✅
- 注入消息形态（边界块 + `background` 标记）→ Task 1 + 2 ✅
- 两种收口互相转换（wait 仍有效、不重复投递）→ Task 3/4 的 `delivered` + Task 5 的二次注入断言 ✅
- 派发策略提示词 → Task 7 ✅
- 护栏（stop-only / 3 次上限 / headless 不唤醒）→ Task 6 + Review Focus ✅

**已知缺口（需执行时确认，已在任务里标出）：** Task 5、6 的测试夹具需沿用 `tests/test_agent_class.py` / `tests/test_app_chat.py` 的既有构造方式；计划给出断言与目标形状，具体桩代码按既有夹具适配。`Job.output_buffer_push` 是占位名，按 `OutputBuffer` 真实 API 调整。
