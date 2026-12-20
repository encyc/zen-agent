# Coding Space 原生 Swarm（`/swarm`）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 `zen-agent` 项目 Coding 空间内实现由 `/swarm` 按需激活的原生多 Agent 协作编队（对标 Antigravity 完整原语：共享消息板、零成本 `@mention` 休眠与原地复活、Git Worktree 隔离、热切模型、`fork`、helper 嵌套，以及 Desktop `RightPanel` 一等 Swarm 面板）。

**Architecture:** 新建轻量顶层子系统 `zenagent/swarm/`（严格向下依赖 `agent/` 与 `subagent/` 原语，绝不反向导入 `app/` 或 `cli/`），通过 `SwarmHostCallbacks` 协议在 `zenagent/app/` 侧接线动态工具注入、独立 `@coordinator` 唤醒、`ApprovalRouter` 审批路由和 Session 旁路持久化；前端通过 `zenagent/cli/rpc/` 推流接入 `desktop/src/state/swarmStore.ts` 与 `RightPanel` 一等 `SwarmPanel` Tab，并复用现有 `SubagentTranscript` 与审批卡片组件。

**Tech Stack:** Python 3.12+ (`asyncio`, `dataclasses`, `pytest`), TypeScript + React + Zustand (`desktop/`), Vitest, Vite, ESLint, `scripts/gen_rpc_ts.py`.

**Spec:** [docs/superpowers/specs/2026-12-20-coding-swarm-design.md](file:///Users/mac/zen-agent/docs/superpowers/specs/2026-12-20-coding-swarm-design.md)

## Global Constraints

- **分层依赖**：`cli → app → (swarm | subagent | tools | mcp | plugins) → agent → providers → types/events`。`zenagent/swarm/` 禁止导入 `zenagent.app` 或 `zenagent.cli`（由 `tests/test_layering.py` 永久断言，且 `scripts/import_graph.py --runtime` 0 新增环）。
- **核心依赖**：`pyproject.toml` 核心依赖保持仅 `httpx`，不引入新第三方库。
- **无默认模型契约**：绝不回退到 `config.toml` 的 `default_model`；`swarm(action="add")` 未传 `model` 时继承调用方显式模型；当前会话未选模型时拒绝激活 `/swarm`。
- **普通会话零开销**：未激活 `/swarm` 的 Coding 会话不挂载 Swarm 工具、不注入 Swarm 系统提示词、不改动现有 prompt goldens。
- **规模护栏**：单 Swarm 默认最多 12 个存活成员；helper 最大嵌套深度 2 层；Roster Name 为 `^[a-z0-9][a-z0-9_-]{0,23}$`，禁用保留名 `all`、`coordinator`、`coordinator-*`、`user`。
- **Desktop 样式与 i18n 门禁**：Swarm 文案放入独立 `desktop/src/i18n/messages-swarm.ts`（不增改 `messages.ts`）；全部 CSS 须通过 7 项样式门禁（`lint:tokens/motion/elevation/radius/mix/refs/scales`）与 `eslint --max-warnings=0`。
- **平台可移植**：`zenagent/swarm/` 顶层不得导入 POSIX-only 模块。

## Review Focus

- **代码块内 `@name` 误触发唤醒**：成员在消息板贴代码/装饰器（如 `@pytest.fixture` 或 fenced code block 中的 `@backend`）时，绝不能解析为真实 `@mention` 误唤醒成员（在 Task 1 `test_parse_mentions_ignores_code_blocks` 钉死）。
- **`swarm_wait` 竞态漏帖**：Worker 正在执行 Turn 期间板面已有新 `@` 帖，紧接着调用 `swarm_wait(since=旧seq)` 时必须立即返回新帖而非永久挂起（在 Task 3 `test_swarm_wait_returns_immediately_when_missed_messages_exist` 钉死）。
- **`@all` 误复活历史 `stopped` 成员**：重启后存在多个 `stopped` 成员，发 `@all` 仅唤醒 `waiting` 成员而不自动复活 `stopped` 成员，避免误爆 token；仅显式 `@name` 原地复活（在 Task 3 `test_at_all_does_not_revive_stopped_members_but_direct_mention_does` 钉死）。
- **脏 Worktree 误销毁**：`kill` 一个有未提交或未合入提交的 `share`/`branch` 成员且未传 `force=true` 时，必须拒绝删除并返回 diff 摘要，绝不静默丢代码（在 Task 2 `test_remove_dirty_worktree_refused_without_force` 钉死）。
- **Coordinator 挂起在 `swarm_wait` 时用户发新消息**：用户从主聊天框发言必须立即打断 `swarm_wait` 优先响应用户，且不中断后台正在干活的 Worker（在 Task 4 `test_user_message_interrupts_coordinator_swarm_wait_without_stopping_workers` 钉死）。

---

## File Structure

- `zenagent/swarm/__init__.py` — 公共 API 导出
- `zenagent/swarm/types.py` — 不可变/序列化领域类型与命名校验
- `zenagent/swarm/board.py` — 公共消息板（`board.jsonl`、递增 `seq`、`@mention` 解析、异步唤醒总线）
- `zenagent/swarm/store.py` — 旁路目录持久化（`<sessions_dir>/swarms/<stem>/`、`state.json`、`members/<name>.jsonl`、`fork` 拷贝、`trash_swarm_dir`）
- `zenagent/swarm/workspace.py` — `inherit` / `share` / `branch` 工作区管理与脏状态检查（复用 `zenagent/subagent/worktree.py`）
- `zenagent/swarm/prompts.py` — Coordinator 与 Worker 的紧凑协议提示词
- `zenagent/swarm/runtime.py` — `SwarmSession` 核心状态机、成员协程调度、热切换模型、原地复活、owner 权限
- `zenagent/swarm/tools.py` — `swarm` / `post_message` / `read_board` / `swarm_wait` 4 个 `AgentTool`
- `zenagent/app/swarm_wiring.py` — `SwarmHostCallbacks` 实现、动态工具挂载/卸载、独立 `@coordinator` 唤醒、`ApprovalRouter` 路由
- `zenagent/app/commands/swarm.py` — `/swarm`（激活/追加、`status`、`stop`、`close`）命令体
- `zenagent/app/commands/registry.py` — 注册 `/swarm` 命令
- `zenagent/app/sessions/manager.py` & `zenagent/app/projects.py` — Session 删除时调用 `trash_swarm_dir`
- `zenagent/cli/rpc/protocol/_swarm.py` & `protocol/__init__.py` — Swarm RPC 请求与推送事件契约
- `zenagent/cli/rpc/ops_swarm.py` & `host.py` & `slot_pool.py` — RPC 处理器、事件推流、Slot 防回收、优雅停机
- `desktop/src/rpc/wire.gen.ts` — 由 `scripts/gen_rpc_ts.py` 自动生成
- `desktop/src/state/swarmStore.ts` — Swarm 前端状态（花名册、消息板、活跃状态、成员流桥接）
- `desktop/src/state/stores.ts` — `WorkPanelTabKind` 增加 `'swarm'`
- `desktop/src/i18n/messages-swarm.ts` & `locale.ts` — 中英对称 Swarm 文案
- `desktop/src/ui/rightbar/SwarmPanel.tsx` & `SwarmPanel.module.css` — 右侧栏 Swarm 一等面板
- `desktop/src/ui/rightbar/RightPanel.tsx` — 挂载 `'swarm'` Tab 与成员 Transcript 联动
- `desktop/src/ui/approval/` — 审批卡片展示 `swarm:<name>` 来源徽章

---

### Task 1: Swarm 领域类型、消息板（BoardStore）与旁路持久化（SwarmStore）

**Files:**
- Create: `zenagent/swarm/__init__.py`
- Create: `zenagent/swarm/types.py`
- Create: `zenagent/swarm/board.py`
- Create: `zenagent/swarm/store.py`
- Test: `tests/swarm/test_board_and_store.py`

**Interfaces:**
- Consumes: `zenagent.types.Message`, `zenagent.types.message_from_json`
- Produces:
  - `zenagent.swarm.types`: `MemberState` (`"working" | "waiting" | "stopped" | "killed"`), `WorkspaceMode` (`"inherit" | "share" | "branch"`), `SwarmStatus` (`"active" | "closed"`), `BoardMessage`, `MemberRecord`, `SwarmState`, `SwarmSnapshot`, `validate_member_name(name: str) -> str`, `parse_mentions(text: str) -> tuple[str, ...]`
  - `zenagent.swarm.board.BoardStore`: `append(author: str, text: str, *, kind: str = "message") -> BoardMessage`, `read(*, since: int | None = None, limit: int = 20, seqs: list[int] | None = None) -> list[BoardMessage]`, `head_seq() -> int`, `wait_for(member: str, *, since: int, mentions_only: bool = True, cancel_event: asyncio.Event | None = None) -> list[BoardMessage]`, `notify_all() -> None`
  - `zenagent.swarm.store`: `SWARMS_DIRNAME = "swarms"`, `swarm_dir(session_path: str | Path) -> Path`, `trash_swarm_dir(session_path: str | Path, trash_dir: str | Path) -> Path | None`, `SwarmStore(root: Path)` with `load_state() -> SwarmState | None`, `save_state(state: SwarmState) -> None`, `archive_current() -> Path | None`, `member_transcript_path(name: str) -> Path`, `load_member_messages(name: str) -> list[Message]`, `save_member_messages(name: str, messages: list[Message]) -> None`, `fork_member_messages(source_messages: list[Message], target_name: str) -> None`

- [ ] **Step 1: 编写失败测试 `tests/swarm/test_board_and_store.py`**

覆盖：
- `test_validate_member_name_rules`：合法名（`backend`, `worker-1`, `a_2`）通过；非法名（大写、超 24 字符、`all`、`coordinator`、`coordinator-1`、`user`、以 `-` 开头）抛 `ValueError`。
- `test_parse_mentions_ignores_code_blocks`：普通文本 `@backend @all` 被提取；反引号 `` `@tests` `` 和 fenced code block ` ```py\n@reviewer\n``` ` 内的 `@` 被忽略。
- `test_board_append_read_since_and_seqs`：并发 `append` 严格递增 `seq`（1..N）且落盘 `board.jsonl`；`read(since=2, limit=2)` 返回 `[3, 4]`；`read(seqs=[4, 1, 99])` 按请求返回存在的序号；无 `since` 返回最新 `limit` 条。
- `test_board_wait_wakes_on_mention_and_cancel`：`wait_for("alice", since=1, mentions_only=True)` 忽略 `@bob` 帖，收到 `@alice` 或 `@all` 立即唤醒并返回 `seq > 1` 的全部新帖；传入 `cancel_event.set()` 立即退出返回空列表。
- `test_swarm_store_atomic_state_and_trash`：`save_state` / `load_state` 往返无损；`archive_current` 将旧 `state.json` 与 `board.jsonl` 移入 `archives/`；`trash_swarm_dir` 将 `<sessions_dir>/swarms/<stem>` 移入 trash。

- [ ] **Step 2: 运行测试确认失败**

Run: `uv run pytest tests/swarm/test_board_and_store.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'zenagent.swarm'`)

- [ ] **Step 3: 实现 `types.py`、`board.py`、`store.py` 与 `__init__.py`**

要点：
- `parse_mentions` 先剥离 fenced code blocks（`` ```...``` ``）与 inline code（`` `...` ``）再匹配 `(?<![A-Za-z0-9_])@([a-z0-9][a-z0-9_-]{0,23})`，去重保序。
- `BoardStore` 持有一个 `asyncio.Lock` 保护写盘，和一个 `asyncio.Condition` 广播新帖通知；`wait_for` 先在锁内检查 `seq > since` 是否有匹配帖，若有直接返回，避免漏帖竞态。
- `SwarmStore.save_state` 采用同目录临时文件 + `os.replace` 原子落盘；`load_member_messages` / `save_member_messages` 复用 `Message.to_json()` / `message_from_json()`。

- [ ] **Step 4: 运行测试并静态检查**

Run: `uv run pytest tests/swarm/test_board_and_store.py -v && uv run ruff check zenagent/swarm/ && uv run mypy zenagent/swarm/`
Expected: PASS，0 ruff/mypy 错误。

- [ ] **Step 5: 提交 Task 1**

```bash
git add zenagent/swarm/ tests/swarm/test_board_and_store.py
git commit -m "feat(swarm): add core types, board store, and session sidecar persistence"
```

---

### Task 2: 工作区隔离与脏状态守卫（`zenagent/swarm/workspace.py`）

**Files:**
- Create: `zenagent/swarm/workspace.py`
- Test: `tests/swarm/test_workspace.py`

**Interfaces:**
- Consumes: `zenagent.subagent.worktree` (`create_isolated_worktree`, `git_repo_root`, `WorktreeError`, `WorktreeLease`), `zenagent.swarm.types.WorkspaceMode`
- Produces:
  - `WorkspaceLeaseInfo` dataclass (`mode: WorkspaceMode`, `path: Path`, `repo_root: Path | None`, `base_sha: str`, `branch: str | None`)
  - `DirtyWorkspaceError(RuntimeError)` with `diff_stat: str`, `changed_files: list[str]`, `unmerged_commits: int`
  - `SwarmWorkspaceManager`:
    - `async prepare(mode: WorkspaceMode, *, base_dir: Path, swarm_id: str, member_name: str, read_only: bool = False) -> WorkspaceLeaseInfo`
    - `async inspect_dirty(lease: WorkspaceLeaseInfo) -> tuple[bool, str, list[str], int]`
    - `async cleanup(lease: WorkspaceLeaseInfo, *, force: bool = False) -> str`

- [ ] **Step 1: 编写失败测试 `tests/swarm/test_workspace.py`**

使用真实临时 `git init` 仓库与非 Git 临时目录，覆盖：
- `test_inherit_mode_returns_base_dir_and_cleanup_keeps_files`
- `test_share_mode_creates_detached_worktree_and_clean_cleanup_removes_it`
- `test_branch_mode_creates_named_branch_swarm_prefix`：验证分支名格式 `swarm/<short_id>/<name>`。
- `test_remove_dirty_worktree_refused_without_force`：在 `share` worktree 写入未提交文件或新增 commit 后，`cleanup(..., force=False)` 抛 `DirtyWorkspaceError` 且包含 `changed_files` / `unmerged_commits`；传 `force=True` 后成功清理目录。
- `test_non_git_dir_rejects_share_and_branch`：非 Git 目录调用 `prepare("share", ...)` / `prepare("branch", ...)` 抛 `WorktreeError`（不静默降级）。
- `test_plan_mode_rejects_write_worktrees`：`read_only=True` 时 `prepare("share", ...)` 抛 `ValueError`，`prepare("inherit", ...)` 正常通过。

- [ ] **Step 2: 运行测试确认失败**

Run: `uv run pytest tests/swarm/test_workspace.py -v`
Expected: FAIL (`ModuleNotFoundError`)

- [ ] **Step 3: 实现 `zenagent/swarm/workspace.py`**

要点：
- `share` 直接复用 `create_isolated_worktree(base_dir, label=f"swarm-{member_name}")`。
- `branch` 通过 `git worktree add -b swarm/<swarm_id[:8]>/<safe_name> <wt_path> HEAD` 创建命名分支工作区，并记录 `base_sha`。
- `inspect_dirty` 检查 `git status --porcelain` 与 `git rev-list --count <base_sha>..HEAD`（检测未提交改动和未合入提交）。

- [ ] **Step 4: 运行测试并静态检查**

Run: `uv run pytest tests/swarm/test_workspace.py -v && uv run ruff check zenagent/swarm/ && uv run mypy zenagent/swarm/`
Expected: PASS。

- [ ] **Step 5: 提交 Task 2**

```bash
git add zenagent/swarm/workspace.py tests/swarm/test_workspace.py
git commit -m "feat(swarm): add workspace isolation manager and dirty worktree guard"
```

---

### Task 3: Swarm 运行时状态机、协议提示词与四件套工具

**Files:**
- Create: `zenagent/swarm/prompts.py`
- Create: `zenagent/swarm/runtime.py`
- Create: `zenagent/swarm/tools.py`
- Modify: `zenagent/swarm/__init__.py`
- Test: `tests/swarm/test_runtime_and_tools.py`

**Interfaces:**
- Consumes: Task 1 (`types`, `board`, `store`), Task 2 (`workspace`), `zenagent.agent.protocol.AgentTool`, `zenagent.subagent.runtime.sanitize_resumed_messages`
- Produces:
  - `SwarmHostCallbacks` Protocol (`create_worker_agent`, `list_models`, `resolve_model`, `get_coordinator_messages`, `get_coordinator_model`, `on_coordinator_wake`, `on_swarm_event`, `is_read_only`)
  - `SwarmSession`:
    - `add_members(caller: str, *, name: str, brief: str, model: str | None = None, workspace: WorkspaceMode = "inherit", fork: str | None = None, n: int | None = None, tasks: list[str] | None = None) -> list[MemberRecord]`
    - `status_records() -> list[MemberRecord]`
    - `switch_model(caller: str, *, name: str | None, model: str) -> list[str]`
    - `kill_member(caller: str, *, name: str, force: bool = False) -> str`
    - `set_title(caller: str, title: str) -> str`
    - `post(author: str, text: str, *, kind: str = "message") -> BoardMessage`
    - `read_board(*, since: int | None = None, limit: int = 20, seqs: list[int] | None = None, status: bool = False) -> dict[str, Any]`
    - `wait_for_board(caller: str, *, since: int, mentions_only: bool = True) -> list[BoardMessage]`
    - `interrupt_coordinator_wait() -> None`
    - `stop_all() -> None`
    - `close(*, force: bool = False) -> None`
    - `shutdown() -> None`
    - `has_working_members() -> bool`
    - `snapshot() -> SwarmSnapshot`
  - `build_swarm_tools(session: SwarmSession, *, caller: str) -> list[AgentTool]`（返回 `swarm`, `post_message`, `read_board`, `swarm_wait`）
  - `build_coordinator_prompt(session: SwarmSession) -> str` & `build_worker_prompt(member: MemberRecord, brief: str) -> str`

- [ ] **Step 1: 编写失败测试 `tests/swarm/test_runtime_and_tools.py`**

用轻量 mock `Agent` 与 mock `SwarmHostCallbacks`，覆盖：
- `test_add_single_homogeneous_and_sharded_members`：单名、`n=3`、以及 `tasks=["a", "b"]` 派生出正确成员名与公开 brief 帖。
- `test_add_inherits_caller_model_and_rejects_when_unset`：验证无默认模型约束。
- `test_fork_copies_sanitized_history`：从 `coordinator` 或已有成员 `fork` 时，新成员 transcript 含父历史且剥离未闭合 tool call。
- `test_owner_permissions_and_non_cascading_kill`：Worker 招 helper 成功；Worker 不能 `kill`/`model` 同级或 Coordinator；Coordinator `kill` Worker 不杀死其 helper；超出 12 成员或深度 > 2 报错。
- `test_swarm_wait_returns_immediately_when_missed_messages_exist`：Review Focus 竞态测试。
- `test_at_all_does_not_revive_stopped_members_but_direct_mention_does`：Review Focus 原地复活测试。
- `test_hot_switch_model_keeps_history_and_refuses_working_member`：`waiting`/`stopped` 成员可切模型并保留历史继续跑；`working` 成员返回明确拒绝提示；支持 `<base>-*` 与 `"all"`。
- `test_tools_schema_and_execution`：验证 4 个 `AgentTool` 参数校验与返回内容。

- [ ] **Step 2: 运行测试确认失败**

Run: `uv run pytest tests/swarm/test_runtime_and_tools.py -v`
Expected: FAIL

- [ ] **Step 3: 实现 `prompts.py`、`runtime.py`、`tools.py` 并更新 `__init__.py`**

要点：
- 每个 Worker 跑在受监管 `asyncio.Task` 循环中：首次启动读取初始 brief 帖 → `agent.run(...)` → 落盘 `members/<name>.jsonl` → 若未主动调 `swarm_wait` 且结束 Turn，自动切入 `waiting(since=last_seen_seq, mentions_only=True)` 等待下次 `@` 唤醒（确保不会跑完一轮就死掉）。
- 任意未捕获异常记录为错误帖发到消息板并将成员切回 `waiting`（不拖垮整个 Swarm）。
- `interrupt_coordinator_wait()` 触发 Coordinator 专用的 `asyncio.Event`，立即结束 Coordinator 的 `swarm_wait` 而不影响任何 Worker。

- [ ] **Step 4: 运行测试并静态检查**

Run: `uv run pytest tests/swarm/ -v && uv run ruff check zenagent/swarm/ && uv run mypy zenagent/swarm/`
Expected: PASS。

- [ ] **Step 5: 提交 Task 3**

```bash
git add zenagent/swarm/ tests/swarm/test_runtime_and_tools.py
git commit -m "feat(swarm): implement SwarmSession runtime, prompts, and 4 core tools"
```

---

### Task 4: `zenagent/app/` 接线、`/swarm` 命令与分层门禁

**Files:**
- Create: `zenagent/app/swarm_wiring.py`
- Create: `zenagent/app/commands/swarm.py`
- Modify: `zenagent/app/commands/registry.py`
- Modify: `zenagent/app/chat.py`
- Modify: `zenagent/app/sessions/manager.py`
- Modify: `zenagent/app/projects.py`
- Modify: `tests/test_layering.py`
- Test: `tests/swarm/test_app_integration.py`

**Interfaces:**
- Consumes: Task 1–3 (`zenagent.swarm.*`), `zenagent.app.approval_router.ApprovalRouter`, `zenagent.subagent.policy`
- Produces:
  - `zenagent.app.swarm_wiring.AppSwarmBridge`: 挂载在 `ChatController` / `Runtime` 上，提供 `activate(objective: str)`, `restore_if_present()`, `status_text()`, `stop_all()`, `close(force: bool)`, `interrupt_coordinator_wait()`, `shutdown()`
  - `zenagent.app.commands.swarm.run_swarm_command(argument: str, bridge: AppSwarmBridge) -> str`
  - `tests/test_layering.py`: 新增 `test_swarm_never_imports_app_or_cli()` 并登记 `swarm.py`、`swarm_wiring.py`

- [ ] **Step 1: 编写失败测试 `tests/swarm/test_app_integration.py` 与分层断言**

覆盖：
- `test_slash_swarm_refuses_without_selected_model`：当前会话无显式模型时拒绝激活并给出清晰提示。
- `test_slash_swarm_activates_mounts_tools_and_close_unmounts`：激活前主 Agent 不含 Swarm 工具；`/swarm <目标>` 后挂载 4 工具；`/swarm close` 后卸载 4 工具且历史板面只读保留。
- `test_user_message_interrupts_coordinator_swarm_wait_without_stopping_workers`：Review Focus 交互测试。
- `test_coordinator_abort_does_not_stop_workers`：主聊天框停止只中断 Coordinator 当前 Turn，Worker 保持 `working`。
- `test_coordinator_wakes_on_board_mention_via_trusted_envelope`：`@coordinator` 触发可信 `<swarm-board-event>` 唤醒，不受 `MAX_CHAINED_WAKES=3` 截断。
- `test_worker_approval_routes_with_swarm_agent_id`：`ask` 模式下 Worker 触发审批携带 `agent_id="swarm:<name>"`。
- `test_session_delete_trashes_swarm_dir`：删除 Session 清理 `<sessions_dir>/swarms/<stem>`。
- `tests/test_layering.py::test_swarm_never_imports_app_or_cli`。

- [ ] **Step 2: 运行测试确认失败**

Run: `uv run pytest tests/swarm/test_app_integration.py tests/test_layering.py -v`
Expected: FAIL

- [ ] **Step 3: 实现 `swarm_wiring.py`、`commands/swarm.py` 并接线 `chat.py` / `registry.py` / `sessions/manager.py` / `projects.py`**

要点：
- Worker 工具装配复用 `subagent/policy.py` 的工具黑名单（禁 `ask`、`rewind`、`checkpoint*`、`todo`、`subagent`、`subagent_control`）+ 注入 `build_swarm_tools(session, caller=member_name)`。
- 在 `ChatController` 发送新用户消息前调用 `bridge.interrupt_coordinator_wait()`；当 Coordinator 处于空闲且收到 `@coordinator` 时，通过独立队列派发 `<swarm-board-event>` 触发下一轮 Turn。
- 更新 `tests/test_layering.py` 的 `APP_SUBPACKAGE_MODULES["commands"]`、`APP_ROOT_MODULES` 并添加 `test_swarm_never_imports_app_or_cli()`。

- [ ] **Step 4: 运行测试与分层/依赖检查**

Run: `uv run pytest tests/swarm/ tests/test_layering.py -v && uv run python scripts/import_graph.py --runtime`
Expected: PASS，0 新增循环依赖。

- [ ] **Step 5: 提交 Task 4**

```bash
git add zenagent/app/ tests/test_layering.py tests/swarm/test_app_integration.py
git commit -m "feat(swarm): wire /swarm command, approval routing, and session lifecycle in app layer"
```

---

### Task 5: RPC 协议、Host 事件推流与多会话 Slot 防回收

**Files:**
- Create: `zenagent/cli/rpc/protocol/_swarm.py`
- Create: `zenagent/cli/rpc/ops_swarm.py`
- Modify: `zenagent/cli/rpc/protocol/__init__.py`
- Modify: `zenagent/cli/rpc/host.py`
- Modify: `zenagent/cli/rpc/slot_pool.py`
- Modify: `desktop/src/rpc/wire.gen.ts`（通过 `scripts/gen_rpc_ts.py` 生成）
- Test: `tests/swarm/test_rpc_swarm.py`

**Interfaces:**
- Consumes: Task 4 (`AppSwarmBridge`), `zenagent/cli/rpc/protocol/_core.py`
- Produces:
  - RPC Ops: `swarm_snapshot`, `swarm_post`, `swarm_member_transcript`, `swarm_action`
  - RPC Events: `swarm_state`, `swarm_member_update`, `swarm_board_message`, `swarm_member_stream`
  - `slot_pool._slot_has_running_swarm(slot)`

- [ ] **Step 1: 编写失败测试 `tests/swarm/test_rpc_swarm.py`**

覆盖：
- `test_rpc_swarm_snapshot_post_and_events`：调用 `swarm_post` 后收到 `swarm_board_message` 推流，`swarm_snapshot` 返回完整花名册与消息板。
- `test_rpc_swarm_action_kill_dirty_returns_confirmation_required`：未传 `force=True` 遇到脏 worktree 返回结构化拒绝详情；传 `force=True` 成功清理。
- `test_slot_pool_protects_slot_with_running_swarm`：切走 Session 后，有 `working` 成员的 Slot 不被 `sweep_idle_slots` 回收。
- `test_rpc_host_close_shuts_down_active_swarms`：`RpcHost.close()` 将存活成员优雅落盘为 `stopped`。

- [ ] **Step 2: 运行测试确认失败**

Run: `uv run pytest tests/swarm/test_rpc_swarm.py -v`
Expected: FAIL

- [ ] **Step 3: 实现 `_swarm.py`、`ops_swarm.py`，接线 `host.py`、`slot_pool.py`，生成 TS 契约**

Run after coding: `uv run python scripts/gen_rpc_ts.py`

- [ ] **Step 4: 运行 RPC 与契约测试**

Run: `uv run pytest tests/swarm/ tests/test_rpc_contract.py -v && uv run python scripts/gen_rpc_ts.py --check`
Expected: PASS。

- [ ] **Step 5: 提交 Task 5**

```bash
git add zenagent/cli/rpc/ desktop/src/rpc/wire.gen.ts tests/swarm/test_rpc_swarm.py
git commit -m "feat(swarm): add RPC protocol, live event streaming, and slot pool protection"
```

---

### Task 6: Desktop Swarm 状态、i18n 与 `RightPanel` 一等 Swarm 面板

**Files:**
- Create: `desktop/src/state/swarmStore.ts`
- Create: `desktop/src/i18n/messages-swarm.ts`
- Create: `desktop/src/ui/rightbar/SwarmPanel.tsx`
- Create: `desktop/src/ui/rightbar/SwarmPanel.module.css`
- Modify: `desktop/src/i18n/locale.ts`
- Modify: `desktop/src/state/stores.ts`
- Modify: `desktop/src/state/frameRouter.ts`
- Modify: `desktop/src/ui/rightbar/RightPanel.tsx`
- Modify: `desktop/src/ui/approval/`（显示 `swarm:<name>` 成员来源徽章）
- Test: `desktop/src/state/swarmStore.test.ts`
- Test: `desktop/src/ui/rightbar/SwarmPanel.test.tsx`

**Interfaces:**
- Consumes: Task 5 生成的 `desktop/src/rpc/wire.gen.ts`、现有 `SubagentTranscript`、`useWorkPanelStore`
- Produces:
  - `useSwarmStore`: 管理当前及多会话 Swarm 快照、花名册、消息板增量追加、`postMessage`、`killMember`（含脏 worktree 二次确认态）、`stopAll`、`closeSwarm`、`openMemberTranscript`
  - `WorkPanelTabKind` 包含 `'swarm'`
  - `SwarmPanel` 组件：顶栏（标题、活跃计数、停止全部/关闭）+ 可折叠花名册（状态灯、模型、工作区徽章、点击打开 Transcript Tab）+ 公共消息板（`#seq`、`author`、`@mention` 高亮、Markdown 渲染）+ 带 `@` 补全的板面输入框

- [ ] **Step 1: 编写失败测试 `swarmStore.test.ts` 与 `SwarmPanel.test.tsx`**

覆盖：
- `swarmStore` 处理 `swarm_state` / `swarm_member_update` / `swarm_board_message` 事件并按 `seq` 去重排序；切换 Session 正确隔离状态。
- `SwarmPanel` 渲染花名册状态灯、模型名、消息板 `@mention` 高亮；点击成员触发打开右侧 Transcript Tab；输入框输入 `@` 过滤成员并发送 `swarm_post`；销毁脏 worktree 成员时弹出二次确认。
- 审批卡片对 `agentId="swarm:backend"` 渲染 `backend` 来源徽章。

- [ ] **Step 2: 运行前端测试确认失败**

Run: `cd desktop && pnpm test -- swarmStore SwarmPanel`
Expected: FAIL

- [ ] **Step 3: 实现 `swarmStore.ts`、`messages-swarm.ts`、`SwarmPanel.tsx/.module.css` 并接入 `RightPanel` 与审批卡片**

要点：
- 所有颜色、圆角、阴影、动效、字号严格使用 `desktop/src/styles/` 现有 CSS 变量 token，不写硬编码色值或自定义 keyframe，确保 7 项样式门禁一次性通过。
- 首次收到 `swarm_state(status="active")` 时自动在 `RightPanel` 打开并聚焦 `swarm` Tab；点击成员时复用现有 `SubagentTranscript` Tab 展示该成员转录流。

- [ ] **Step 4: 运行 Desktop 全量检查**

Run:
```bash
cd desktop && pnpm build && pnpm test && pnpm exec eslint --max-warnings=0 src/state/swarmStore.ts src/i18n/messages-swarm.ts src/ui/rightbar/SwarmPanel.tsx src/ui/rightbar/RightPanel.tsx && pnpm run lint:tokens && pnpm run lint:motion && pnpm run lint:elevation && pnpm run lint:radius && pnpm run lint:mix && pnpm run lint:refs && pnpm run lint:scales
```
Expected: 全部 0 错误、0 警告。

- [ ] **Step 5: 提交 Task 6**

```bash
git add desktop/
git commit -m "feat(desktop): add RightPanel Swarm tab, live board, roster, and approval badges"
```

---

### Task 7: 文档契约同步与全仓最终验证

**Files:**
- Modify: `docs/guide/commands.md`
- Modify: `README.md`（若包含命令计数契约测试）

- [ ] **Step 1: 同步 `/swarm` 命令文档与命令计数**

检查是否存在命令计数契约测试（如 `tests/test_docs*` 或 `tests/test_commands*`），将 `/swarm`（含 `status` / `stop` / `close`）补充到 `docs/guide/commands.md` 与相关计数中。

- [ ] **Step 2: 运行全仓后端门禁**

Run: `uv run pytest tests/swarm/ tests/test_layering.py tests/test_rpc_contract.py -q && uv run ruff check zenagent/ tests/swarm/ && uv run mypy zenagent/swarm/ zenagent/app/swarm_wiring.py zenagent/app/commands/swarm.py zenagent/cli/rpc/ops_swarm.py`
Expected: 全部通过。

- [ ] **Step 3: 运行仓库综合检查脚本与 Desktop 验证**

Run: `bash scripts/check.sh`（如存在预存 `messages.ts` allowlist 提示则核实无任何新增违规）与 `cd desktop && pnpm build && pnpm test`
Expected: 全部新增代码 0 报错、0 违规。

- [ ] **Step 4: 提交 Task 7**

```bash
git add docs/guide/commands.md README.md
git commit -m "docs(swarm): document /swarm command and sync command inventory"
```
