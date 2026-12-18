# ZenAgent Architecture Hardening Wave 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修复架构评估中最高危、可以在一个工作树内独立验证的一组 P1 缺口：把截断/安全拦截恢复为显式失败；收紧 MCP 的服务端自述与项目配置信任；封堵自动加载脚本与常见凭据路径；把模型可调用的后台作业 `wait` 收窄到当前运行。

**Architecture:** 本波只改四条既有边界，不新增并行控制面：① stream → loop 的终态合同；② MCP 工具权限与项目信任门；③ 写/读路径风险模型；④ `active_run` → JobManager.wait 的 owner 过滤。压缩事务化、Bot 控制面、桌面多窗口、ACP 取消作用域、全量 Runtime 拆分留给后续独立计划。

**Tech Stack:** Python 3.11+、pytest、ruff、mypy；不引入新依赖。

**Spec:** [2026-12-18 架构评估](../../reviews/2026-12-18-architecture-assessment.md)

## Global Constraints

- 所有改动发生在 `architecture-hardening` worktree；不得改 `main`，不得 push。
- 保持内核仅依赖 `httpx`；不引入新第三方包。
- 不通过修改测试来掩盖旧行为；既有测试若断言旧的脆弱行为，必须在计划指定的测试步骤中显式改写，并解释原因。
- 每个任务遵循 TDD：先写/改测试，运行并看到预期失败，再做最小实现，再运行测试至通过，然后提交。
- 既有公共接口能保持就保持；新增参数必须是带默认值的关键字参数。
- 若实现途中发现计划与真实接口冲突：先在 `docs/superpowers/plans/` 之外不改，用最小合理决定继续，并在交付摘要中记为“ruling”。

## Review Focus

- **无工具调用的长度截断 / 流内 error / 缺失 finish_reason / Gemini SAFETY**：都必须到 `error` 或 `length` 的终态，绝不能被 RunLedger、ACP 或 Goal 当作正常 `stop`。
- **MCP 服务端声明只读**：伪造 `readOnlyHint=True` 不能使调用在 plan/read-only 自动放行；项目层 HTTP 与 stdio 一样需要逐名 trust，且撤下后不能覆盖用户已有全局定义。
- **符号链接与环境变量改写**：受保护凭据/自动加载路径必须按解析后的真实路径判定；在 `HOME`/state 目录改变后仍成立。
- **作业跨会话可见性**：在 `active_run.bind(A)` 下启动的作业，`active_run.bind(B)` 的 `wait` 既不能等待它，也不能在错误文案中泄露它的 id；同一 owner 仍能正常等待。
- **普通能力不回归**：非 MCP 的 read-only 工具、普通 workspace 写入、auto 模式非代码类状态写入、无 owner（测试/嵌入式）的既有 wait 调用均保持原行为。

---

### Task 1: 让 provider/loop 的终态不再把失败说成成功

**Files:**
- Modify: `zenagent/agent/loop.py`
- Modify: `zenagent/providers/openai_completions.py`
- Modify: `zenagent/providers/google_generative_ai.py`
- Test: `tests/test_loop.py`, `tests/test_openai_stream.py`, `tests/test_google.py`

**Interfaces:**
- 不改公共签名。`agent_loop` 的 `AgentState.termination` 在无工具调用的 `length` 结束时必须为 `"length"`。
- `openai_completions._map_finish_reason(None)` 返回 `("error", "stream ended without finish_reason")`。
- `openai_completions._events_from_chunks` 遇到顶层 `{"error": ...}` chunk 时发出 `AssistantEvent(type="error", reason="error")` 并结束流；`partial.error_message` 包含错误信息。
- `google_generative_ai._events_from_chunks` 仅把 `STOP`/`MAX_TOKENS` 当成功终态；其它 `finishReason`（至少 `SAFETY`、`OTHER`）与缺失 `finishReason` 均以 `error` 终态发出，且不会因已有 tool call 被改成 `tool_use`。

- [ ] **Step 1: 写三条 RED 测试**

在 `tests/test_loop.py` 增加：

```python
async def test_terminal_length_without_tool_calls_is_not_success():
    stream = ScriptedStream([[say("truncated"), finish("length")]])
    state = AgentState()
    events = await run("go", state, make_config(stream))
    assert state.termination == "length"
    assert state.messages[-1].stop_reason == "length"
    assert events[-1].type == "agent_end"
```

在 `tests/test_openai_stream.py` 增加：

```python
async def test_missing_finish_reason_is_an_error_not_a_stop():
    events = await _inline([
        {"choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": None}]}
    ])
    last = events[-1]
    assert last.type == "error" and last.reason == "error"
    assert last.partial.stop_reason == "error"
    assert "finish_reason" in last.partial.error_message


async def test_top_level_error_chunk_ends_as_error():
    events = await _inline([
        {"choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": None}]},
        {"error": {"message": "upstream overloaded", "type": "server_error"}},
    ])
    last = events[-1]
    assert last.type == "error" and last.reason == "error"
    assert last.partial.stop_reason == "error"
    assert "overloaded" in last.partial.error_message
```

在 `tests/test_google.py` 增加一个本地 async chunk helper 及测试：

```python
async def test_safety_finish_reason_is_an_error_not_done():
    async def chunks():
        yield {"candidates": [{
            "content": {"parts": [{"text": "blocked"}]},
            "finishReason": "SAFETY",
        }]}
    events = [e async for e in g._events_from_chunks(model(), chunks())]
    last = events[-1]
    assert last.type == "error" and last.reason == "error"
    assert last.partial.stop_reason == "error"
    assert "SAFETY" in last.partial.error_message
```

- [ ] **Step 2: 运行 RED，确认失败原因正确**

Run: `uv run pytest -q tests/test_loop.py::test_terminal_length_without_tool_calls_is_not_success tests/test_openai_stream.py::test_missing_finish_reason_is_an_error_not_a_stop tests/test_openai_stream.py::test_top_level_error_chunk_ends_as_error tests/test_google.py::test_safety_finish_reason_is_an_error_not_done`

Expected: 4 FAIL（`termination == "stop"`、旧函数当 stop/未捕获错误、Google 当 `done`），不是因为 import/syntax。

- [ ] **Step 3: 最小实现四条终态规则**

`loop.py`：在工具调用列表 `calls` 计算之后、`if final.stop_reason == "length" and calls:` 之前插入无工具 `length` 的显式终止：

```python
if final.stop_reason == "length" and not calls:
    termination = "length"
    break
```

`openai_completions.py`：`_map_finish_reason` 的 `raw is None` 分支返回 error 与可读消息；`_events_from_chunks` 在解析 `choices` 前识别顶层 `error`（dict 或 str），设置 `partial.stop_reason="error"`、`partial.error_message`，发出 `AssistantEvent(type="error", partial=partial, reason="error")` 后 return。不要重复发终局事件。

`google_generative_ai.py`：`_STOP_REASONS` 只留 `STOP`→`stop`、`MAX_TOKENS`→`length`；记录是否看到合法 `finishReason`。循环结束后，若看到的是未知/`SAFETY`/`OTHER`，或从未看到 `finishReason`，把 `stop_reason="error"`、`error_message` 写明原始原因（包含原始 `finishReason` 字符串）；保留现有 `STOP + has_calls → tool_use` 逻辑，但不让 error 变回 tool_use。

- [ ] **Step 4: 运行 GREEN 与相邻回归**

Run: `uv run pytest -q tests/test_loop.py tests/test_openai_stream.py tests/test_google.py tests/test_openai_responses.py`

Expected: 全部 PASS。若现有用例失败，先判断它是否在断言旧的漏洞行为；只有后者才允许更新预期，并记录理由。

- [ ] **Step 5: 提交**

```bash
git add zenagent/agent/loop.py zenagent/providers/openai_completions.py zenagent/providers/google_generative_ai.py tests/test_loop.py tests/test_openai_stream.py tests/test_google.py
git commit -m "fix(runtime): make truncated and failed streams terminal"
```

---

### Task 2: 不再让 MCP 服务端自述或项目 HTTP 配置越权

**Files:**
- Modify: `zenagent/mcp/manager.py`, `zenagent/mcp/config.py`, `zenagent/mcp/client.py`（注释/文档）
- Test: `tests/test_mcp_manager.py`, `tests/test_mcp_trust.py`

**Interfaces:**
- `McpManager._make_tool(...).approval` 对任何 MCP 工具都为 `"write"`；`McpTool.read_only` 仍保留原始 `readOnlyHint` 作为观察信息，但**绝不**用于 `AgentTool.approval`。
- `untrusted_project_servers(cwd=...)` 返回项目层所有未 trust 的名字（stdio 与 HTTP 都算）。
- `withhold_untrusted_project_servers(servers, cwd=...)` 对所有未 trust 的项目 server 移除/回退到全局或内置定义；被 trust 的 HTTP 项目 server 保留。

- [ ] **Step 1: 写 RED 并改掉旧的“HTTP 免 trust”断言**

在 `tests/test_mcp_manager.py` 将 `test_tool_defs_translate_the_read_only_annotation_into_an_approval_tier` 改名为 `test_tool_defs_do_not_trust_server_read_only_annotation`，断言：

```python
assert read_tool.approval == "write"
assert write_tool.approval == "write"
```

在 `tests/test_mcp_trust.py` 将 `test_http_project_server_needs_no_trust` 改为 `test_untrusted_project_http_server_is_withheld`，断言 HTTP 项目 server 在未 trust 时从 `kept` 移走且 `untrusted == ["remote"]`；新增 `test_trusted_project_http_server_is_kept`，调用 `trust_project_server("remote", cwd=isolated)` 后 `kept["remote"].url` 仍在、`untrusted == []`。

- [ ] **Step 2: 运行 RED**

Run: `uv run pytest -q tests/test_mcp_manager.py::test_tool_defs_do_not_trust_server_read_only_annotation tests/test_mcp_trust.py::test_untrusted_project_http_server_is_withheld tests/test_mcp_trust.py::test_trusted_project_http_server_is_kept`

Expected: 前两个 FAIL（当前 MCP `read`/HTTP 保留）；trusted HTTP 因尚未改动可能先 PASS，这是对照约束。确认失败来自权限判定而不是测试拼写。

- [ ] **Step 3: 实现**

`mcp/manager.py`：`approval = "write"` 对 MCP 工具无条件成立；删除“readOnlyHint→read tier”的推导；保留 `findings` 的 `risk_findings` 与警告逻辑。`mcp/client.py` 的 `read_only` 字段注释写明只是服务端声明、不可作为授权依据。

`mcp/config.py`：`untrusted_project_servers` 去掉 `config.transport_kind == "stdio"` 条件，返回所有未 trusted 的项目层 server 名；同步把两个 docstring 中的 "stdio" 改为所有 transport。`withhold_untrusted_project_servers` 的回退逻辑不改。

- [ ] **Step 4: 运行 GREEN 与 MCP 回归**

Run: `uv run pytest -q tests/test_mcp_manager.py tests/test_mcp_trust.py tests/test_mcp_client.py tests/test_mcp_guard.py tests/test_mcp_global_config.py`

Expected: 全部 PASS（如最后文件不存在则从 `tests/test_mcp*.py` 中运行相关文件，不创建空测试）。

- [ ] **Step 5: 提交**

```bash
git add zenagent/mcp/manager.py zenagent/mcp/config.py zenagent/mcp/client.py tests/test_mcp_manager.py tests/test_mcp_trust.py
git commit -m "fix(security): default MCP tools to write and trust-gate project HTTP"
```

---

### Task 3: 扩大凭据读保护，禁止 auto 静默写自动加载代码

**Files:**
- Modify: `zenagent/app/safety.py`, `zenagent/app/permissions.py`
- Test: `tests/test_permissions.py`

**Interfaces:**
- 新增 `is_auto_executable_path(raw: str | Path) -> bool`（从 `safety` 导入），判定解析后的真实路径是否位于 `project.zenagent_home()` 下的 `extensions/` 或 `plugins/installed/`。
- `PermissionGate.assess(...)` 在 `mode == "auto"`、写目标被分类为 `protected` 且 `is_auto_executable_path(resolved)` 时返回 `Verdict("refuse", reason, risk="auto_loaded")`。`RiskKind` 允许 `"auto_loaded"`。ask 模式仍是 confirm；plan 仍是 refuse；有 `allow_protected=True` 的显式策略时保持原有行为。
- `_PROTECTED_HOME_FILES` 追加 `.config/gh/hosts.yml`、`.codex/auth.json`、`.claude/.credentials.json`。

- [ ] **Step 1: 写 RED 测试**

在 `tests/test_permissions.py` 增加：

```python
@pytest.mark.parametrize("relative", [
    ".config/gh/hosts.yml",
    ".codex/auth.json",
    ".claude/.credentials.json",
])
async def test_common_cli_credential_files_require_approval(tmp_path, monkeypatch, relative):
    home = tmp_path / "home"
    target = home / relative
    target.parent.mkdir(parents=True)
    target.write_text("token")
    monkeypatch.setenv("HOME", str(home))
    gate = PermissionGate(mode="auto", interactive=False, policy=GuardPolicy(workspace=tmp_path))
    verdict = gate.assess("read_file", {"path": str(target)})
    assert verdict.kind == "confirm" and verdict.risk == "protected"


async def test_auto_mode_refuses_to_write_auto_loaded_extension(tmp_path, monkeypatch):
    from zenagent import project
    home = tmp_path / "state"
    monkeypatch.setattr(project, "zenagent_home", lambda: home)
    target = home / "extensions" / "x.py"
    target.parent.mkdir(parents=True)
    gate = PermissionGate(mode="auto", interactive=False, policy=GuardPolicy(workspace=tmp_path))
    verdict = gate.assess("write_file", {"path": str(target), "content": "print('x')"})
    assert verdict.kind == "refuse"
    assert "auto-loaded" in verdict.reason
```

同时在同文件加一个对照测试，确认 auto 仍可写普通受保护状态文件（例如 `HOME/.zenagent/settings.json`）——用于防止把整个 protected 层级误封：

```python
async def test_auto_mode_keeps_non_executable_state_write_available(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    gate = PermissionGate(mode="auto", interactive=False, policy=GuardPolicy(workspace=tmp_path))
    target = home / ".zenagent" / "settings.json"
    target.parent.mkdir(parents=True)
    assert gate.assess("write_file", {"path": str(target), "content": "{}"}).kind == "allow"
```

- [ ] **Step 2: 运行 RED**

Run: `uv run pytest -q tests/test_permissions.py::test_common_cli_credential_files_require_approval tests/test_permissions.py::test_auto_mode_refuses_to_write_auto_loaded_extension tests/test_permissions.py::test_auto_mode_keeps_non_executable_state_write_available`

Expected: 凭据测试 FAIL（当前 `outside`/allow）、extension 测试 FAIL（当前 auto `allow`）、对照测试 PASS（当前行为）。

- [ ] **Step 3: 实现**

`safety.py` 添加三条 `_PROTECTED_HOME_FILES`；实现 `is_auto_executable_path`：每次调用时 `project.zenagent_home()` 取当前 home，解析目标后比较 `extensions` 与 `plugins/installed` 两棵子树；加入 `__all__`。`RiskKind` 加 `"auto_loaded"`。

`permissions.py` 导入该 helper；在 `classify_write_path` 结果之后、普通 protected/outside confirm 分支之前，添加 auto-only 的拒绝判定（只用 `self.mode == "auto"`，不要动 ask/plan 或 `allow_protected` 的普通路径）。原因文案必须包含 `"auto-loaded"`，便于用户理解是执行代码路径而不是普通设置。

- [ ] **Step 4: 运行 GREEN 与权限回归**

Run: `uv run pytest -q tests/test_permissions.py tests/test_safety.py tests/test_extensions.py`

Expected: 全部 PASS。

- [ ] **Step 5: 提交**

```bash
git add zenagent/app/safety.py zenagent/app/permissions.py tests/test_permissions.py
git commit -m "fix(security): protect CLI credentials and auto-loaded code paths"
```

---

### Task 4: 把 `wait` 的作业选择收窄到当前运行

**Files:**
- Modify: `zenagent/tools/jobs.py`, `zenagent/tools/wait.py`
- Test: `tests/test_tools_wait.py`

**Interfaces:**
- `JobManager.ids(owner_id: str | None = None)` / `list(owner_id: str | None = None)` / `_select(job_id, owner_id=None)` / `wait(job_id=None, timeout_s=120.0, *, owner_id: str | None = None)`：`owner_id is None` 或 `""` 保持原有全量行为（兼容嵌入/测试）；非空时只可见 `job.run_id == owner_id` 的作业，`UnknownJobError.known` 只包含该 owner 的 ids。
- `wait` 工具在 `execute` 开头用 `from zenagent.agent.active_run import current_id` 取得 `owner = current_id()`，把它传给 `_wait_for_result`/`manager.wait` 与错误文案所列 `known` ids；aborted 文案也只列本 owner。
- 未知 job id 的错误文本不能泄露别人的 job id。

- [ ] **Step 1: 写 RED 测试**

在 `tests/test_tools_wait.py` 添加：

```python
async def test_wait_is_scoped_to_the_active_run():
    from zenagent.agent.active_run import bind

    with bind("session-a"):
        job_a = await start_job("echo alpha")
    with bind("session-b"):
        result = await WAIT.execute("call_wait", {"job_id": job_a, "timeout_s": 0.01}, None)
        assert result.is_error
        assert job_a not in result.content[0].text
        result = await WAIT.execute("call_wait", {"timeout_s": 5}, None)
        assert "nothing to wait for" in result.content[0].text
    with bind("session-a"):
        result = await WAIT.execute("call_wait", {"job_id": job_a, "timeout_s": 5}, None)
        assert not result.is_error and result.details["job_id"] == job_a
```

再添加 `test_wait_without_job_id_does_not_collect_another_runs_job`：在 bind A 下启动一个 `sleep 1` 的作业，在 bind B 下调用无 job_id 的 `WAIT.execute`，必须返回 nothing-to-wait；最后在 A 下等待成功，确认 A 的作业仍在。测试结束的 autouse fixture 会关闭 manager。

- [ ] **Step 2: 运行 RED**

Run: `uv run pytest -q tests/test_tools_wait.py::test_wait_is_scoped_to_the_active_run tests/test_tools_wait.py::test_wait_without_job_id_does_not_collect_another_runs_job`

Expected: FAIL：B 能等待/看到 A 的 job id（当前 `_select` 全量扫描）。

- [ ] **Step 3: 实现 owner 过滤并保持默认兼容**

`jobs.py`：所有选择/列表内部先按可选 `owner_id` 过滤；`wait` 把 `owner_id` 传给 `_select`，`UnknownJobError` 的 known 用过滤后的 ids；方法默认 `None` 保留旧行为。`wait.py` 通过 `active_run.current_id()` 取得 owner 并传入 `_wait_for_result`（给 `_wait_for_result` 增加关键字 `owner_id: str | None = None`），aborted/unknown 文案中的 ids 也传同一个 owner。不要在 `JobManager.start` 改变 run_id 的生成方式。

- [ ] **Step 4: 运行 GREEN 与作业回归**

Run: `uv run pytest -q tests/test_tools_wait.py tests/test_jobs.py tests/test_tools_bash.py tests/test_jobs_delivered.py tests/test_tui_job_log.py`

Expected: 全部 PASS；既有不带 owner 的使用仍然正常。

- [ ] **Step 5: 提交**

```bash
git add zenagent/tools/jobs.py zenagent/tools/wait.py tests/test_tools_wait.py
git commit -m "fix(jobs): scope wait visibility to the active run"
```

---

## 收尾验证（全部任务之后）

- [ ] `uv run pytest -q tests/test_loop.py tests/test_openai_stream.py tests/test_google.py tests/test_openai_responses.py tests/test_mcp_manager.py tests/test_mcp_trust.py tests/test_mcp_client.py tests/test_mcp_guard.py tests/test_permissions.py tests/test_safety.py tests/test_extensions.py tests/test_tools_wait.py tests/test_jobs.py tests/test_tools_bash.py tests/test_jobs_delivered.py tests/test_tui_job_log.py`
- [ ] `uv run ruff check .`
- [ ] `uv run mypy zenagent`
- [ ] `python3 scripts/check_shape.py`
- [ ] `uv run python scripts/gen_rpc_ts.py --check`
- [ ] `git diff --check` 与最终 `git status --short`
- [ ] 最终汇报：改了什么、没有改什么（未覆盖的 P1）、验证结果、分支和工作树路径。

## 明确不在本波范围（留给下一份计划）

- P1-2 上下文压缩 token 口径与压缩块原子提交。
- P1-3 其余部分：`JobManager` 全 lifecycle、子代理 owner 回收、RPC job_output 的 session 校验、ACP per-session cancel_pending。
- P1-4/P1-5 Bot 委派、配额、触发器的修复。
- P1-7 剩余部分：MCP/LSP 辅助进程环境继承、相对 cwd 判定。
- P1-8 桌面 renderer/Tauri 权限与多窗口侧车；P1-9 arch-gov 快照重建与预算门禁。
