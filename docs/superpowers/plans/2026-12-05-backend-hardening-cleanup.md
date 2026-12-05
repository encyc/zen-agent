# 后端安全加固、异步去阻塞与边界清理实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在保持 `arch-shape-gate` 全绿的前提下，集中修复上轮架构检查中除 `app/` 内部多模块装配环以外的全部遗留问题：权限/SSRF 安全缺口、RPC 事件循环同步阻塞、`tools -> app` 分层反转，以及 3 组可立即拆解的模块循环依赖。

**Architecture:** 按「安全防线 → 异步去阻塞 → 小环拆解 → `tools/automations.py` 依赖倒置与全层测试」四个互相正交的层次推进。每次改动都以最小测试先红后绿，并受 `scripts/check_shape.py` 约束（只允许降低复杂度与缩小环集合，完成后通过 `--update` 收紧 `docs/architecture/budget.json`）。

**Tech Stack:** Python 3.11+、asyncio、httpx、pytest、mypy（棘轮模式）、ruff、`scripts/check_shape.py`。

## Global Constraints

- 零新增第三方依赖（延续 stdlib + 既有 `httpx`）。
- 严格遵守六层单向依赖：`cli -> app -> tools -> agent -> providers -> types/events`；`app/` 内部多模块环（27 模块）不在本计划内拆解，仅将 `tools/`、`tools/automations.py` 与 `llm_hints.py` 从原 30 模块环中摘出。
- 受 `scripts/check_shape.py` 与 `docs/architecture/budget.json` 约束：不得增加任何登记类（尤其是 `RpcServer` 的 `wmc` 与 `RpcServer._handle_line` 的 `cx`/`lines`）的指标，不得引入新循环依赖或新超大函数；拆掉环或压低指标超 `SLACK=10` 后，必须运行 `.venv/bin/python scripts/check_shape.py --update` 收紧基线。
- `pyproject.toml` 中的 `mypy` 棘轮列表（60 个模块）**只许删不许加**；本计划若新建模块（如 `zenagent/mcp/schema.py`、`zenagent/agent/session_info.py`、`zenagent/automations/*`），必须 100% 通过 `mypy zenagent`。
- 门禁验证统一走 `bash scripts/check.sh`（等价于 CI）。

## Review Focus

1. **`desktop(action="screenshot", output_path=...)` 隐写绕过**：带 `output_path` 的截屏在 `plan` / `--read-only` 模式必须被拒绝，在 `ask` 模式落在工作区外或 `~/.ssh` 等凭据路径必须触发 `outside`/`protected` 确认或拒绝 → Task 1 单测。
2. **SSRF 重定向绕行（DNS Rebinding / 302 跳转内网）**：公开域名 `302 -> http://127.0.0.1/...` 或 `http://169.254.169.254/...` 必须在重定向前被拦截，而非仅校验初始 URL → Task 2 单测。
3. **跨槽位阻塞**：工作区存在锁竞争（`tasks.lock` 被持有）或大目录/慢 git worktree 时，同进程 `RpcHost` 的 `approval`/`ask`/`cancel` 请求不得被 `tick` / `_fs_request` / `_git_worktrees` 卡死 → Task 3 异步测试。
4. **`_disk_transcript` 越界读取**：RPC `transcript` 请求传入工作区外的任意系统文件（如 `/etc/passwd` 或 `~/.zenagent/settings.json`）必须被 `session_invalid` 拒绝 → Task 3 单测。
5. **工具接口向后兼容**：`build_automation_tools(root)` 无额外必选参数且原有 `set_live_runner` 测试契约保持可测，同时 `tests/test_layering.py` 钉死 `tools` 不得导入 `app`/`cli` → Task 5 单测。

---

### Task 1: 修复 `desktop` 只读逃逸与无靶向工具 `"always"` 授权粒度

**Files:**
- Modify: `zenagent/app/permissions.py`（`tool_is_read_only`, `tool_target`, `expects_target`, `PermissionGate.assess`）
- Test: `tests/test_permissions.py`, `tests/test_desktop_tool.py`

**Interfaces:**
- `tool_is_read_only(tool_name: str, tool=None, args: dict | None = None) -> bool`：当 `tool_name == "desktop"` 且 `isinstance(args, dict)` 且 `str(args.get("output_path") or "").strip()` 非空时，必须返回 `False`（因该调用向磁盘写文件）。
- `tool_target(tool_name: str, args: dict) -> str | None`：
  - `tool_name == "desktop"`：`action = str(args.get("action") or "").strip()`；若 `output_path` 非空，返回 `f"desktop:{action}:file:{resolved_output}"`；否则若 `action` 非空，返回 `f"desktop:{action}"`。
  - `tool_name == "automation_edit"`：`action = str(args.get("action") or "").strip()`；返回 `f"automation_edit:{action}"`（若 `action` 非空）。
- `expects_target(tool_name: str) -> bool`：纳入 `"desktop"` 与 `"automation_edit"`，避免一次 `"always"` 授权放大成整类工具全免。
- `PermissionGate.assess(self, tool_name: str, args: dict, tool=None) -> Verdict`：对 `_PATH_WRITE_TOOLS` 与带非空 `output_path` 的 `desktop` 统一走 `classify_write_path(raw, self.policy)`（`protected` / `outside` 判定）。

- [ ] **Step 1: 写失败测试（`tests/test_permissions.py`）**

```python
async def test_desktop_screenshot_with_output_path_is_treated_as_write(tmp_path):
    outside = tmp_path.parent / "shot.png"
    gate = build_permission_gate(interactive=False, mode="plan", policy=GuardPolicy(workspace=tmp_path))
    verdict = gate.assess("desktop", {"action": "screenshot", "output_path": str(outside)})
    assert verdict.kind == "refuse"
    assert not tool_is_read_only("desktop", None, {"action": "screenshot", "output_path": str(outside)})

    ask_gate = build_permission_gate(interactive=False, mode="ask", policy=GuardPolicy(workspace=tmp_path))
    verdict_ask = ask_gate.assess("desktop", {"action": "screenshot", "output_path": str(outside)})
    assert verdict_ask.kind == "confirm"
    assert verdict_ask.risk == "outside"


async def test_desktop_and_automation_edit_always_grants_are_scoped_per_action(tmp_path):
    broker = PermissionBroker.wrap(build_permission_gate(interactive=False, mode="ask"))
    answers = iter(["always", "deny"])
    async def confirm(name, args, verdict=None):
        return next(answers)
    broker.set_confirm(confirm)

    assert await broker.before_tool_call("desktop", {"action": "click", "ref": "@e1"}) is None
    # Same action is covered; a different action must ask again (and deny here).
    assert await broker.before_tool_call("desktop", {"action": "click", "ref": "@e2"}) is None
    blocked = await broker.before_tool_call("desktop", {"action": "launch", "app": "Terminal"})
    assert blocked is not None and blocked["block"] is True
```

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/pytest tests/test_permissions.py -k "desktop_screenshot_with_output_path or scoped_per_action" -v`
Expected: FAIL（`screenshot` 被误判为只读、`desktop` 无靶向目标导致 `launch` 被跳过确认）。

- [ ] **Step 3: 修改 `zenagent/app/permissions.py`**
  - 抽取 `_write_path_for(tool_name: str, args: dict) -> str | None`：`_PATH_WRITE_TOOLS` 取 `args.get("path")`，`desktop` 取 `args.get("output_path")`。
  - 更新 `tool_is_read_only`、`tool_target`、`expects_target` 与 `PermissionGate.assess`（使用 `_write_path_for` 统一复用 `classify_write_path` 分支，不重复代码）。

- [ ] **Step 4: 运行权限与桌面工具测试确认通过**

Run: `.venv/bin/pytest tests/test_permissions.py tests/test_app_permissions.py tests/test_desktop_tool.py -q`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add zenagent/app/permissions.py tests/test_permissions.py
git commit -m "fix(permissions): enforce write checks on desktop output_path and scope action grants"
```

---

### Task 2: 为 `fetch` 补齐 SSRF 防护与共享 HTTP 连接池

**Files:**
- Modify: `zenagent/tools/web/net.py`
- Modify: `zenagent/tools/web/tools.py`
- Test: `tests/test_tools_web.py`

**Interfaces:**
- `zenagent/tools/web/net.py`:
  - `class SSRFBlockedError(ValueError)`：当 URL scheme 非 `http`/`https`、目标主机缺失，或解析/重定向命中非公网 IP（`is_private`、`is_loopback`、`is_link_local`、`is_multicast`、`is_reserved`、`is_unspecified`）时抛出。
  - `async def validate_public_url(url: str) -> str`：校验 scheme 与端口，先检查字面量 IP，再通过 `asyncio.get_running_loop().getaddrinfo(...)` 解析 A/AAAA 记录并逐一判定 `ipaddress.ip_address(ip).is_global`（注意拦截 IPv4-mapped IPv6 `::ffff:127.0.0.1` 的 `.ipv4_mapped`）。
  - `get(url, *, max_bytes=None, **kwargs)` 与 `post(url, **kwargs)`：
    - 默认对 `get` 关闭盲目 `follow_redirects=True`，改为最多跟踪 `_MAX_REDIRECTS = 5` 跳并在每跳重定向前调用 `await validate_public_url(next_url)`；
    - 通过模块级懒初始化共享 `httpx.AsyncClient`（`_shared_client()`）复用 TLS 连接池，同时保留 `async_client` 导入名以兼容测试 monkeypatch（若测试替换了 `net.async_client` 或在关闭事件循环跨测试切换时能自动重建）。
- `zenagent/tools/web/tools.py`:
  - `_fetch` 捕获 `(httpx.HTTPError, OSError, UnicodeDecodeError, ValueError)` 返回 `text_result(f"fetch failed: {exc}", is_error=True)`。

- [ ] **Step 1: 写失败测试（`tests/test_tools_web.py`）**

```python
async def test_fetch_blocks_loopback_metadata_and_private_ips():
    for url in (
        "http://127.0.0.1:8080/health",
        "http://[::1]:8080/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/secret",
    ):
        result = await FETCH.execute("c1", {"url": url}, None, None)
        assert result.is_error is True
        assert "blocked" in result.content[0].text.lower()


async def test_net_get_blocks_redirect_into_loopback(monkeypatch):
    # First hop 302 Location: http://127.0.0.1/secret -> must fail with SSRFBlockedError
    ...
```

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/pytest tests/test_tools_web.py -k "blocks_loopback or redirect_into_loopback" -v`
Expected: FAIL。

- [ ] **Step 3: 实现 `validate_public_url`、安全重定向跟踪与连接池复用**

在 `zenagent/tools/web/net.py` 与 `zenagent/tools/web/tools.py` 完成实现；注意 `asyncio.get_running_loop().getaddrinfo` 仅在非字面量主机时调用，并在测试中支持 monkeypatch `socket` / `getaddrinfo` 或 `async_client`。

- [ ] **Step 4: 运行 Web 工具全量测试**

Run: `.venv/bin/pytest tests/test_tools_web.py tests/test_tools_web_query.py -q`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add zenagent/tools/web/net.py zenagent/tools/web/tools.py tests/test_tools_web.py
git commit -m "fix(web): add SSRF validation with redirect checks and reuse httpx pool"
```

---

### Task 3: 消除 `RpcHost`/`RpcServer` 事件循环阻塞点 + 收紧 `_disk_transcript` 路径边界

**Files:**
- Modify: `zenagent/cli/rpc/ops_files.py`（`_fs_request` 改 `async def`，内部 `await asyncio.to_thread(...)`）
- Modify: `zenagent/cli/rpc/ops_git.py`（`_git_worktrees` 改 `async def`，内部 `await asyncio.to_thread(worktree_overview, self.cwd)`）
- Modify: `zenagent/cli/rpc/server.py`（`await self._fs_request(...)`、`await self._git_worktrees(...)`，不新增复杂度分支）
- Modify: `zenagent/cli/rpc/ops_automations.py`（将 `TaskStore`/`RunLog` 同步锁读写入放入 `asyncio.to_thread`）
- Modify: `zenagent/cli/rpc/automations.py`（`tick()`、`run_now()` 等异步方法中的 `TaskStore`/`RunLog` 阻塞调用放入 `asyncio.to_thread`）
- Modify: `zenagent/cli/rpc/host.py`（`_disk_transcript` 校验 `path.suffix == ".jsonl"` 且其父目录解析后属于 `zenagent.project.all_session_dirs()`）
- Test: `tests/test_rpc_contract.py`, `tests/test_rpc_host_e2e.py`, `tests/test_automations_ops.py`

**Interfaces:**
- `FilesOps.async def _fs_request(self, request: dict, request_id, op: str) -> bool`
- `GitOps.async def _git_worktrees(self: _GitHost, request_id) -> bool`
- `RpcHost._is_allowed_session_path(path: Path) -> bool`（静态/模块辅助函数，基于 `all_session_dirs()`）

- [ ] **Step 1: 写失败测试**
  - 在 `tests/test_rpc_contract.py` 补充验证 `fs_read`、`fs_list`、`git_worktrees` 跑在 `asyncio.to_thread`（不运行于主事件循环线程），复用 `test_git_ops_run_off_loop` 的线程 ID 断言方式。
  - 在 `tests/test_rpc_host_e2e.py` 补充：传入非会话目录路径（如 `tmp_path / "other.jsonl"` 或 `/etc/passwd`）请求 `transcript`，必须返回 `error` + `code="session_invalid"`。
  - 在 `tests/test_automations_ops.py` 补充：`list` / `create` 在 `TaskStore.load` 跑在工作线程上时不会阻塞事件循环心跳。

- [ ] **Step 2: 运行新增测试确认失败**

Run: `.venv/bin/pytest tests/test_rpc_contract.py tests/test_rpc_host_e2e.py tests/test_automations_ops.py -k "off_loop or rejects_outside_session_dir" -v`
Expected: FAIL。

- [ ] **Step 3: 实施异步 `to_thread` 改造与 `_disk_transcript` 路径约束**
  - `ops_files.py`、ops_git.py、`server.py` 改为 `await asyncio.to_thread(...)`。
  - `ops_automations.py`、`automations.py` 把涉及 `exclusive_lock` / 磁盘 IO 的 store/runlog 读写包装到小 helper 并通过 `await asyncio.to_thread(...)` 调用，注意测试对同步属性/mock 的兼容。
  - `host.py::_disk_transcript` 解析目标路径后检查 `.suffix == ".jsonl"` 且位于 `[d.resolve() for d in all_session_dirs()]` 之一，否则返回 `error_frame(request_id, f"no such session: {path.name}", "session_invalid")`。

- [ ] **Step 4: 运行 RPC 与 Automations 相关测试 + `check_shape.py`**

Run: `.venv/bin/pytest tests/test_rpc_contract.py tests/test_rpc_host_e2e.py tests/test_rpc_v2.py tests/test_automations_ops.py tests/test_automation_scheduler.py -q && .venv/bin/python scripts/check_shape.py`
Expected: 全部 PASS，且 `RpcServer` 未超过 `budget.json` 阈值。

- [ ] **Step 5: 提交**

```bash
git add zenagent/cli/rpc/ops_files.py zenagent/cli/rpc/ops_git.py zenagent/cli/rpc/server.py zenagent/cli/rpc/ops_automations.py zenagent/cli/rpc/automations.py zenagent/cli/rpc/host.py tests/test_rpc_contract.py tests/test_rpc_host_e2e.py tests/test_automations_ops.py
git commit -m "perf(rpc): offload blocking fs/git/store ops to threads and confine disk_transcript"
```

---

### Task 4: 拆解 3 组可立即消除的模块循环依赖

**Files:**
- Modify: `zenagent/cli/rpc/ops_project.py`（用本地 `_ProjectHost(Protocol)` 替代 `TYPE_CHECKING` 导入 `RpcHost`）
- Create: `zenagent/mcp/schema.py`（承载 `McpServerConfig` 数据类，无 upward imports）
- Modify: `zenagent/mcp/config.py`, `zenagent/mcp/builtin.py`（两者共同导入 `zenagent.mcp.schema.McpServerConfig`，`config.py` 重导出 `McpServerConfig` 保持外部 API 不变）
- Create: `zenagent/agent/session_info.py`（提取 `SessionInfo` 与只读头/摘要解析原语，脱离 `Session` 持久化类）
- Modify: `zenagent/agent/session.py`, `zenagent/agent/session_index.py`, `zenagent/agent/session_sidecars.py`（单向依赖 `session -> session_index -> session_info` 与 `session -> session_sidecars`）
- Modify: `docs/architecture/budget.json`（通过 `scripts/check_shape.py --update` 收紧已消除的环）
- Test: `tests/test_check_shape.py`, `tests/test_session_index.py`, `tests/test_mcp_builtin.py`

**Interfaces:**
- `zenagent/mcp/schema.py::McpServerConfig`（与原 `zenagent/mcp/config.py::McpServerConfig` 字段、属性完全一致，并通过 `zenagent.mcp.config` 继续导出）。
- `zenagent/agent/session_info.py::SessionInfo` 与 `read_session_info(path: Path) -> SessionInfo`（通过 `zenagent.agent.session` 继续导出 `SessionInfo` 与 `Session.read_info`）。

- [ ] **Step 1: 写/确认基线断言**

运行 `.venv/bin/python scripts/import_graph.py --json /tmp/ig_before_t4.json` 确认当前有 5 组环。

- [ ] **Step 2: 断开 `cli.rpc.host <-> cli.rpc.ops_project`**
  - 在 `ops_project.py` 定义 `_ProjectHost(Protocol)`，删除 `from zenagent.cli.rpc.host import RpcHost`。

- [ ] **Step 3: 断开 `mcp.builtin <-> mcp.config`**
  - 将 `McpServerConfig` 迁入 `zenagent/mcp/schema.py`，在 `mcp/config.py` 重导出并在 `mcp/builtin.py` 直接导入 `zenagent.mcp.schema`。

- [ ] **Step 4: 断开 `agent.session <-> agent.session_index <-> agent.session_sidecars`**
  - 检查 `session_sidecars.py` 与 `session.py`、`session_index.py` 的导入边，将 `SessionInfo` 与无状态摘要解析提取至 `zenagent/agent/session_info.py`（或使 `session_index.py` 不再导入 `session.py`、`session_sidecars.py` 不反向导入 `session.py`）。

- [ ] **Step 5: 验证 3 组环彻底消失并收紧 `budget.json`**

Run: `.venv/bin/python scripts/check_shape.py --update && .venv/bin/python scripts/check_shape.py && .venv/bin/mypy zenagent && .venv/bin/pytest tests/test_mcp_builtin.py tests/test_session_index.py tests/test_session.py tests/test_project_rpc.py -q`
Expected: `import_graph` 仅剩 2 组环（`app` 巨环 与 已知 `loop<->tool_exec` 常量环），`mypy` 全过，测试 PASS。

- [ ] **Step 6: 提交**

```bash
git add zenagent/cli/rpc/ops_project.py zenagent/mcp/schema.py zenagent/mcp/config.py zenagent/mcp/builtin.py zenagent/agent/session_info.py zenagent/agent/session.py zenagent/agent/session_index.py zenagent/agent/session_sidecars.py docs/architecture/budget.json
git commit -m "refactor(arch): break rpc.ops_project, mcp.builtin, and session_index import cycles"
```

---

### Task 5: 倒转 `tools/automations.py -> app` 反向依赖 + 补全 `test_layering.py`

**Files:**
- Create: `zenagent/automations/__init__.py`, `zenagent/automations/file_lock.py`, `zenagent/automations/schedule.py`, `zenagent/automations/store.py`, `zenagent/automations/due.py`, `zenagent/automations/runner.py`（定义 `AutomationDispatch` 回调注册 seam 与 `RunSetupError`）
- Modify: `zenagent/app/file_lock.py`, `zenagent/app/automation_schedule.py`, `zenagent/app/automation_store.py`, `zenagent/app/automation_due.py`（保留薄重导出兼容层，不破坏既有 `app` 与测试导入）
- Modify: `zenagent/app/automation_run.py`（向 `zenagent.automations.runner` 注册 `dispatch_run` 与 `trash_run_sessions` 实现，复用 `set_live_runner` 逻辑）
- Modify: `zenagent/tools/automations.py`（仅导入 `zenagent.automations.*`，完全消除对 `zenagent.app.*` 的导入；`build_automation_tools(root, *, dispatch_run=..., trash_runs=...)` 支持显式注入并在未传时走 `zenagent.automations.runner` 钩子）
- Modify: `zenagent/llm_hints.py`（用本地 `_AgentHost(Protocol)` 替代 `TYPE_CHECKING` 导入 `zenagent.app.runtime.Runtime`，将基础层从 `app` 环中彻底剥离）
- Modify: `zenagent/app/bootstrap.py` / `zenagent/app/runtime.py`（在 `Runtime` 装配或模块接线处确保注册/注入 `automation_run` 实现）
- Modify: `tests/test_layering.py`（新增 `test_tools_never_imports_app_or_cli()` 与 `test_app_never_imports_cli()`）
- Modify: `docs/architecture/budget.json`（运行 `scripts/check_shape.py --update`，30 模块环缩减为 27 模块）
- Test: `tests/test_layering.py`, `tests/test_tools_automations.py`, `tests/test_automation_run.py`

**Interfaces:**
- `zenagent/automations/runner.py`:
  - `class RunSetupError(Exception)`
  - `register_automation_hooks(*, dispatch_run=..., trash_run_sessions=...) -> None`
  - `async def dispatch_run(task: Task) -> RunRecord`
  - `def trash_run_sessions(task_id: str) -> list[str]`
- `zenagent/tools/automations.py::build_automation_tools(root: Path, *, dispatch_run=None, trash_runs=None) -> list[AgentTool]`（保持 1 个必选参数向后兼容）。

- [ ] **Step 1: 先在 `tests/test_layering.py` 写失败测试**

```python
def test_tools_never_import_app_or_cli():
    tools_dir = APP_DIR.parent / "tools"
    for path in sorted(tools_dir.rglob("*.py")):
        mods = _imported_modules(path.read_text())
        bad = sorted(m for m in mods if m.startswith(("zenagent.app", "zenagent.cli")))
        assert not bad, f"{path.relative_to(REPO)} violates tools-only-downward invariant: {bad}"


def test_app_never_imports_cli():
    for path in sorted(APP_DIR.rglob("*.py")):
        mods = _imported_modules(path.read_text())
        bad = sorted(m for m in mods if m.startswith("zenagent.cli"))
        assert not bad, f"{path.relative_to(REPO)} imports cli layer: {bad}"
```

- [ ] **Step 2: 运行分层测试确认 `test_tools_never_import_app_or_cli` 失败**

Run: `.venv/bin/pytest tests/test_layering.py -v`
Expected: FAIL on `zenagent/tools/automations.py`。

- [ ] **Step 3: 抽出 `zenagent/automations/` 领域包并反转 `tools/automations.py` 依赖**
  - 下沉 `file_lock` / `schedule` / `store` / `due` / `runner` 至 `zenagent/automations/`（仅依赖 `zenagent.project` 与 stdlib）。
  - `zenagent/app/{file_lock,automation_schedule,automation_store,automation_due}.py` 保留重导出。
  - `zenagent/tools/automations.py` 改导入 `zenagent.automations.*`；确保 `tests/test_tools_automations.py` 无注入调用 `build_automation_tools(root)` 时仍与原行为一致（`app/bootstrap.py`、`app/runtime.py` 及 `app/automation_run.py` 在需要执行无头轮次时完成钩子注册；若在无 `app` 注入的纯工具单测中调用 `run`，由 `runner` 默认懒触发或显式报告未注册/注入）。

- [ ] **Step 4: 验证全部分层测试、自动化测试与 `check_shape.py --update`**

Run: `.venv/bin/python scripts/check_shape.py --update && .venv/bin/pytest tests/test_layering.py tests/test_tools_automations.py tests/test_automation_run.py tests/test_automation_headless.py tests/test_automation_store.py -q`
Expected: PASS，且 `budget.json.cycles` 中原 30 模块环缩减为 27 模块（`zenagent.tools`、`zenagent.tools.automations` 与 `zenagent.llm_hints` 脱离）。

- [ ] **Step 5: 提交**

```bash
git add zenagent/automations zenagent/app zenagent/tools/automations.py tests/test_layering.py docs/architecture/budget.json
git commit -m "refactor(arch): invert tools/automations dependency out of app and enforce full layering"
```

---

### Task 6: 全量门禁验收

- [ ] **Step 1: 运行唯一 CI 门禁 `bash scripts/check.sh`**

Run: `bash scripts/check.sh`
Expected: `uv sync` / `ruff check .` / `mypy zenagent` / `scripts/check_shape.py` / `scripts/gen_rpc_ts.py --check` / `scripts/check_worktrees.py` / `pytest -q` 全部退出码 0。

- [ ] **Step 2: 复核剩余已知环与待办边界**

Run: `.venv/bin/python scripts/import_graph.py --json /tmp/ig_final.json`
Expected: `cycle groups: 2`（仅剩已按计划延后处理的 `app/` 装配环与已知的 `agent.loop <-> agent.tool_exec` 常量环）。
