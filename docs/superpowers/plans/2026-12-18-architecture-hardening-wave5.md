# ZenAgent Architecture Hardening Wave 5 Implementation Plan — Bot Turn Isolation

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 继续关闭 P1-4 Bot 控制面：每轮重建委派默认上下文，委派预算随子轮消费递减，配额账本只记本轮增量，`ask_approval` 在 `approval.mode=auto` 下仍强制进入确认 gate；并串行化同一 delegation session 的并发子轮。

**Architecture:** `DelegationContext` 继续是值对象但预算字段改为可由工具在本轮扣减；`_install_delegation_tool` 每轮覆盖 `_DelegationHolder.default_ctx`；`BotSlot` 增加上次已记账的 usage 快照，`_record_slot_usage` 记差值；`_apply_unattended_policy` 为 `ask_approval` 暂切 `runtime.gate` mode 并在 `_reset_unattended_policy` 还原；`run_delegated_turn` 外层用 `_sessions[session_key].lock` 串行化，防止同 hop 并发抢同一 slot。完整的 pre-charge 模型请求上限与真实跨进程预算原子性留到后续（本波只做到“按结果扣减并阻止后续委派”）。

**Spec:** [2026-12-18 架构评估](../../reviews/2026-12-18-architecture-assessment.md) — P1-4。

## Global Constraints

- 只在 `architecture-hardening` worktree 提交；不合并 main、不 push（本轮之前 main 已 fast-forward 到 `f83cd7ac`）。
- TDD：每 task 先 RED，再实现、回归、提交；不抬高 `check_shape` 预算。
- 不改 Bot spec 外部 schema；不破坏现有单轮/既有测试。新增 BotSlot 字段必须带默认值。
- `Disclosure` 记录范围：token budget 仅做结果扣减，不做模型请求前的原子预占；quota 增量以单调累计为基线，compaction 引起总量下降时重置基线（不记负值）。

## Review Focus

- **Per-turn context**：同一 slot 连续 human turn / trigger turn，`_DelegationHolder.default_ctx` 的 root_session_key、deadline、unattended_policy 必须每轮刷新；不会复用上轮过期 deadline/root；`ctx` 显式路径不被错误清掉。
- **预算**：`DelegationContext.remaining_token_budget` 被本轮 `tokens_used` 扣减（不为负），后续 delegate 被 `DelegationError("budget_exhausted")` 拒绝；child_ctx 的扣减不污染父/兄弟；返回 `tokens_used` 仍正确。
- **配额**：同一 slot 连续两轮只把总 usage 的增量写入 usage_daily；新建 resumed slot 的既有 transcript baseline 不重复记账；compaction 后累计下降不记负数；runs 计数仍每 turn +1。
- **审批**：`trigger.unattended_policy="ask"` 且 BotSpec `interaction.approval.mode="auto"` 时，`runtime.gate.mode` 在 turn 内为 `ask`（不会 auto 直接放行），turn 后恢复原 mode；read_only/deny_writes 旧行为保持。
- **delegated 并发**：同一 `session_key` 的两个 `run_delegated_turn` 不重叠执行 `_turn_runner`；不同 session_key 仍并行；超时/取消后锁能释放。
- **测试真实性**：断言实际 mode/额度 ledger/并发重叠，而不是只测 helper。

---

### Task 1: 每轮刷新 delegation default context 并扣减 token_budget

**Files:**
- Modify: `zenagent/bot/delegation.py`, `zenagent/bot/gateway.py`
- Test: `tests/bot/test_delegation.py`

**Interfaces:**
- `DelegationContext` 取消 `frozen=True`（仍是普通 dataclass），允许 `remaining_token_budget` 被本轮工具扣减。
- `_install_delegation_tool`: holder 已存在时也把新构造出的 `default_ctx` 赋给 `holder.default_ctx`；不无条件动 `holder.ctx`（调用方显式路径保留）。
- `make_delegate_to_bot_tool.execute`: `result = await gateway.run_delegated_turn(...)` 成功后，用 `result.get("tokens_used", 0)` 对本次 `active_ctx.remaining_token_budget` 做 `max(0, remaining - spent)` 扣减；`guard.check` 每次用当前 `ctx_provider()` 的值，所以后续调用会看到扣减。
- `ctx_provider` 返回的同一对象（默认 holder.active()）必须被原地扣减；新 child_ctx 不共享父对象。

- [ ] **Step 1: RED 测试**
  1. `test_delegation_holder_default_context_refreshes_each_turn`：`_FakeRuntime` 的 BotSlot 连续两次 `_install_delegation_tool(root_session_key="root-1"/"root-2", unattended_policy=...)`；assert `holder.active().root_session_key` 切到 root-2、unattended policy 切到新值、deadline 增大（用 `await asyncio.sleep(0.01)` 或替换 `time.monotonic`）。
  2. 改 `test_delegate_tool_returns_structured_results_and_errors`：把 `_ctx()` 保存到变量，第一次 delegate 返回 12 tokens 后 assert `ctx.remaining_token_budget == 988`；追加一个 `_FakeGateway.result = {"status":"ok",...,"tokens_used":1000}` 的调用后 assert 剩余为 0，再下一次调用返回 `budget_exhausted` 且 gateway.calls 没增加。
  3. 加兄弟隔离断言：父 ctx 扣减后，另一个 `child_ctx`/独立 `_ctx(budget=1000)` 仍是满额（新 child 对象本来就是新值，主要是防止原地修改共享 `_ctx()` 默认对象）。
- [ ] **Step 2: RED**
  `uv run pytest -q tests/bot/test_delegation.py`
- [ ] **Step 3: 实现**
  - 取消 `DelegationContext` frozen；`execute` 成功返回后扣减。
  - `_install_delegation_tool` 已存在 holder 也赋 `holder.default_ctx = default_ctx`，保留 `holder.ctx`。
  - 不要修改 `guard.check` 逻辑；它会读当前 active_ctx。
- [ ] **Step 4: GREEN + 静态**
  `uv run pytest -q tests/bot/test_delegation.py tests/bot/test_gateway.py tests/bot/test_triggers.py`
  ruff/mypy/shape。
- [ ] **Step 5: 提交**
  `git commit -m "fix(bot): refresh delegation context and spend turn budget"`

---

### Task 2: 配额只记本轮增量

**Files:**
- Modify: `zenagent/bot/gateway.py`
- Test: `tests/bot/test_quota_and_kms.py`（或 `tests/bot/test_gateway.py`）

**Interfaces:**
- `BotSlot` 新增 `usage_recorded: tuple[int, int, float] | None = None`。
- `_slot_usage_totals(slot) -> tuple[int,int,float]`：从 `usage_total(runtime.agent.messages)` 得到 `tokens_in(input+cache_read), tokens_out, total.cost.total`；无 runtime/异常返回 `(0,0,0.0)`。
- `_record_slot_usage(spec, slot, runs=1)`: current=该函数；prev=`slot.usage_recorded or (0,0,0.0)`；delta 每项 `max(0, current-prev)`；然后 `slot.usage_recorded=current`；若 delta 全 0 且 runs==0 return，否则 `self._quota.record(..., tokens_in=delta_in, tokens_out=delta_out, cost_usd=delta_cost, runs=runs)`。
- `_get_or_spawn_slot` 新建 slot 后设置 `slot.usage_recorded = self._slot_usage_totals(slot)`（resumed transcript 不被当新消费）；已有 slot 不重置 baseline。
- `_slot_tokens` 可改用 totals 的 `tokens_in?` 但不要改变返回值语义以免影响 delegation token 计算。

- [ ] **Step 1: RED 测试**
  `tests/bot/test_quota_and_kms.py` 加 async/同步 test：
  ```python
  # 用 fake slot runtime 的 agent.messages 放 AssistantMessage(usage=Usage(input=100,output=50,cost=Cost total .4))
  # gw._quota = QuotaGuard(store, clock=fixed) 或直接用 store.get_usage_daily(day)
  # 调两次 _record_slot_usage，首次 100/50/.4，第二次 messages 追加 usage 30/20/.3 后应只新增 30/20/.3，
  # store 最终 tokens_in 130, tokens_out 70, cost .7, runs 2（不是 230/140/1.4）
  ```
  加 baseline 测试：slot 已有 messages 时 `_get_or_spawn_slot` 创建后 first `_record_slot_usage` 不把它计入（delta 0 / 不写 or zero record），之后新增才计。
- [ ] **Step 2: RED**
  `uv run pytest -q tests/bot/test_quota_and_kms.py`
- [ ] **Step 3: 实现**
  按上面接口。
- [ ] **Step 4: GREEN + 静态**
  `uv run pytest -q tests/bot/test_quota_and_kms.py tests/bot/test_gateway.py tests/bot/test_delegation.py tests/bot/test_triggers.py`
- [ ] **Step 5: 提交**
  `git commit -m "fix(bot): record only per-turn quota deltas"`

---

### Task 3: `ask_approval` 强制执行确认 gate + delegation session 锁

**Files:**
- Modify: `zenagent/bot/gateway.py`, `tests/bot/test_triggers.py`, `tests/bot/test_delegation.py`
- Test helper additions: `_bot(..., approval_mode="ask")`（写入 `interaction.approval.mode`），`_trigger(..., unattended_policy="read")` 或直接传 doc。

**Interfaces:**
- `BotSlot` 新增 `policy_prev_mode: str | None = None`。
- `_apply_unattended_policy` 接受 `ask_approval`：
  - 保存 `slot.policy_prev_mode = gate.mode`（只在本次 turn 首次 apply 时）。
  - 对 `ask_approval`：调用 `runtime.gate.set_mode("ask")`，不安装 read-only hook，不改 `_options.read_only`；`slot.unattended_policy = "ask_approval"`。
  - read_only/deny_writes 现有 hook/read_only 逻辑保留。
  - `_reset_unattended_policy` 若 `policy_prev_mode` 非 None：用 `runtime.gate.set_mode(prev)` 恢复，再清 None；同时恢复 hook/read_only。
- `run_delegated_turn` 在入口用 `state = self._sessions.setdefault(session_key, _SessionState()); async with state.lock:` 包装实际执行（可以把原实现改成 `_run_delegated_turn_locked`，公开方法签名保持 keyword-only 参数）。注意 `_SessionState.lock` 也用于入站会话，但 delegation session_key 命名独立；不共享其他 session key 的锁。
- `run_delegated_turn` 的 `if policy in (...)` 包含 `ask_approval`。

- [ ] **Step 1: RED 测试**
  1. `tests/bot/test_triggers.py`: 让 `_bot` 支持 `approval_mode="auto"`，`_trigger` 支持 `unattended_policy="ask"`，加 `test_ask_approval_forces_gate_mode_and_restores`：
     - FakeRuntime 加 `self.gate = _FakeGate(mode="auto")`（提供 `mode` 属性和 `set_mode`）。
     - gateway 的 cu​​stom runner 断言 `ctx.slot.runtime.gate.mode == "ask"`、原 `runtime.agent.before_tool_call` 没被设置 hook；turn 后断言 `gate.mode == "auto"`。
  2. `tests/bot/test_delegation.py`: 并发同一 `session_key` 的两个 `run_delegated_turn`（gateway 用 fake slot factory + 阻塞 runner，记录 entered 次数/overlap），第一个进入后启动第二个并 sleep，assert 只有一次 entered；释放后两个都 ok；再换不同 session_key 证明可并行。或者在现有 delegation timeout test 里加。
  3. 也可只用 `tests/bot/test_gateway.py` 的 slot 若更易复用；优先选现有 fake 构造。
- [ ] **Step 2: RED**
  `uv run pytest -q tests/bot/test_triggers.py tests/bot/test_delegation.py`
- [ ] **Step 3: 实现**
  按接口。注意 `_apply_unattended_policy` 的 early return 及 restore；`_reset_unattended_policy` 若 `slot.unattended_policy` None 不能跳过 prev_mode restore（若 apply 后抛异常也要能恢复；逻辑上 apply 成功才设).
- [ ] **Step 4: GREEN + 静态**
  `uv run pytest -q tests/bot/test_triggers.py tests/bot/test_delegation.py tests/bot/test_gateway.py tests/bot/test_quota_and_kms.py tests/bot/test_cli_and_e2e.py`
- [ ] **Step 5: 提交**
  `git commit -m "fix(bot): enforce ask approval gate and serialize delegated sessions"`

---

## 收尾验证

- `bash scripts/check.sh` 全绿；`git diff --check`。
- 独立 reviewer 审 `f83cd7ac..HEAD`，修 Important 后重跑全量。
- 删除 `.superpowers/sdd/2026-12-18-architecture-hardening-wave5/`。
- 交付摘要记录：本次未做 token_budget 的请求前原子预扣、跨进程配额原子性、Bot P1-4 其余项仍待后续。

## 明确不在本波

token_budget 的模型请求前预占/强制上限、跨进程预算原子性、Bot 其余 P1-4 项（如更大规模 governor），桌面 P1-8、治理 P1-9、job/subagent 生命周期、cwd/跨进程 session 锁、Wave3/4 留下的 minor。
