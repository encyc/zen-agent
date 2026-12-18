# ZenAgent Architecture Hardening Wave 2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 继续关闭架构评估中的 P1：让上下文压缩按真实 provider token 语义和当前消息投影触发；让 ACP 的取消只影响本会话；让 MCP stdio、LSP、gh 子进程不再继承无关的环境凭据。

**Architecture:** 本波三个边界各自闭合、互不重叠：① `usage → context_occupancy → compaction threshold` 的唯一预算口径；② ACP connection 的 request 携带 session scope，`cancel_pending(scope=...)` 只失败本会话的可选请求；③ 用既有 `command_env` 作为子进程环境净化层，MCP 只透传显式配置的键，gh 只显式放行 GH 认证变量。仍不动 Bot、desktop、全量 job/subagent 生命周期或压缩块事务提交（下一波）。

**Tech Stack:** Python 3.11+、pytest、ruff、mypy；不引入新依赖。

**Spec:** [2026-12-18 架构评估](../../reviews/2026-12-18-architecture-assessment.md)

## Global Constraints

- 只在 `architecture-hardening` worktree 提交；不并入 `main`、不 push。
- 保持只导入 `zenagent.tools.shell` 已有的纯 stdlib 净化函数，不新增依赖；不破坏既有公共调用（新增参数必须是带默认值的关键字参数）。
- TDD：先写/改测试看到预期失败，再做最小实现，运行相邻回归通过，提交。
- 不通过改测试掩盖旧行为；若旧测试钉住本次有意修正的旧错误值，显式改预期并在交付摘要里说明。
- 若计划与真实接口冲突：做最小合理裁决、继续、在最终摘要记录 ruling。

## Review Focus

- **Provider token 语义**：OpenAI/Gemini 的 `Usage.input` 不能再次加上 `cache_read`；Anthropic 的 `input` 是未缓存部分，必须加上 `cache_read + cache_write`；输出 token 是下一次请求上下文的一部分；最后一条 assistant 之后新增的 tool result/消息不能漏算。
- **ACP 多会话**：会话 A 调用取消只失败 A 的 pending agent→client 请求（权限/elicitation）；B 的 pending 仍可用；无 scope 的 `cancel_pending()` 仍保留全量关闭语义。
- **环境继承**：MCP stdio 的继承环境去掉敏感变量，但 server 配置中显式提供的同名环境变量必须保留；LSP 不继承 API token；gh 保留认证所需 `GH_TOKEN`/`GITHUB_TOKEN`，不继承无关模型密钥。
- **默认兼容**：旧 `should_auto_compact(usage, window)` 调用语义不变；`Connection.request(...)` 和 `cancel_pending()` 旧调用仍可用。

---

### Task 1: 用真实上下文占用和消息投影触发压缩

**Files:**
- Modify: `zenagent/app/commands/compact.py`, `zenagent/app/chat.py`
- Test: `tests/test_compact.py`, `tests/test_app_chat.py`, `tests/test_tui_compact.py`

**Interfaces:**
- `should_auto_compact(usage, context_window, threshold=..., *, api: str = "", messages: list[Message] | None = None) -> bool`：
  - `api` 非空时用 `context_occupancy(usage, api)`（已含输出 token、按 dialect 处理 cache），`api` 为空时保留旧的 `usage.input + usage.cache_read` 兼容口径。
  - 传入 `messages` 时额外减去“最后一条 AssistantMessage 之后新增消息”的估算 token（`_message_tokens`），覆盖 mid-run 工具结果未进入 `usage` 的窗口。
- `maybe_auto_compact` / `_maybe_auto_compact` / `compact_messages_in_memory` 都传 `api=model_api_of(model)`（或 `model.api`）和当前消息列表；`tokensBefore` 改用 `context_occupancy(usage, api)`，不再用 `input+cache_read`。

- [ ] **Step 1: 写 RED 测试**

在 `tests/test_compact.py` 的阈值测试后添加：

```python
def test_should_auto_compact_uses_provider_occupancy():
    cached = Usage(input=40, cache_read=45)
    assert should_auto_compact(cached, 100) is True
    assert should_auto_compact(cached, 100, api="anthropic-messages") is True
    assert should_auto_compact(cached, 100, api="openai-completions") is False
    assert should_auto_compact(
        Usage(input=80, output=10), 100, api="openai-completions"
    ) is True


def test_should_auto_compact_counts_messages_after_the_last_assistant():
    usage = Usage(input=700, output=50)
    messages = [
        UserMessage(content="go", timestamp=1),
        AssistantMessage(
            content=[ToolCall(id="c1", name="read_file", arguments={})],
            provider="test", model="m", usage=Usage(), stop_reason="tool_use", timestamp=2,
        ),
        ToolResultMessage(
            tool_call_id="c1", tool_name="read_file",
            content=[TextContent(text="x" * 5000)], is_error=False, timestamp=3,
        ),
    ]
    assert should_auto_compact(usage, 1000, api="openai-completions") is False
    assert should_auto_compact(
        usage, 1000, api="openai-completions", messages=messages
    ) is True
```

把 `test_compact_in_run_delegates_and_persists_boundary` 对 `tokensBefore` 的预期从 `920` 改成 `900`（OpenAI 形态 `input` 已含 cache，不应重复相加）。

在 `tests/test_app_chat.py` 和 `tests/test_tui_compact.py` 里把 `first_turn_only(usage, window, threshold=None)` 改为接受 `**kwargs`，因为实现会在调用点传 `api` 与 `messages`（行为断言不变）。

- [ ] **Step 2: 运行 RED**

Run: `uv run pytest -q tests/test_compact.py::test_should_auto_compact_uses_provider_occupancy tests/test_compact.py::test_should_auto_compact_counts_messages_after_the_last_assistant tests/test_compact.py::test_compact_in_run_delegates_and_persists_boundary`

Expected: 前两项因新增关键字参数/缺失行为失败；`tokensBefore` 期待 900 而当前是 920。

- [ ] **Step 3: 实现统一占用口径**

`compact.py`：从 `zenagent.app.support` 引入 `context_occupancy`；在 `should_auto_compact` 增加 keyword-only `api`、`messages`；按上述接口用 `context_occupancy` 或旧口径计算基数，再让 `messages` 中最后一条 `AssistantMessage` 之后的消息经 `_message_tokens` 累加。注意空消息、没有 assistant、`usage is None`、`context_window <= 0` 的守卫保持不触发。

`maybe_auto_compact`、`compact_messages_in_memory` 和 `chat._maybe_auto_compact` 传入 `api` 与当前消息；`compact_in_run`/`compact` 的 `tokensBefore` 用 `context_occupancy(usage, model.api)`（`model`/`usage` 缺失时为 0），不要再次加 cache。`chat.py` 已导入 `model_api_of`，直接使用。

- [ ] **Step 4: GREEN 与相邻回归**

Run: `uv run pytest -q tests/test_compact.py tests/test_app_chat.py tests/test_tui_compact.py tests/test_app_pending.py tests/test_tui_compact.py`

Expected: 全部 PASS。检查现有 fast-path 测试没有受函数签名变更影响。

- [ ] **Step 5: 提交**

```bash
git add zenagent/app/commands/compact.py zenagent/app/chat.py tests/test_compact.py tests/test_app_chat.py tests/test_tui_compact.py
git commit -m "fix(context): use provider-aware occupancy and projected tokens"
```

---

### Task 2: ACP `cancel_pending` 只取消本会话的等待请求

**Files:**
- Modify: `zenagent/acp/connection.py`, `zenagent/cli/acp/permissions.py`, `zenagent/cli/acp/elicitation.py`, `zenagent/cli/acp/session.py`
- Test: `tests/test_acp_connection.py`, `tests/test_acp_permissions.py`（及被测 elicitation 替身）

**Interfaces:**
- `Connection.request(method, params=None, *, scope: str | None = None)`：把 `scope` 与该 pending request 关联；旧调用不传 scope 仍可解析。
- `Connection.cancel_pending(message="cancelled", *, scope: str | None = None)`：无 scope 失败全部 pending（close 使用）；有 scope 只失败匹配该 scope 的 pending。
- `ask_permission` 与 `build_elicitation_handler` 的 `connection.request(...)` 传 `scope=session_id`；`AcpSession.cancel()` 调 `cancel_pending(scope=self.session_id)`。

- [ ] **Step 1: 写 RED 测试**

在 `tests/test_acp_connection.py` 添加：

```python
async def test_cancel_pending_with_scope_leaves_other_session_alone():
    h = Harness([])
    conn = Connection(h.read, h.write, on_request=h.on_request)
    a = asyncio.create_task(conn.request("session/request_permission", {}, scope="a"))
    b = asyncio.create_task(conn.request("session/request_permission", {}, scope="b"))
    await asyncio.sleep(0.05)
    conn.cancel_pending(scope="a")
    with pytest.raises(RpcError):
        await a
    assert not b.done()
    sent_b = next(f for f in h.written if f.get("method") == "session/request_permission" and f.get("id") != h.written[0]["id"])
    h.lines.append(json.dumps({"jsonrpc": "2.0", "id": sent_b["id"], "result": {"outcome": {"outcome": "selected"}}}))
    await conn.run()
    assert (await b)["outcome"]["outcome"] == "selected"
```

（按实际发送 id 配对 B 的响应；关键是 A 被拒绝而 B 仍可完成。）

在 `tests/test_acp_permissions.py` 的 `FakeConnection.request` 增加 `**kwargs` 并记录，断言 `call.kwargs.get("scope") == "s1"`；同文件/elicitation 测试的 Fake 也要接受 `scope`。

- [ ] **Step 2: 运行 RED**

Run: `uv run pytest -q tests/test_acp_connection.py tests/test_acp_permissions.py tests/test_acp_session.py`

Expected: 新 scope 断言/关键字调用失败，旧测试其余部分保持可运行。

- [ ] **Step 3: 实现 scope 记录与传递**

`connection.py`：在 `_pending` 旁保存 id→scope；`request` 成功/异常 finally 中一并清理；`cancel_pending` 按 scope 过滤。`close` 继续无 scope 全量取消。

`permissions.py`/`elicitation.py`：所有 `connection.request(...)` 调用加 `scope=session_id`（或已捕获的 session_id）。
`cli/acp/session.py`：`cancel()` 调 `cancel_pending(scope=self.session_id)`，保留 `chat.abort()`/`agent.abort()`。

- [ ] **Step 4: GREEN 与 ACP 回归**

Run: `uv run pytest -q tests/test_acp_connection.py tests/test_acp_permissions.py tests/test_acp_session.py tests/test_acp_agent.py tests/test_acp_end_to_end.py tests/test_acp_load.py`

Expected: 全部 PASS。

- [ ] **Step 5: 提交**

```bash
git add zenagent/acp/connection.py zenagent/cli/acp/permissions.py zenagent/cli/acp/elicitation.py zenagent/cli/acp/session.py tests/test_acp_connection.py tests/test_acp_permissions.py
git commit -m "fix(acp): scope cancellation to the calling session"
```

---

### Task 3: 辅助进程不再继承无关的 API/凭据环境

**Files:**
- Modify: `zenagent/mcp/client.py`, `zenagent/tools/lsp.py`, `zenagent/tools/github.py`
- Test: `tests/test_mcp_client.py`, `tests/test_tools_lsp.py`, `tests/test_tools_github.py`

**Interfaces:**
- 新增 `zenagent.mcp.client._stdio_env(extra: dict[str, str]) -> dict[str, str]`：以 `zenagent.tools.shell.command_env(passthrough=extra)` 为基底并合并显式 `extra`（显式键即使名字像 token 也保留）。
- `StdioTransport.start` 用 `_stdio_env(self.env)`，不再 `{**os.environ, **self.env}`。
- `lsp.py` 的子进程环境用 `command_env()`（不继承敏感变量），保留 PATH/HOME 等非敏感开发变量。
- `github.py` 的 `gh` 调用用 `command_env(passthrough=("GH_TOKEN", "GITHUB_TOKEN", "GH_HOST", "GH_CONFIG_DIR", "XDG_CONFIG_HOME"))`，其显式认证变量保留。

- [ ] **Step 1: 写 RED 测试**

`tests/test_mcp_client.py` 增加：

```python
def test_stdio_child_env_scrubs_inherited_secrets_but_keeps_explicit(monkeypatch):
    from zenagent.mcp.client import _stdio_env
    monkeypatch.setenv("DEEPSEEK_API_KEY", "inherited-secret")
    monkeypatch.setenv("ZENAGENT_TEST_PLAIN", "keep-me")
    env = _stdio_env({"EXPLICIT_TOKEN": "configured-secret", "MCP_MODE": "local"})
    assert "DEEPSEEK_API_KEY" not in env
    assert env["ZENAGENT_TEST_PLAIN"] == "keep-me"
    assert env["EXPLICIT_TOKEN"] == "configured-secret"
    assert env["MCP_MODE"] == "local"
```

`tests/test_tools_lsp.py` 增加：在 `fake_server` 测试里 monkeypatch `lsp_module.asyncio.create_subprocess_exec` 为“记录 env 后调用原函数”的 wrapper，设 `DEEPSEEK_API_KEY`，调用 `call(action="symbols", ...)` 并断言 captured env 不含该 key（真实子进程仍跑 fixture）。

`tests/test_tools_github.py` 增加：对 `github_module.asyncio.create_subprocess_exec` 同样包装，设 `DEEPSEEK_API_KEY` 与 `GH_TOKEN`，调用 `call(op="pr_view", pr="7")`，断言 secret 不在 env、`GH_TOKEN` 仍在且结果正确。

- [ ] **Step 2: 运行 RED**

Run: `uv run pytest -q tests/test_mcp_client.py::test_stdio_child_env_scrubs_inherited_secrets_but_keeps_explicit tests/test_tools_lsp.py tests/test_tools_github.py`

Expected: 新 helper 导入/断言失败，LSP/gh 的 captured env 含 secret；既有功能断言仍通过。

- [ ] **Step 3: 最小实现**

在 `mcp/client.py` 添加 `_stdio_env`（在函数内 import `command_env` 避免启动期耦合）并替换 `environment` 构造。
`lsp.py` 顶部 import `command_env` 并替换 `env={**os.environ}`。
`github.py` 顶部 import `command_env`，给 `create_subprocess_exec` 加 `env=...`。只在子进程边界做变化，不改工具 schema、审批级别或输出。

- [ ] **Step 4: GREEN 与辅助进程回归**

Run: `uv run pytest -q tests/test_mcp_client.py tests/test_tools_lsp.py tests/test_tools_github.py tests/test_tools_bash.py tests/test_layering.py`

Expected: 全部 PASS（含 layering：MCP 引入的 `command_env` 导入不能产生新的环）。

- [ ] **Step 5: 提交**

```bash
git add zenagent/mcp/client.py zenagent/tools/lsp.py zenagent/tools/github.py tests/test_mcp_client.py tests/test_tools_lsp.py tests/test_tools_github.py
git commit -m "fix(security): scrub inherited secrets from helper subprocesses"
```

---

## 收尾验证（全部任务之后）

- [ ] `bash scripts/check.sh`（ruff、mypy、shape、wire、worktrees、完整 pytest）
- [ ] `git diff --check`
- [ ] 独立 reviewer 审 `b4230182`（或上一波 HEAD）→ 本波 HEAD；按 Critical/Important 修正一次，记录 rulings 与 deferred minors。
- [ ] 汇报提交、验证、仍未覆盖的 P1（压缩块原子提交、Bot、桌面、job/subagent 全生命周期、governance 事实源）。

## 明确不在本波范围

- P1-2 的压缩块原子提交/恢复身份校验。
- P1-3 的 job/subagent 全生命周期、Runtime close owner 回收、RPC job_output、ACP 取消的所有其他路径（除本波 per-session cancel）。
- P1-4/P1-5 Bot 控制面与触发器。
- P1-7 的相对 cwd gate、跨进程 session 锁。
- P1-8 桌面多窗口/Tauri；P1-9 arch-gov 重建/预算门禁。
