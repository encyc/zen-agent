# Swarm 功能架构对齐与缺陷修复实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修复 `backup/pre-revert-d115f46d` 分支上 swarm 功能的架构漏洞与 ADR 违约项，使其真正兑现「动词而非模式」、隔离安全、预算门禁、ID 一致性与前端可用性，并通过全量门禁 `bash scripts/check.sh`。

**Architecture:** 坚持「无模式状态位、不写 `workspace.json`、重启不复活」的核心原则，将 `/swarm` 收敛为**单轮闭环的并行扇出**：`/swarm <需求>` 激活 `swarm`/`swarm_merge` 并真实关闭主 Agent 的 `write_file`/`edit_file`（D4），`swarm(action="dispatch")` 并行运行该批 worker（仍实时推 `SubagentEventFrame` 且支持随时取消）并等待本批全部落终态后返回汇总，避免 turn 提前结束 disarm 导致后续 worker 成为孤儿。子代理黑名单显式封死 `swarm`/`swarm_merge` 防止递归与越权合并；ledger 与 scheduler 统一使用 `new_swarm_id()` 保证 RPC `list`/`roster`/`cancel` 对齐；预算上限在调度器准入循环中真实生效；前端修复 stale closure 并透传 `project`。

**Tech Stack:** Python 3.11+ (`asyncio`, `pytest`, `uv`), Git worktree, TypeScript / React (`desktop/`), JSONL RPC (`PROTOCOL_VERSION = 6`).

**Spec:** `docs/decisions/2026-12-11-swarm-fanout.md` 与 `docs/internals/swarm.md`

## Global Constraints

- 必须通过 `bash scripts/check.sh`（ruff、mypy、shape budget、`gen_rpc_ts.py --check`、`check_worktrees.py`、`pytest -q` 全绿）。
- 严格遵守分层：`app/swarm/*` 仅向下依赖，不新增 `Runtime` 属性（保持 `WeakKeyDictionary` 挂载），不新增 `RpcHost` 方法（继续通过 `ops_swarm.py` 自由函数分发）。
- 结构预算：`docs/architecture/budget.json` 只许降不许放宽；新旧函数控制在 80 行以内、类不超过 20 个公开方法。
- 平台可移植：禁止模块级 POSIX-only import（`fcntl`/`pty`/`termios` 等）。
- 测试全离线隔离：所有测试使用 `tmp_path` 与假 `StreamFn`，禁止读写用户真实 `~/.zenagent` 或仓库根 `.zenagent/`。

## Review Focus

以下 5 类高危故障模式是本次 Review 发现、且原 90 个单元测试未覆盖的盲区，每条都已在对应 Task 中绑定了回归测试：

1. **Worker 递归派工与越权合并**：armed 状态下 `runtime.tool_registry.active()` 包含 `swarm`/`swarm_merge`，未进 `_CHILD_TOOL_DENYLIST` 会导致只读 worker 拿到 `swarm`、auto worker 拿到 `swarm_merge`（Task 2 钉死）。
2. **`swarm_id` 文件名与内存对象不一致**：`wiring.py` 用秒级时间戳建 ledger 却没把 `swarm_id` 传给 `SwarmScheduler`，导致 `list` 查到的 ID 调 `cancel` 永远返回 `swarm_idle`（Task 3 & Task 7 钉死）。
3. **多 worker 异步提前 disarm 与 `submit` 竞态**：主 turn 提前结束回收工具，或 `create_task(_disarm_after_run)` 早于 `submit` 执行、或会话正忙时提前 disarm（Task 4 钉死）。
4. **失败/取消 worker 的半成品被自动 commit 成可合并分支，且预算上限为死代码**：`over_budget()` 从未被调度器调用，且 `failed`/`cancelled` 仍走 `git add -A && commit`（Task 5 钉死）。
5. **前端轮询 stale closure 与跨项目读错账本**：`SwarmPanel` 的 `useEffect` 捕获初始空 `state`，且 `swarmStore` 未透传 `panelProject` 给 RPC（Task 6 钉死）。

---

### Task 1: 更新 ADR 与内部文档，锁定生命周期与 D8 一期边界

**Files:**
- Modify: `docs/decisions/2026-12-11-swarm-fanout.md`
- Modify: `docs/internals/swarm.md`

**Interfaces:**
- Consumes: 现有 ADR 12 条决策与 `docs/internals/swarm.md` 不变量表
- Produces: 更新后的权威设计约定（单轮批次收口语义、D8 一期边界、失败不自动提交）

- [ ] **Step 1: 更新 `docs/decisions/2026-12-11-swarm-fanout.md` 修订注记**

在 D2、D8、D12 中补充精确修订（保留原决策编号，不重写历史背景）：
- D2 补充：`swarm(action="dispatch")` 在单次 armed run 内并行跑完该批次所有 worker 后返回汇总（流式过程仍通过 `SubagentEventFrame` 实时外推，且可随时通过 RPC `cancel` 中止），从而严格保证「授权生命周期 = 一次 run」，不会出现后续 worker 落地时工具已 disarm 的断链。
- D8 补充：一期实现明确只开放 `plan`（只读）与 `auto`（worktree 内受限写入）；`ask` 在配置层保留兼容但按只读执行，待审批帧协议支持 worker 归属后再开启。
- D12 补充：`failed` / `cancelled` 的 worker 不自动 commit 半成品分支，保留 worktree 现场供排查；仅 `done` 且有改动时提交命名分支。

- [ ] **Step 2: 同步更新 `docs/internals/swarm.md` 数据流与不变量**

将数据流图中的 `first_settled() → 第一个 worker 落终态就返回` 更新为 `drain() → 并行跑完本批所有 worker（支持取消与预算中止）后返回汇总`，并在失败模式中同步「`failed`/`cancelled` 不自动 commit、保留现场」。

- [ ] **Step 3: 核对文档链接与格式**

Run: `uv run pytest -q tests/test_docs_commands.py`
Expected: PASS

- [ ] **Step 4: Commit**

```bash
git add docs/decisions/2026-12-11-swarm-fanout.md docs/internals/swarm.md
git commit -m "docs(swarm): align ADR and internals on single-run batch lifecycle and D8 scope"
```

---

### Task 2: 封死子代理递归派工与越权合并漏洞

**Files:**
- Modify: `zenagent/agent/subagents_runtime.py`
- Test: `tests/test_swarm_dispatch.py`

**Interfaces:**
- Consumes: `zenagent.agent.subagents_runtime.child_allowed`
- Produces: `_CHILD_TOOL_DENYLIST` 包含 `"swarm"` 与 `"swarm_merge"`

- [ ] **Step 1: Write the failing test in `tests/test_swarm_dispatch.py`**

```python
def test_worker_never_sees_swarm_or_swarm_merge_even_in_auto_mode(tmp_path):
    """Armed parent active tools include swarm/swarm_merge; workers must never inherit them."""
    from zenagent.agent.protocol import AgentTool
    from zenagent.agent.subagents_runtime import child_allowed

    async def noop(_id, _args, abort=None, on_update=None):
        raise AssertionError("should not run")

    swarm_tool = AgentTool(name="swarm", description="d", parameters={}, approval="read", execute=noop)
    merge_tool = AgentTool(name="swarm_merge", description="d", parameters={}, approval="write", execute=noop)

    assert child_allowed(swarm_tool, auto=False) is False
    assert child_allowed(swarm_tool, auto=True) is False
    assert child_allowed(merge_tool, auto=False) is False
    assert child_allowed(merge_tool, auto=True) is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_swarm_dispatch.py::test_worker_never_sees_swarm_or_swarm_merge_even_in_auto_mode -v`
Expected: FAIL (`assert True is False`)

- [ ] **Step 3: Update `_CHILD_TOOL_DENYLIST` in `zenagent/agent/subagents_runtime.py`**

在 `zenagent/agent/subagents_runtime.py` 第 67 行将 `_CHILD_TOOL_DENYLIST` 更新为：
```python
_CHILD_TOOL_DENYLIST = frozenset({"task", "ask", "wait", "todo", "rewind", "swarm", "swarm_merge"})
```

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/test_swarm_dispatch.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/agent/subagents_runtime.py tests/test_swarm_dispatch.py
git commit -m "fix(swarm): block swarm and swarm_merge from child tool set"
```

---

### Task 3: 修复 `swarm_id` 错位、`DispatchRequest` 丢字段与 `worktree` 配置接线

**Files:**
- Modify: `zenagent/app/swarm/wiring.py`
- Modify: `zenagent/app/swarm/scheduler.py`
- Modify: `zenagent/app/swarm/tools.py`
- Test: `tests/test_swarm_scheduler.py`
- Test: `tests/test_swarm_tools.py`

**Interfaces:**
- Consumes: `zenagent.app.swarm.ledger.new_swarm_id`
- Produces:
  - `SwarmScheduler._requests: dict[str, DispatchRequest]`（完整保留每个 `dispatch_id` 的 `model`、`note`、`worktree`）
  - `wiring.py` 中 `scheduler_for(None)` 生成唯一 `sid = new_swarm_id()` 并同时传入 `store.ledger(sid)` 与 `SwarmScheduler(..., swarm_id=sid)`
  - `build_swarm_tools(..., default_worktree: Callable[[], bool] | None = None)`

- [ ] **Step 1: Write failing tests in `tests/test_swarm_scheduler.py` and `tests/test_swarm_tools.py`**

在 `tests/test_swarm_scheduler.py` 增加 `test_dispatch_preserves_model_and_note_for_runner`：
```python
@pytest.mark.asyncio
async def test_dispatch_preserves_model_and_note_for_runner(tmp_path):
    seen: list[DispatchRequest] = []

    async def runner(record, role, worktree, request):
        seen.append(request)
        return {"status": "ok", "summary": "done"}

    scheduler = SwarmScheduler(
        root=tmp_path,
        ledger=SwarmLedger(tmp_path / "sw-1.jsonl"),
        roles={"tester": SwarmRole(name="tester", mode="plan")},
        runner=runner,
        swarm_id="sw-1",
    )
    await scheduler.start([
        DispatchRequest(role="tester", task="check", worktree=False, model="openai/gpt-4o", note="focus on auth"),
    ])
    assert len(seen) == 1
    assert seen[0].model == "openai/gpt-4o"
    assert seen[0].note == "focus on auth"
```

在 `tests/test_swarm_tools.py` 增加 `test_dispatch_honors_default_worktree_false`：
断言当 `build_swarm_tools(..., default_worktree=lambda: False)` 且任务对象未显式指定 `"worktree"` 时，传入 `start` 的 `DispatchRequest.worktree is False`。

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_swarm_scheduler.py::test_dispatch_preserves_model_and_note_for_runner tests/test_swarm_tools.py::test_dispatch_honors_default_worktree_false -v`
Expected: FAIL

- [ ] **Step 3: Implement fixes in `scheduler.py`, `wiring.py`, and `tools.py`**

1. `zenagent/app/swarm/scheduler.py`:
   - 在 `SwarmScheduler.__init__` 增加 `self._requests: dict[str, DispatchRequest] = {}`。
   - 在 `plan()` 中写入 `self._requests[ident] = request`。
   - 在 `_run_one()` 中优先读取 `self._requests.get(record.dispatch_id)`，仅在缺失时回退构造 `DispatchRequest(role=record.role, task=record.task, worktree=record.isolated)`。
2. `zenagent/app/swarm/wiring.py`:
   - 导入 `new_swarm_id`，在 `scheduler_for(None)` 中生成 `sid = new_swarm_id()`，同时传给 `store.ledger(sid)` 与 `SwarmScheduler(..., swarm_id=sid)`。
   - 向 `build_swarm_tools` 传入 `default_worktree=lambda: bool(swarm_config.worktree)`。
   - 在 `start()` 入口检查 `if arm.busy: raise RuntimeError("a swarm batch is already running in this session")`，并用 `try ... finally: arm.busy = False` 保护。
3. `zenagent/app/swarm/tools.py`:
   - `build_swarm_tools` 新增可选参数 `default_worktree: Callable[[], bool] | None = None`（默认 `lambda: True`）。
   - 解析 `tasks` 时使用 `worktree=bool(item["worktree"]) if "worktree" in item else default_wt()`。
   - `execute` 捕获 `start()` 抛出的 `RuntimeError` 并返回 `_text(str(exc), error=True)`。

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/test_swarm_scheduler.py tests/test_swarm_tools.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/swarm/scheduler.py zenagent/app/swarm/wiring.py zenagent/app/swarm/tools.py tests/test_swarm_scheduler.py tests/test_swarm_tools.py
git commit -m "fix(swarm): align swarm_id with ledger, preserve request fields, and honor worktree config"
```

---

### Task 4: 兑现 D4（主 Agent 禁写）与单轮闭环生命周期

**Files:**
- Modify: `zenagent/app/swarm/wiring.py`
- Modify: `zenagent/app/swarm_commands.py`
- Test: `tests/test_swarm_arm.py`

**Interfaces:**
- Consumes: `SwarmLive`、`SwarmArm`、`SwarmScheduler.launch`
- Produces:
  - `SwarmLive.suspended_tools: dict[str, bool]`（记录 arm 前 `write_file`/`edit_file` 的激活状态）
  - `arm_tools(runtime, request) -> str`（激活 `swarm`/`swarm_merge` 且禁用 `write_file`/`edit_file`）
  - `disarm_tools(runtime, token) -> bool`（关闭 `swarm`/`swarm_merge` 且按 `suspended_tools` 精确恢复 `write_file`/`edit_file`）
  - `wiring.py::start()` 等待整批 `drain` 完成，不再提前 120s 脱离成孤儿

- [ ] **Step 1: Write failing tests in `tests/test_swarm_arm.py`**

新增两个测试：
1. `test_arm_tools_disables_main_write_tools_and_disarm_restores_them`：构造带 `write_file`（active）、`edit_file`（active）、`read_file`（active）、`bash`（active）及 `swarm`/`swarm_merge`（inactive）的 fake runtime，断言：
   - `arm_tools` 后 `active()` 包含 `swarm`, `swarm_merge`, `read_file`, `bash`，**不包含** `write_file`, `edit_file`；
   - `disarm_tools` 后 `write_file`, `edit_file` 恢复为 active，`swarm`, `swarm_merge` 回到 inactive；
   - 若某工具 arm 前原本就是 inactive，disarm 后仍保持 inactive。
2. `test_run_swarm_command_disarms_only_after_submit_and_idle`：验证 `run_swarm_command` 先 `await submit(...)` 再注册 disarm 任务；若 `submit` 抛异常则立即 `disarm_tools` 不泄露 armed 状态。

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_swarm_arm.py -v`
Expected: FAIL

- [ ] **Step 3: Implement D4 enforcement, single-run batch await, and safe disarm**

1. `zenagent/app/swarm/wiring.py`:
   - 定义 `_MAIN_WRITE_TOOLS = ("write_file", "edit_file")`。
   - `SwarmLive.__slots__` 增加 `"suspended_tools"`（初始化为 `dict[str, bool]`）。
   - `arm_tools()` 在激活 `state.tools` 的同时，对 `_MAIN_WRITE_TOOLS` 记录其当前是否在 `runtime.tool_registry.active()` 中，若为 True 则调用 `set_active(name, False)`；随后同步 `runtime.agent.tools = list(runtime.tool_registry.active())`。
   - `disarm_tools()` 仅在 `state.arm.disarm(token)` 返回 True 时，关闭 `state.tools` 并按 `state.suspended_tools` 恢复原本 active 的写工具，清空 `state.suspended_tools`，同步 `runtime.agent.tools`。
   - `start()` 中改为 `state.drain = scheduler.launch(requests)` 后 `await state.drain`（在 `try ... finally` 中清理 `arm.busy = False` 与 `state.drain = None`，并触发 `on_ensemble`）。
2. `zenagent/app/swarm_commands.py`:
   - 调整顺序：先 `try: await submit(arm_prompt(request))`；若 `submit` 抛异常则在 `except` 中立刻 `disarm_tools(runtime, token)` 并重抛；成功后才 `asyncio.create_task(_disarm_after_run())`。

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/test_swarm_arm.py tests/test_swarm_e2e.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/swarm/wiring.py zenagent/app/swarm_commands.py tests/test_swarm_arm.py
git commit -m "fix(swarm): enforce D4 write-tool disablement and single-run batch lifecycle"
```

---

### Task 5: 兑现 D10（派工前脏检查）与 D12（预算硬门禁 + 失败不自动提交 + 协作式取消）

**Files:**
- Modify: `zenagent/app/swarm/scheduler.py`
- Modify: `zenagent/app/swarm/wiring.py`
- Modify: `zenagent/app/swarm/tools.py`
- Test: `tests/test_swarm_scheduler.py`
- Test: `tests/test_swarm_workspace.py`

**Interfaces:**
- Consumes: `SwarmConfig.max_cost`, `SwarmConfig.max_tokens`, `check_main_clean`, `get_task_manager().cancel`
- Produces:
  - `SwarmScheduler(..., max_cost: float = 0.0, max_tokens: int = 0)`
  - `SwarmScheduler.budget_stopped: str`（预算撞线原因，供工具返回明确报错提示问人）
  - `SwarmScheduler.ensure_clean_before_dispatch(requests)`（派工前若含 `worktree=True` 检查主 checkout 干净）

- [ ] **Step 1: Write failing tests in `tests/test_swarm_scheduler.py`**

新增 3 个测试：
1. `test_drain_stops_admitting_when_budget_exceeded`：设 `max_concurrent=1, max_cost=0.5`，派 2 个 worker，第 1 个返回 `cost=0.6`；断言第 2 个不会被运行，终态为 `cancelled`（`reason` 含 `budget`），且 `scheduler.budget_stopped` 非空。
2. `test_failed_worker_does_not_commit_partial_branch`：真 git 仓下，worker 改了文件后抛异常（`failed`）；断言 `record.branch == ""`（未生成可合并分支），且 `record.worktree` 路径保留以便排查。
3. `test_dispatch_refuses_dirty_main_checkout`：真 git 仓下主 checkout 有未提交改动，调用 `swarm(action="dispatch")` 返回 `is_error=True` 且文案包含 `uncommitted changes`，不启动任何 worker。

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_swarm_scheduler.py -k "budget_exceeded or partial_branch or dirty_main" -v`
Expected: FAIL

- [ ] **Step 3: Implement budget gate, pre-dispatch clean check, failure preservation, and cooperative cancel**

1. `zenagent/app/swarm/scheduler.py`:
   - `SwarmScheduler.__init__` 新增 `max_cost: float = 0.0, max_tokens: int = 0` 与 `self.budget_stopped: str = ""`。
   - `drain()` 在每次准入 `self._pending` 前检查 `reason = self.over_budget(self.max_cost, self.max_tokens)`；若非空，记录 `self.budget_stopped = reason`，将剩余 `self._pending` 全部 settle 为 `cancelled`（`reason=reason`），不再启动新 worker。
   - `_run_one()` 仅在 `status == "done"` 时调用 `finalize_worktree(worktree, keep=True)` 提交分支并移除 worktree；若 `status in ("failed", "cancelled")`，**不执行 `git add -A && commit`**，保留 `worktree` 目录（`branch=""`）并在 `record.worktree` 中保留路径。
   - `cancel()` 在 `task.cancel()` 前，先遍历当前 running 记录中已有 `task_id` 的任务调用 `get_task_manager().cancel(record.task_id)` 实现协作式中止，再等待 `CANCEL_GRACE_S` 后硬 cancel。
2. `zenagent/app/swarm/wiring.py`:
   - `scheduler_for(None)` 与 `restore()` 传入 `max_cost=swarm_config.max_cost, max_tokens=swarm_config.max_tokens`。
3. `zenagent/app/swarm/tools.py`:
   - `dispatch` 在 `start()` 前，若 `any(r.worktree for r in requests)`，校验主 checkout 干净（`repo_root` 存在且 `check_main_clean(root)` 为 `None`），若脏则返回 `is_error=True` 并提示用户先提交、stash 或指定 `worktree: false`。
   - `start()` 返回后若 `scheduler.budget_stopped` 非空，返回 `_text(body + f"\n\nstopped: {scheduler.budget_stopped}. Ask the user whether to raise the budget or merge what finished.", summary.to_json(), error=True)`。

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/test_swarm_scheduler.py tests/test_swarm_workspace.py tests/test_swarm_tools.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/swarm/scheduler.py zenagent/app/swarm/wiring.py zenagent/app/swarm/tools.py tests/test_swarm_scheduler.py tests/test_swarm_workspace.py
git commit -m "fix(swarm): enforce budget gate, pre-dispatch clean check, and safe failure handling"
```

---

### Task 6: 修复 Desktop 前端 `SwarmPanel` 的 stale closure 与 `project` 透传

**Files:**
- Modify: `desktop/src/state/swarmStore.ts`
- Modify: `desktop/src/ui/rightbar/SwarmPanel.tsx`
- Test: `desktop/tests/swarmStore.test.ts`
- Test: `desktop/tests/swarmPanel.test.ts`

**Interfaces:**
- Consumes: `SwarmState`, `SendFn`
- Produces:
  - `refreshSwarm(state: SwarmState, send: SendFn, swarmId?: string, project?: string): Promise<SwarmState>`
  - `cancelSwarm(state: SwarmState, send: SendFn, project?: string): Promise<SwarmState>`

- [ ] **Step 1: Write failing tests in `desktop/tests/swarmStore.test.ts`**

新增 `test('refreshSwarm and cancelSwarm forward project when provided')`：传入 `project = '/repo/a'`，断言发出的 `list`、`roster`、`cancel` 请求 payload 均包含 `project: '/repo/a'`。

- [ ] **Step 2: Run desktop tests to verify failure**

Run: `node --test desktop/tests/swarmStore.test.ts`
Expected: FAIL

- [ ] **Step 3: Update `swarmStore.ts` and `SwarmPanel.tsx`**

1. `desktop/src/state/swarmStore.ts`：
   - `refreshSwarm` 与 `cancelSwarm` 接受可选参数 `project?: string`，在 `project` 非空时将其并入发送给 `send(...)` 的 payload。
2. `desktop/src/ui/rightbar/SwarmPanel.tsx`：
   - 新增 `const stateRef = useRef(state); stateRef.current = state;`。
   - `useEffect` 的 `tick` 中调用 `refreshSwarm(stateRef.current, send, undefined, project || undefined)`，消除 stale closure；`refresh` 与 `onCancel` 同样使用 `stateRef.current` 并传入 `project || undefined`。

- [ ] **Step 4: Run desktop tests to verify pass**

Run: `node --test desktop/tests/swarmStore.test.ts desktop/tests/swarmPanel.test.ts desktop/tests/swarmRoster.test.ts`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add desktop/src/state/swarmStore.ts desktop/src/ui/rightbar/SwarmPanel.tsx desktop/tests/swarmStore.test.ts desktop/tests/swarmPanel.test.ts
git commit -m "fix(desktop): eliminate SwarmPanel stale closure and forward project to swarm RPC"
```

---

### Task 7: 补全 `Runtime` + `RpcHost` 真实集成回归测试并过全量门禁

**Files:**
- Modify: `tests/test_rpc_swarm.py`
- Modify: `tests/test_swarm_e2e.py`

**Interfaces:**
- Consumes: `handle_swarm_op`, `build_swarm_wiring`, `arm_tools`, `disarm_tools`
- Produces: 覆盖端到端 RPC `list → roster → cancel` 与真实 `Runtime` 隔离闭环的回归测试

- [ ] **Step 1: Add RPC integration test in `tests/test_rpc_swarm.py`**

新增 `test_handle_swarm_op_list_roster_and_cancel_use_consistent_swarm_id`：
- 通过真实 `build_swarm_wiring` 构造 scheduler 并启动一个挂起中的 worker；
- 调用 `handle_swarm_op(host, {"type": "swarm", "op": "list"}, "req-1")` 拿到 `swarms[0]`；
- 用该 ID 调用 `op="roster"` 断言返回 `running` 记录；
- 用该 ID 调用 `op="cancel"` 断言 `ok is True`（不再报 `swarm_idle`）且记录落终态 `cancelled`。

- [ ] **Step 2: Add Runtime E2E regression test in `tests/test_swarm_e2e.py`**

新增 `test_armed_run_hides_main_write_tools_and_blocks_child_swarm_tools`：
- 验证真实 bootstrap + `arm_tools` 后，主 agent 工具集不含 `write_file`/`edit_file` 且含 `swarm`/`swarm_merge`；
- 派发一个 `implementer` worker，断言其收到的 `child.tools` 既不含 `swarm` 也不含 `swarm_merge`。

- [ ] **Step 3: Run targeted tests**

Run: `uv run pytest -q tests/test_swarm*.py tests/test_rpc_swarm.py`
Expected: PASS

- [ ] **Step 4: Run full repository gate `bash scripts/check.sh`**

Run: `bash scripts/check.sh`
Expected: exit 0（ruff、mypy、shape budget、`gen_rpc_ts.py --check`、`check_worktrees.py`、全量 `pytest -q` 全部通过）

- [ ] **Step 5: Commit**

```bash
git add tests/test_rpc_swarm.py tests/test_swarm_e2e.py
git commit -m "test(swarm): add RPC and runtime integration regressions for id alignment and tool isolation"
```
