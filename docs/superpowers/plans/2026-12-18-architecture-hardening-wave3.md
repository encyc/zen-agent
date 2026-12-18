# ZenAgent Architecture Hardening Wave 3 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 收口 Wave 2 评审留下的 P1-2 缺口：让 ContextGuard/prune 与压缩预算共用同一套 provider-aware 上下文占用；把压缩块从“条数恰好够”改成带提交标记的崩溃一致块；补齐上一轮未写死的 scope/env 接线断言。

**Architecture:** 新建纯 stdlib 的 `zenagent/context_budget.py` 作为占用计算的唯一实现（`context_occupancy` + `projected_occupancy`），`app.support` 只 re-export；`ContextGuard` 持有 `api`，模型切换/重载/清空同步更新。压缩写路径在 summary+tail 之后追加 `compaction_commit` 记录；`_ReplaySession` 只让有匹配提交标记的 `pending` boundary 生效，未提交边界回退到上一个已提交边界（或全文），不再被后续新消息凑够条数后误判为完整。最后补 MCP stdio start、ACP elicitation scope、AcpSession.cancel scope 的真实接线测试。

**Tech Stack:** Python 3.11+、pytest、ruff、mypy；不引入新依赖。

**Spec:** [2026-12-18 架构评估](../../reviews/2026-12-18-architecture-assessment.md) — P1-2 与 Wave 2 评审的 deferred minor。

## Global Constraints

- 只在 `architecture-hardening` worktree（当前分支）提交；不合并 main、不 push。
- TDD：先写 RED 测试，再最小实现，跑相邻回归，提交。每个 task 单独提交。
- 不抬高 `check_shape` 预算；新逻辑放 helper。保持旧 `should_auto_compact(usage, window)`、`ContextGuard(context_window)`、`compaction(tokens, reason)` 的零参兼容。
- 新 record kind 必须进入 `records.KNOWN_KINDS`/`KINDS`/`keep_for_rewrite`，否则 transcript rewrite 会丢提交标记。
- 若遇到与真实接口冲突，做最小合理裁决并在最终摘要记录 ruling。

## Review Focus

- **单一占用口径**：OpenAI/Gemini 的 `Usage.input` 已含 cache；Anthropic 要加 `cache_read + cache_write`；output 计入；最后 assistant 之后的完整消息（不裁剪）计入。ContextGuard 与自动压缩阈值必须使用同一函数。
- **模型切换**：`apply_model_switch`、provider reload、clear selection 后 `guard.api` 与当前 model.api 一致，否则 Anthropic cache 又被少算。
- **压缩崩溃一致性**：新 boundary 是 pending 直到 summary+tail 全写完后 `compaction_commit` 写入。未提交 boundary 即使后面又追加了足量新消息也不能生效；未提交时应能沿用上一个已提交 boundary，完全不丢历史。旧格式 compaction 无 pending/commit 仍需按原语义生效、rewrite 保留提交标记。
- **接线测试**：MCP `StdioTransport.start` 真正把 `_stdio_env` 传进 subprocess；elicitation 请求带 session scope；`AcpSession.cancel()` 传自己的 scope。不要只测 helper。

---

### Task 1: 抽出中立 context_budget，让 ContextGuard 使用 model api

**Files:**
- Add: `zenagent/context_budget.py`
- Modify: `zenagent/app/support.py`, `zenagent/app/commands/compact.py`, `zenagent/config.py`, `zenagent/app/models.py`, `zenagent/app/runtime/provider_reload.py`, `zenagent/app/runtime/assembly.py`, `zenagent/subagent/runtime.py`
- Test: `tests/test_context_budget.py`, `tests/test_config.py`, `tests/test_app_models.py`, `tests/test_runtime_reload_providers.py`

**Interfaces:**
- `zenagent.context_budget.context_occupancy(usage: Usage, api: str) -> int`（从 `app/support.py` 原样迁出）。
- `zenagent.context_budget.projected_occupancy(messages: list[Message], usage: Usage | None, api: str = "") -> int`：`api` 非空用 context_occupancy，否则旧 `input + cache_read`；加上最后一条 AssistantMessage 之后整段消息的 `estimate_prompt_tokens`（不裁剪）。
- `app/support.context_occupancy` 仍是同一函数对象（re-export），旧 imports 不变。
- `ContextGuard(..., api: str = "")`；`token_estimate(messages, last_usage=None, *, api="")`；`naive_overflow_prune(..., *, api="")`；`ContextGuard.transform` 把 `self.api` 传入。
- `apply_model_switch` / `clear_model_selection` / `provider_reload` 同步 `guard.api`；assembly 与 subagent runtime 用 model.api 初始化 guard。

- [ ] **Step 1: 写 RED 测试**
  1. 新建 `tests/test_context_budget.py`：
     ```python
     from zenagent.context_budget import context_occupancy, projected_occupancy
     from zenagent.types import AssistantMessage, TextContent, Usage, UserMessage
     def test_projected_occupancy_includes_full_trailing_tool_result():
         # usage 500 + 5000-char trailing UserMessage 必须明显过 850 阈值；
         # 只看 usage 时是 500。完整估算不得复用摘要裁剪。
     def test_provider_cache_semantics():
         usage = Usage(input=40, cache_read=45, cache_write=10, output=5)
         assert context_occupancy(usage, "anthropic-messages") == 100
         assert context_occupancy(usage, "openai-completions") == 45
     ```
  2. `tests/test_config.py` 补 `token_estimate(..., Usage(input=42, cache_read=8, cache_write=10, output=5), api="anthropic-messages") == 65`、OpenAI == 47（不重复加 cache）；`ContextGuard(10, api="anthropic-messages")` 对 `Usage(input=5, cache_write=5)` 的 event 触发 pruned，而 `ContextGuard(10)` 旧兼容不因这 5 token 触发。
  3. `tests/test_app_models.py` 的 ModelManager switch 断言 `runtime.guard.api == runtime.agent.model.api`；direct `apply_model_switch` 用带 api 的 guard 断言更新。`tests/test_runtime_reload_providers.py` reload 后断言 `rt.guard.api == rt.model.api`（无模型时为 ""）。
- [ ] **Step 2: 运行 RED**
  `uv run pytest -q tests/test_context_budget.py tests/test_config.py tests/test_app_models.py tests/test_runtime_reload_providers.py`
  Expected: 新 module 导入失败、ContextGuard 无 api / 断言失败；旧用例仍跑。
- [ ] **Step 3: 实现**
  新 module 使用 `zenagent.providers.limits.estimate_prompt_tokens` 与 `zenagent.types`；把 `compact.py` 的 `_trailing_message_tokens` / `_projected_occupancy` 迁进去并改 import（删除本地副本）；`app/support.py` 改成 `from zenagent.context_budget import context_occupancy` 并保留 `__all__`。
  `config.py` 的 `token_estimate` / `naive_overflow_prune` 增加 keyword-only api；`ContextGuard` 加 `api: str = ""`；`transform` 传 api。
  装配：`assembly.py` `ContextGuard(model_window_of(model), api=model_api_of(model))`；`subagent/runtime.py` `ContextGuard(model.context_window, api=model.api)`；`models.py` switch 设置 `guard.api=model.api`，clear 设置 `""`；`provider_reload.py` 同步 `runtime.guard.api = model_api_of(runtime.model)`（需要 import）。
- [ ] **Step 4: GREEN**
  `uv run pytest -q tests/test_context_budget.py tests/test_config.py tests/test_app_models.py tests/test_runtime_reload_providers.py tests/test_compact.py tests/test_context_guard.py tests/test_subagent_runtime.py`
- [ ] **Step 5: 提交**
  `git add ... && git commit -m "refactor(context): share provider-aware occupancy with ContextGuard"`

---

### Task 2: 压缩块写入提交标记，回放不被后续消息欺骗

**Files:**
- Modify: `zenagent/app/sessions/records.py`, `zenagent/app/commands/compact.py`
- Test: `tests/test_app_records.py`, `tests/test_compact.py`

**Interfaces:**
- `records.COMPACTION_COMMIT = "compaction_commit"`，加入 `__all__`、`KNOWN_KINDS`、`KINDS`。
- `records.compaction(tokens_before, reason, *, kept=0, commit_id: str | None = None) -> dict`：默认旧 shape 不变；传 commit_id 时增加 `"commitId"` 与 `"pending": True`。
- `records.compaction_commit(commit_id: str) -> dict` = `{"type":"compaction_commit","commitId": commit_id}`。
- `keep_for_rewrite` 同时保留 `COMPACTION` 与 `COMPACTION_COMMIT`；`is_compaction` 仍只认 boundary 本身。
- `_ReplaySession.load`: 新格式 boundary 只有在 records 中存在同 `commitId` 的 `compaction_commit` 才生效；未提交 pending boundary 被排除，并回退到前一个已提交 boundary（若存在）或全文。旧格式 boundary 无 pending 语义不变。`_kept_after_last_compaction` 取最新**有效** boundary 的 kept。
- 写路径（`compact_in_run` 和 `compact`）共用 helper：生成 `uuid4().hex` commit_id → append boundary(pending, commit_id) → append summary → append tail → append commit record → `session.load()`。写失败/中途中止没有 commit，回放安全。

- [ ] **Step 1: 写 RED 测试**
  1. `tests/test_app_records.py`: `compaction(..., commit_id="c1")` shape 含 `pending: True, commitId: "c1"`；无 commit_id 旧 shape 不变；`compaction_commit("c1")` shape；`COMPACTION_COMMIT in KINDS/KNOWN_KINDS`，`keep_for_rewrite()` 两个都返回 True。
  2. `tests/test_compact.py` 新 async 测试：
     ```python
     async def test_uncommitted_compaction_is_ignored_even_after_new_messages():
         # 写完整历史 m0,m1,m2；手动 append pending boundary(kept=1)+summary+tail1（无 commit）
         # 再追加足够多的新消息，使 boundary 后的总条数 >= 1+kept
         # open_session(path).load() 必须不采用该 boundary（应回退全文/上一已提交段），
         # 新消息与缺失 tail 都不得被悄悄丢掉；若把 boundary 当有效会漏掉原 tail。
     async def test_successful_compact_writes_commit_and_replays_summary_tail():
         # await compact(agent, session)；records 中有 compaction + 同 id 的 compaction_commit；
         # open_session(path).load() == agent.messages。
     async def test_uncommitted_boundary_falls_back_to_previous_committed_boundary():
         # 先有一个已提交边界，再写一个未提交边界+summary但缺 tail，再追加新消息；
         # load 使用上一个已提交段，不启用新边界，也不回到全部原始历史。
     ```
  3. 必要时更新 `test_compact` 中逐记录断言（新增 commit record 不应破坏按 type 过滤的测试）。
- [ ] **Step 2: 运行 RED**
  `uv run pytest -q tests/test_app_records.py tests/test_compact.py`
  Expected: shape/kind/回放测试失败。
- [ ] **Step 3: 实现**
  先在 records.py 增加 kind/API/keep；再实现 `_ReplaySession.load` 的 pending 过滤（可在发现未提交 id 时临时用带过滤的 boundary 重新 `super().load()`）；然后把两个 compact 写路径抽成 `_write_compaction_block(...)`（用 uuid4），旧 `session.append_meta(records.compaction(...))` 调用替换。
- [ ] **Step 4: GREEN**
  `uv run pytest -q tests/test_app_records.py tests/test_compact.py tests/test_session.py tests/test_app_rewind.py tests/test_tui_compact.py tests/test_app_chat.py`
- [ ] **Step 5: 提交**
  `git commit -m "fix(context): commit compaction blocks with durable markers"`

---

### Task 3: 补齐 Wave 2 审查点名的接线断言

**Files:**
- Test only: `tests/test_mcp_client.py`, `tests/test_wave4_acp_parity.py`, `tests/test_acp_session.py`

- [ ] **Step 1: 写 RED 断言**
  1. `tests/test_mcp_client.py`: 新 async 测试通过 `McpClient`/`StdioTransport` 启动真实 echo server，monkeypatch `zenagent.mcp.client.asyncio.create_subprocess_exec` 捕获 env；继承 `DEEPSEEK_API_KEY=inherited`、`MCP_PLAIN=keep`，显式 transport env 设 `DEEPSEEK_API_KEY=explicit`；start 后断言 captured 里 explicit 覆盖、普通变量保留；finally `await client.close()`。此测试同时验证 `StdioTransport.start` 真实接线，而不仅是 `_stdio_env`。
  2. `tests/test_wave4_acp_parity.py` 的 `FakeAcpConnection` 记录每次 request 的 kwargs；在 `test_ask_bridges_to_elicitation_when_supported` 断言 elicitation/create 的 kwargs 的 scope == `"s-elicit"`。
  3. `tests/test_acp_session.py` 的 `FakeConnection` 增加 `cancel_scopes` 列表与 `cancel_pending(self, *, scope=None)`；在 `test_cancel_returns_cancelled` 断言 `session.connection.cancel_scopes == [session.session_id]`。
- [ ] **Step 2: 运行 RED/GREEN 说明**
  这些断言在当前代码通常已通过（实现已在 Wave 2 落地）；RED 目标主要是防止断言缺失，无法人为制造失败不得改实现。直接运行：
  `uv run pytest -q tests/test_mcp_client.py tests/test_wave4_acp_parity.py tests/test_acp_session.py`
  并在结论中记录这是“回归钉桩”。
- [ ] **Step 3: 提交**
  `git commit -m "test(context): pin helper env and ACP cancel wiring"`

---

## 收尾验证

- `bash scripts/check.sh` 全绿（ruff、mypy、shape、wire、worktrees、完整 pytest）。
- `git diff --check`。
- 新的只读独立 reviewer 审 `d7d1bf85..HEAD`；修复 Important 后重跑全量。
- 删除 `.superpowers/sdd/2026-12-18-architecture-hardening-wave3/`（历史在 git）。

## 明确不在本波

- Bot P1-4/P1-5、桌面 P1-8、arch-gov/case governance P1-9、MCP env 的 noninteractive-defaults 策略、job/subagent 全生命周期、相对 cwd/跨进程 session 锁。
