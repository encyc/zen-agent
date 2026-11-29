# 会话切换：只看不绑定 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 桌面端点击会话只查看不绑定（`session resume` 挪到第一次写入），并把 `Runtime.close()` 改成先落盘。

**Architecture:** 新模块 `desktop/src/state/viewSwitch.ts` 承担"查看"（`viewSession`）与"绑定"（`resumeInto` / `bindSession` / `sendForView`）；"当前会话"归客户端所有，会话 store 记一个 `resident` 标志；未驻留会话的转录由 host 既有的 `disk_transcript` 应答，**协议不变、`host.py` 不变**。假后端的转录应答搬到 `dev/transcriptMock.ts`，按会话应答并带 `resident`。

**Tech Stack:** Python (uv/pytest) + React/zustand（node --test）+ Playwright e2e（脚本化 bridge）。

**Spec:** `docs/superpowers/specs/2026-11-29-session-view-switch-design.md`

## Global Constraints

- 协议不变、`zenagent/cli/rpc/host.py` 不变。唯一的服务端改动是 Task 2（`close()` 顺序）与 Task 3（`delete` 的忙碌守护，见该任务的说明）。
- 架构预算（`scripts/check_architecture.py`）：`desktop/src/state/appStore.ts` 只许 1195 行以内（现 1155）；`desktop/src/dev/bridge.ts` 上限 1040（现 1038），转录应答必须搬出去；其余文件 800 行上限，新模块 `viewSwitch.ts` / `transcriptMock.ts` 不得超。
- i18n：桌面端新增键必须 zh/en 两份都加（`desktop/src/i18n/messages.ts`）。
- **查看不发 `session resume`**；**`cancel` 永不绑定**（取消不该拉起 Runtime）。
- 每个任务以相关测试全绿收尾：Python 用 `uv run pytest -q <文件>`（在工作树根目录），桌面端用 `cd desktop && pnpm test && pnpm build`；最终 `bash scripts/check.sh` 与 `cd desktop && pnpm lint:tokens && pnpm lint:motion && pnpm test && pnpm build && pnpm e2e` 全绿。
- 提交方式：特性工作树 `.worktrees/view-switch`、分支 `feat/view-switch`，逐任务提交；**不 push、不合并**。
- 不要读取或打印 `~/.zenagent/settings.json`（里面有明文密钥）。

## Review Focus

- **未驻留视图上的隐式会话操作**（`compact` / `undo` / `fork` / 待发队列与待办的清理）：host 会把它们转给项目的活跃槽位，作用到另一个会话上。期望：先绑定再发，请求落在屏幕上的会话。测试：Task 8 `a session op on an unheld view binds first`。
- **残留的 `resident`**（槽位被 LRU 驱逐，或被别的窗口的重载挤掉后，视图仍标着驻留）：回车后被 `session_invalid` 拒。期望：重绑一次，消息只进目标会话、只送达一次。测试：Task 6 `a stale residency is rebound and the prompt goes through`。
- **删除 / 归档正在查看的未驻留会话**：期望视图落到槽位的当前会话；删除别的行不动视图；另一个会话在跑时删除第三个会话不该被拒。测试：Task 4 `deleting the session on screen moves the view…`、Task 3 `deleting another session's file leaves a running slot alone`。
- **连续点击 A→B→C，或绑定期间用户切走**：迟到的转录 / 绑定应答不得重绘，也不得把视图拽回；消息仍进按下回车时的那个会话。测试：Task 7 `a late snapshot for a session the person already left does not paint`、`a bind that finishes after the person moved on does not pull the view back`。
- **绑定进行中再次回车，或绑定被拒**：期望只发一次 `resume`、一条消息；被拒时草稿原样留在输入框。测试：Task 6 `a second Enter during a bind sends nothing more`、`a refused bind keeps the draft`。

---

### Task 1: 工作树、文档与基线

**Files:**
- Create: `.worktrees/view-switch/`（`git worktree add`，分支 `feat/view-switch`）
- Move: `docs/superpowers/specs/2026-11-29-session-view-switch-design.md`、`docs/superpowers/plans/2026-11-29-session-view-switch.md`（从主检出移入工作树）

**Interfaces:**
- Produces: 后续所有任务的工作目录 `.worktrees/view-switch`；基线数字（切换绘制耗时）记入 Task 10。

- [ ] **Step 1: 建工作树**（按 `superpowers:using-git-worktrees`）

Run（主检出根目录）: `git worktree add .worktrees/view-switch -b feat/view-switch main`
Expected: `git worktree list` 多出 `.worktrees/view-switch  c35d76c0 [feat/view-switch]`

- [ ] **Step 2: 把两份文档移入工作树并安装依赖**

Run（主检出根目录，逐条）:
```bash
mv docs/superpowers/specs/2026-11-29-session-view-switch-design.md .worktrees/view-switch/docs/superpowers/specs/
mv docs/superpowers/plans/2026-11-29-session-view-switch.md .worktrees/view-switch/docs/superpowers/plans/
```
然后在 `.worktrees/view-switch` 下 `uv sync --extra cli --dev` 与 `cd desktop && pnpm install --frozen-lockfile`
Expected: 主检出 `git status` 不再列出这两份文件；`uv run pytest -q tests/test_incremental_persist.py` 与 `cd desktop && pnpm test` 在改动前全绿

- [ ] **Step 3: 量基线**（不入门禁，脚本不入库）

在 `desktop/e2e/` 下临时写 `_measure.spec.ts`：`boot` 到 `/work/p`（`zen.last.cwd`），脚本化 bridge 给 b 一段转录；`page.evaluate` 里记 `performance.now()`、点击 b 行，用 `MutationObserver` 等 b 的首行文本出现，返回差值；连点 a/b 各 5 次取中位数。跑完把数字写进 Task 10 的对照表，然后删除该文件。
Expected: 得到"改动前"的中位数

- [ ] **Step 4: 提交文档**

```bash
git add docs/superpowers/specs/2026-11-29-session-view-switch-design.md docs/superpowers/plans/2026-11-29-session-view-switch.md
git commit -m "docs: view ≠ run session switching spec and plan"
```

---

### Task 2: Python — `close()` 先落盘

**Files:**
- Modify: `zenagent/app/runtime.py:632-666`（`close()`）
- Modify: `docs/internals/persistence.md`（"不变量"列表）
- Test: `tests/test_incremental_persist.py`

**Interfaces:**
- Produces: `Runtime.close()` 的第一步（tracer 之后）执行 `await self._tail.join()` 与尾部落盘，先于 LSP / MCP / 后台 job 的收尾。无签名变化。

- [ ] **Step 1: 写失败测试**（加在 `test_a_dead_disk_throughout_the_run_still_lands_at_close` 之后）

```python
async def test_close_lands_the_tail_before_the_slow_teardown(runtime_factory):
    """The desktop grants a dying child about three seconds: the transcript is
    written first, not after whatever slow teardown comes before it today."""
    runtime = await runtime_factory(stream_fn=tool_then_text_stream())
    path = runtime.session.path
    with make_dead_disk():
        await runtime.agent.prompt("read the readme")
        assert Session(path).load() == [], "the run's own writes were refused"

    gate = asyncio.Event()

    class SlowMcp:
        async def close(self) -> None:
            await gate.wait()

    runtime.mcp = SlowMcp()  # type: ignore[assignment]
    closing = asyncio.create_task(runtime.close())
    await asyncio.sleep(0.05)
    try:
        assert kinds_on_disk(path) == [
            UserMessage,
            AssistantMessage,
            ToolResultMessage,
            AssistantMessage,
        ], "the deferred tail lands while the slow teardown is still waiting"
        assert not closing.done()
    finally:
        gate.set()
        await closing
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest -q tests/test_incremental_persist.py -k close_lands`
Expected: FAIL，断言信息指出盘上只有 `[]`（`close()` 还卡在 `manager.close()`）

- [ ] **Step 3: 调整 `close()`**

把 `close()` 里"join tail + `_flush_unpersisted`"那一块整体上移到 `tracer.close()` 之后、`release_clients()` 之前。保留原有注释，并把"shutdown is the last chance"一句改成说明它现在是第一步、桌面壳的宽限只有约 3 秒。

- [ ] **Step 4: 跑测试确认通过**

Run: `uv run pytest -q tests/test_incremental_persist.py`
Expected: PASS（全部）

- [ ] **Step 5: 文档**

在 `docs/internals/persistence.md` 的"不变量"列表末尾加一条：

```markdown
- **关闭先落盘**：`Runtime.close()` 第一步 join 并落盘 tail，先于 LSP / MCP / 后台 job 的收尾（桌面壳的宽限只有约 3 秒）。
```

- [ ] **Step 6: 提交**

```bash
git add zenagent/app/runtime.py tests/test_incremental_persist.py docs/internals/persistence.md
git commit -m "fix(runtime): land the transcript tail before the slow teardown"
```

---

### Task 3: Python — `delete` 只守护槽位自己的会话

**计划阶段新增，spec 之外。** 查看不绑定之后，"Y 在跑时查看 X 并删除 X"会让 `session delete`（带 `session: X` 标签）落到项目的活跃槽位 Y；今天它只要自己忙就一律拒绝，并且删除后会 `reload_transcript(drop_pending=True)`——丢掉 Y 排队中的消息。只有槽位**自己**的会话才归它的 run 所有。协议不变：请求与应答形状不变，只是拒绝条件收窄。

**Files:**
- Modify: `zenagent/cli/rpc/ops_session.py:470-480`（`_session_op` 的 `delete` 分支）
- Test: `tests/test_rpc_v2.py`（`test_busy_session_ops_cross_as_session_busy` 附近）

**Interfaces:**
- Produces: `session op=delete` 仅当 `target == runtime.session.path`（槽位自己的会话）且槽位忙时拒绝 `session_busy`；删除别的会话不重载本槽位的转录。应答不变：`{"path": <trash 路径>}`。

- [ ] **Step 1: 写失败测试**

先把 `test_busy_session_ops_cross_as_session_busy` 里的 delete 请求改成带路径（行为不变：删自己的会话仍然 `session_busy`）：

```python
    await server._handle_line(
        json.dumps(
            {
                "type": "session",
                "id": "d",
                "op": "delete",
                "path": str(runtime.session.path),
            }
        )
    )
```

再加一条：

```python
async def test_deleting_another_sessions_file_leaves_a_running_slot_alone(runtime_factory):
    """Only the slot's own conversation belongs to its run. The desktop views
    sessions no slot holds, so its delete arrives at whatever slot is active:
    trashing some other session's file must go through, and the running
    slot's queued turns must survive."""
    from zenagent.agent.session import Session, unique_session_path

    runtime, server, writes, _queue = await build(
        runtime_factory, stream_fn=await slow_stream()
    )
    runtime.agent.replace_messages([UserMessage(content="hello", timestamp=1)])
    other = Session(unique_session_path("other", root=runtime.root))
    await other.append(UserMessage(content="other", timestamp=1))
    server.chat.queue_follow_up("queued while the run is on")
    await server._handle_line(
        json.dumps({"type": "prompt", "id": "p", "text": "hi"})
    )
    await asyncio.sleep(0.05)

    await server._handle_line(
        json.dumps({"type": "session", "id": "d", "op": "delete", "path": str(other.path)})
    )

    frames = {message.get("id"): message for message in decode(writes)}
    assert frames["d"]["ok"] is True, frames["d"]
    assert not other.path.exists()
    assert server.agent.is_streaming is True, "the run never noticed"
    # Today's delete reloads the busy slot with drop_pending=True: one queued
    # turn would vanish with somebody else's file.
    assert server.chat.drop_pending() == 1, "its queued turn is still waiting"

    server.agent.abort()
    await asyncio.gather(server._task, return_exceptions=True)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest -q tests/test_rpc_v2.py -k "deleting_another or busy_session_ops"`
Expected: `deleting_another` FAIL（应答是 `session_busy`）；`busy_session_ops` PASS

- [ ] **Step 3: 收窄守护**

`delete` 分支改为：先取 `target`（缺失 → `Refusal("delete needs path")`）；`own = self.runtime.session.path == Path(target)`；`own and self.busy` 才拒绝；`if self.chat is not None and own:` 才重载。注释一句：桌面端会查看没有槽位的会话，它的删除请求带着屏幕上的会话标签到达。

- [ ] **Step 4: 跑测试确认通过**

Run: `uv run pytest -q tests/test_rpc_v2.py`
Expected: PASS（全部）

- [ ] **Step 5: 提交**

```bash
git add zenagent/cli/rpc/ops_session.py tests/test_rpc_v2.py
git commit -m "fix(rpc): delete refuses only the slot's own busy session"
```

---

### Task 4: 会话 store 的 `resident` 与列表采纳语义

本任务不改变用户可见行为（点击仍然 resume），只是把"当前会话"的所有权交给客户端，供后续任务使用。

**Files:**
- Modify: `desktop/src/state/stores.ts:37-52`（`SessionState`）
- Modify: `desktop/src/state/appStore.ts`：`AppState.refreshSessions`（:110）、`refreshStatus`（:322）、`refreshSessions`（:342）、`refreshTranscript`（:652）、`resumeSession`（:956）、`deleteSession`（:971）、`archiveSession`（:977）、`newSession` / `forkSession` / `importSession` / `undoLast`、`refreshAfterSessionChange`（:1148）
- Test: `desktop/tests/viewSwitch.test.ts`（新建；后续任务继续往里加）

**Interfaces:**
- Produces:
  - `SessionState.resident: boolean`（初值 `true`）、`setResident(resident: boolean): void`——`resident` 表示有槽位持有**屏幕上的**会话。
  - `refreshSessions(options?: { adopt?: boolean }): Promise<void>`——`adopt === true` 时采纳列表的 `current`；否则仅当"当前路径不在列表里且 `resident === false`"时才采纳（文件尚未落盘的新会话不在列表里，但被槽位持有）。
  - `refreshTranscript()` 在 `currentPath === null` 时采纳应答的 `session`，并在应答通过会话守卫后 `setResident(frame.resident !== false)`。
  - `refreshStatus()` 在 `resident === false` 时直接返回，不发请求。
  - `refreshAfterSessionChange(get, options?: { adopt?: boolean })`：先 `refreshSessions(options)`，再 `refreshTranscript() ∥ refreshStatus()`。
- Produces（测试夹具，Task 6/7/8/9 复用）: `scripted(options)` 假 host、`reset(host, current)`、`kinds(host)`，见 Step 1。

- [ ] **Step 1: 写夹具与失败测试**（新建 `desktop/tests/viewSwitch.test.ts`）

夹具：

```ts
/** A scripted host: `held` names the sessions a slot holds (the first one is
 * the slot's current session); `files` are session files nobody holds. */
interface ScriptedOptions {
  held?: string[]
  files?: Record<string, Row[]>
  refuseResume?: boolean
  resumeGate?: Promise<void>
  transcriptGates?: Record<string, Promise<void>>
}
interface Row { kind: string; id: string; text: string; timestamp: number }

/** `log` records every request the client sent (tags included); `held` is
 * the live set of held sessions, so a reset knows what the view may assume. */
function scripted(options: ScriptedOptions = {}): Bridge & { log: WireLog; held: Set<string> }
```

应答规则（所有 ok 应答带 `project: PROJECT`）：
- `transcript`：`session = payload.session ?? 槽位当前`；该会话在 `transcriptGates` 里先等闸门；被持有 → `resident: true`、`transcript: []`；在 `files` 里 → `resident: false`、文件里的行；都不在 → `{type:'error', code:'session_invalid'}`。
- `session list`：每个已知路径一行，`current: path === 槽位当前`，`project_path: PROJECT`。
- `session resume`：`refuseResume` → `{type:'error', code:'project_busy', message:'all 4 project slots are busy'}`；否则等 `resumeGate`，然后加入 `held`、设为当前，应答 `{ok:true, path}`。
- `session new` → 当前与 `held` 设为 `/work/p/sessions/fresh.jsonl`，应答 `{ok:true, path}`；`session fork` 同理用 `…/fork.jsonl`；`session delete` → 移出 `files`/`held`，若删的是当前则当前取 `held` 的第一个，应答 `{ok:true, path}`。
- `prompt` / `command` / `model` / `mode` / `follow_up` / `steer`：`session = payload.session ?? 槽位当前`；未被持有 → `{type:'error', code:'session_invalid', message:'no resident slot for session'}`；否则 ok。`command new` 等同 `session new` 但应答 `{ok:true, reset_transcript:true, message:'新会话'}`（不带 path）。
- `status`：`{ok:true, session: payload.session ?? 槽位当前, running:false, mode:'auto', model:'m', model_ref:'p/m', thinking:'high', pending:[], todos:[], usage:{input:0,output:0,cache_read:0,cache_write:0,cost:0}}`。
- 其它：`{type:'result', id, ok:true}`。

`reset(host, current)`：`_useBridge`、`_resetClientForTests`、`useChatStore.getState().reset()`、`useComposerStore` 清空、`useStatusStore.set(null)`、`useSessionStore.setSessions([])`、`setCurrent(current)`、`setResident(host.held.has(current))`、`useAppStore.setState({ project: PROJECT, connection: 'ready', busy: false, switching: null, pid: 7 })`。
`kinds(host)`：`session:<op>` / `command:<name>` / 其它取 `type`。

常量：`A` / `B` / `C` = `/work/p/sessions/{a,b,c}.jsonl`，`FRESH` = `/work/p/sessions/fresh.jsonl`。

测试：

```ts
test('a session list refresh never moves the view', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, B)
  await useAppStore.getState().refreshSessions()
  assert.equal(useSessionStore.getState().currentPath, B)
  assert.equal(useSessionStore.getState().sessions.length, 2)
})

test('an explicit adoption follows the slot current session', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, B)
  await useAppStore.getState().refreshSessions({ adopt: true })
  assert.equal(useSessionStore.getState().currentPath, A)
})

test('a view whose session left the listing follows the slot current session', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, B)
  // The file vanished elsewhere (another window deleted it): the next listing no longer has it.
  await host.invoke('rpc_send', { payload: { type: 'session', id: 'x', op: 'delete', path: B } })
  await useAppStore.getState().refreshSessions()
  assert.equal(useSessionStore.getState().currentPath, A)
})

test('a fresh session without a file stays the view', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  await useAppStore.getState().newSession()      // fresh is held, not listed
  await useAppStore.getState().refreshSessions()
  assert.equal(useSessionStore.getState().currentPath, FRESH)
})

test('a cold boot with no view adopts the session its transcript names', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  useSessionStore.getState().setCurrent(null)
  assert.equal(await useAppStore.getState().refreshTranscript(), true)
  assert.equal(useSessionStore.getState().currentPath, A)
  assert.equal(useSessionStore.getState().resident, true)
})

test('no status request leaves for a view no slot holds', async () => {
  const host = scripted({ held: [A], files: { [B]: [{ kind: 'user', id: 'b1', text: 'b 的行', timestamp: 1 }] } })
  reset(host, B)
  await useAppStore.getState().refreshTranscript()
  assert.equal(useSessionStore.getState().resident, false)
  await useAppStore.getState().refreshStatus()
  assert.equal(host.log.requests.filter((request) => request.type === 'status').length, 0)
})

test('deleting the session on screen moves the view; deleting another row keeps it', async () => {
  const host = scripted({ held: [A], files: { [B]: [], [C]: [] } })
  reset(host, B)
  await useAppStore.getState().deleteSession(C)
  assert.equal(useSessionStore.getState().currentPath, B)
  await useAppStore.getState().deleteSession(B)
  assert.equal(useSessionStore.getState().currentPath, A)
})
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd desktop && node --test tests/viewSwitch.test.ts`
Expected: FAIL（`resident` 不存在；采纳相关断言失败）

- [ ] **Step 3: 实现**

- `stores.ts`：`SessionState` 加 `resident: true` 初值与 `setResident`。
- `appStore.ts`：
  - `refreshSessions(options?)`：`setSessions` 后按 Interfaces 的规则决定是否 `setCurrent(列表里 current 的路径 ?? null)`。
  - `refreshStatus()`：开头加 `statusInFlight || !useSessionStore.getState().resident` 的早退。
  - `refreshTranscript()`：会话守卫前加"`currentPath === null` → `setCurrent(replySession)`"，守卫后 `setResident(frame.resident !== false)`。
  - `refreshAfterSessionChange(get, options?)`；调用点：`newSession` / `forkSession` / `importSession` / `undoLast` / `resumeSession` 传 `{ adopt: true }`；`deleteSession` 传 `{ adopt: useSessionStore.getState().currentPath === path }`；`archiveSession` 的非当前分支不传。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd desktop && pnpm test && pnpm build`
Expected: PASS（含既有的 `archivedSessions.test.ts`、`sessionPanes.test.ts`、`sessionBoot.test.ts`）

- [ ] **Step 5: 提交**

```bash
git add desktop/src/state/stores.ts desktop/src/state/appStore.ts desktop/tests/viewSwitch.test.ts
git commit -m "feat(desktop): the client owns the current session"
```

---

### Task 5: 假后端 — `transcriptMock.ts`

**Files:**
- Create: `desktop/src/dev/transcriptMock.ts`
- Modify: `desktop/src/dev/bridge.ts:76-83`（`BridgeState`）、`:276-293`（`case 'transcript'`）
- Test: `desktop/tests/bridge.test.ts`

**Interfaces:**
- Produces: `TranscriptMockState { sessionTranscripts?: Record<string, Record<string, unknown>[]> }`（并入 `BridgeState`）；`mockTranscript(state: BridgeState & TranscriptMockState, payload: Record<string, unknown>, held: string | undefined): Promise<Record<string, unknown>>`——`held` 是该项目槽位当前持有的会话。应答：`session = payload.session ?? held ?? ''`，`resident: held !== undefined && session === held`，`transcript = sessionTranscripts[session] ?? transcripts[project] ?? transcript ?? []`，其余字段（`notices`/`compactions`/`trace`）同今天；`hangTranscriptFrom` 与 `transcriptDelayMs` 在这里生效。

- [ ] **Step 1: 写失败测试**（`tests/bridge.test.ts`；`bootBridge` 的返回值加一项 `internals`）

```ts
test('a transcript names its session and says whether a slot holds it', async () => {
  const { internals, invoke } = bootBridge({
    sessionTranscripts: { '/sessions/b.jsonl': [{ kind: 'user', id: 'b1', text: 'b 的行', timestamp: 1 }] },
  })
  // The child's boot pins the session its slot holds, the way --resume does.
  await internals.invoke('rpc_start', { options: { cwd: '/work/p', args: [] } })

  const held = await invoke({ type: 'transcript', id: 't1', project: '/work/p', session: '/sessions/a.jsonl' })
  assert.equal(held.session, '/sessions/a.jsonl')
  assert.equal(held.resident, true)

  const other = await invoke({ type: 'transcript', id: 't2', project: '/work/p', session: '/sessions/b.jsonl' })
  assert.equal(other.resident, false)
  assert.deepEqual((other.transcript as { id: string }[]).map((row) => row.id), ['b1'])

  const untagged = await invoke({ type: 'transcript', id: 't3', project: '/work/p' })
  assert.equal(untagged.session, '/sessions/a.jsonl')
  assert.equal(untagged.resident, true)
})
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd desktop && node --test tests/bridge.test.ts`
Expected: FAIL（`held.resident` 为 `undefined`）

- [ ] **Step 3: 实现**

`transcriptMock.ts` 按 `fsMock.ts` 的样式（`import type { BridgeState } from './bridge.ts'`）。`bridge.ts`：`BridgeState extends PluginMockState, TranscriptMockState`；`case 'transcript'` 的函数体换成一行 `return mockTranscript(state, payload, slotSessions.get(root))`。

- [ ] **Step 4: 跑测试与预算确认通过**

Run: `cd desktop && pnpm test && pnpm build && cd .. && python3 scripts/check_architecture.py`
Expected: PASS；`bridge.ts` 行数下降

- [ ] **Step 5: 提交**

```bash
git add desktop/src/dev/transcriptMock.ts desktop/src/dev/bridge.ts desktop/tests/bridge.test.ts
git commit -m "feat(desktop): the scripted bridge answers transcripts per session"
```

---

### Task 6: 绑定 — `viewSwitch.ts` 的 `resumeInto` / `bindSession` / `sendForView`

点击行为本任务不变（仍 resume），先把"写入即绑定"的机制落地。

**Files:**
- Create: `desktop/src/state/viewSwitch.ts`
- Modify: `desktop/src/state/appStore.ts`（`AppState.switching`、`submit`、`runCommand`、`followUp`、`steer`、`setModel`、`setMode`、`resumeSession`、`importSession`、模块底部的 `runSessionOp` / `statusOp` / `runSessionCommand` / `showActionError`）
- Modify: `desktop/src/App.tsx:330-345`（进度条文案）、`desktop/src/i18n/messages.ts:100,474` 附近
- Test: `desktop/tests/viewSwitch.test.ts`

**Interfaces:**
- Produces（`viewSwitch.ts`）:
  - `type Switching = { path: string; kind?: 'session' }`
  - `interface SwitchHooks { get(): { switching: Switching | null; client(): RpcClient; refreshTranscript(): Promise<boolean>; refreshSessions(): Promise<void>; refreshStatus(): Promise<void>; refreshCatalog?(): Promise<void> }; set(partial: { busy?: boolean; switching?: Switching | null }): void }`
  - `showActionError(value: unknown): void`（从 `appStore.ts` 搬来）
  - `resumeInto(hooks, path: string): Promise<boolean>`——无条件绑定：置 `switching {path, kind:'session'}` → 发 `{type:'session', op:'resume', path}` → 被拒则显示错误、返回 false → 应答通过后，若视图仍是调用时的会话则 `setCurrent(应答 path ?? path)` 与 `setResident(true)`（用户中途切走则不拽回）→ `await restorePrefs(() => hooks.get())` → true；`finally` 清 `switching`。
  - `bindSession(hooks, path: string | null): Promise<boolean>`——`path === null` 或（`path === currentPath && resident`）直接 true；`switching !== null`（已有切换在进行）返回 false 且不提示；否则 `resumeInto`。
  - `sendForView(hooks, payload, options?: { bind?: boolean }): Promise<Record<string, unknown> | null>`——默认先 `bindSession(currentPath)`；给 payload 显式加 `session: currentPath`（非 null 时）；应答为 `session_invalid` 且 `path !== null` 时 `resumeInto` 后重发一次；绑定被拒或传输失败返回 null。
- Produces（`appStore.ts`）: `AppState.switching: Switching | null`；`putDraftBack(text, images)`（模块内）。

- [ ] **Step 1: 写失败测试**

```ts
test('a stale residency is rebound and the prompt goes through', async () => {
  // The view still reads as held, but its slot is gone (LRU, another window's
  // resume): the host refuses the first prompt and the bind-retry lands it.
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, B)
  useSessionStore.getState().setResident(true)
  useComposerStore.getState().setDraft('hi')
  await useAppStore.getState().submit()
  assert.deepEqual(
    kinds(host).filter((kind) => !['status', 'models', 'commands'].includes(kind)),
    ['prompt', 'session:resume', 'prompt'],
  )
  const prompts = host.log.requests.filter((request) => request.type === 'prompt')
  assert.equal(prompts.length, 2, 'refused once, then sent once — never twice')
  assert.ok(prompts.every((request) => request.session === B))
  assert.equal(useComposerStore.getState().draft, '')
})

test('a second Enter during a bind sends nothing more', async () => {
  let release!: () => void
  const host = scripted({ held: [A], files: { [B]: [] }, resumeGate: new Promise<void>((resolve) => { release = resolve }) })
  reset(host, B)
  useComposerStore.getState().setDraft('first')
  const first = useAppStore.getState().submit()
  const second = useAppStore.getState().submit()
  assert.equal(useAppStore.getState().switching?.kind, 'session')
  release()
  await Promise.all([first, second])
  assert.equal(kinds(host).filter((kind) => kind === 'session:resume').length, 1)
  assert.equal(kinds(host).filter((kind) => kind === 'prompt').length, 1)
})

test('a refused bind keeps the draft', async () => {
  const host = scripted({ held: [A], files: { [B]: [] }, refuseResume: true })
  reset(host, B)
  useComposerStore.getState().setDraft('keep me')
  await useAppStore.getState().submit()
  assert.equal(kinds(host).includes('prompt'), false)
  assert.equal(useComposerStore.getState().draft, 'keep me')
  assert.equal(useAppStore.getState().switching, null)
})

test('binding a fresh runtime replays the saved choices before the prompt', async () => {
  const restore = withPrefs({ 'zen.pref.mode': 'plan', 'zen.pref.model': 'p/m2', 'zen.pref.thinking': 'low' })
  try {
    const host = scripted({ held: [A], files: { [B]: [] } })
    reset(host, B)
    useComposerStore.getState().setDraft('hi')
    await useAppStore.getState().submit()
    assert.deepEqual(
      kinds(host).filter((kind) => !['status', 'models', 'commands'].includes(kind)),
      ['session:resume', 'mode', 'model', 'command:thinking', 'prompt'],
    )
  } finally {
    restore()
  }
})

test('/new adopts the listed session before refetching its transcript', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  await useAppStore.getState().runCommand('new', '')
  const kindsSoFar = kinds(host)
  const listAt = kindsSoFar.indexOf('session:list')
  const transcriptAt = kindsSoFar.lastIndexOf('transcript')
  assert.ok(listAt >= 0 && transcriptAt > listAt, 'the listing lands before the transcript it names')
  assert.equal(host.log.requests[transcriptAt]?.session, FRESH)
  assert.equal(useSessionStore.getState().currentPath, FRESH)
})
```

`withPrefs(entries)`：装一个 `Map` 支撑的 `localStorage` 桩（样式同 `tests/prefs.test.ts` 的 `withStorage`），返回还原函数。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd desktop && node --test tests/viewSwitch.test.ts`
Expected: FAIL（`switching.kind`、`session:resume` 的顺序、草稿等断言失败）

- [ ] **Step 3: 实现 `viewSwitch.ts`**（按 Interfaces；`showActionError` 搬入并从 `appStore.ts` 导入）

- [ ] **Step 4: 改 `appStore.ts`**

- `switching: { path: string } | null` → `Switching | null`。
- `submit()`：先 `const path = currentPath`，`if (!(await bindSession({ get, set }, path))) return`；然后才读草稿、清草稿与图片；`payload` 带 `session: path`；`session_invalid` 分支改为 `resumeInto` 后重发一次，重绑被拒则 `putDraftBack(text, images)` 并返回。
- `putDraftBack(text, images)`：草稿为空就放回原文，否则把原文放在现有草稿前面；图片 `addImages`。
- `runCommand` / `setModel` / `setMode` / `followUp` / `steer`：改用 `sendForView`，返回 null 即返回。`runCommand` 的 `reset_transcript` 分支顺序改为 `await refreshSessions({ adopt: true })` → `await refreshTranscript()`。
- `resumeSession(path)`：`if (!(await resumeInto({ get, set }, path))) return; await refreshAfterSessionChange(get, { adopt: true })`。
- `runSessionOp(hooks, payload, after, options?)` / `statusOp(hooks, payload)` / `runSessionCommand(hooks, name, argument)`：经 `sendForView`；`newSession`、`importSession` 与 `deleteSession` 传 `{ bind: false }`（它们自带目标；Task 3 之后删除不需要空闲槽位）。

- [ ] **Step 5: 进度条与文案**

`App.tsx`：`switching.kind === 'session'` 时标签取会话列表里该路径的 `title`（`useSessionStore` 选择器），否则沿用 `projectLabel`；文案键 `connection.binding`。
`messages.ts`：zh `'connection.binding': '正在准备会话「{path}」…'`，en `'connection.binding': 'Preparing session “{path}”…'`。

- [ ] **Step 6: 跑测试确认通过**

Run: `cd desktop && pnpm test && pnpm build`
Expected: PASS

- [ ] **Step 7: 提交**

```bash
git add desktop/src/state/viewSwitch.ts desktop/src/state/appStore.ts desktop/src/App.tsx desktop/src/i18n/messages.ts desktop/tests/viewSwitch.test.ts
git commit -m "feat(desktop): bind a session on its first write, not on click"
```

---

### Task 7: 查看不绑定 — `viewSession`、`openSession`、e2e

**Files:**
- Modify: `desktop/src/state/viewSwitch.ts`（加 `viewSession`）
- Modify: `desktop/src/state/appStore.ts`（`openSession`；删除 `resumeSession`）
- Modify: `desktop/src/App.tsx:311`（`SessionView` 加 key）、`desktop/src/state/sessionPanes.ts:210-217`（`focus` 改调 `openSession`，临时）
- Modify: `desktop/e2e/session.spec.ts:118`、`desktop/e2e/panes.spec.ts:23`
- Test: `desktop/tests/viewSwitch.test.ts`

**Interfaces:**
- Produces: `viewSession(hooks, path): Promise<void>`——同路径直接返回；`setCurrent(path)`、`useStatusStore.set(null)`、`set({ busy: false })`；`await refreshTranscript()`（列表刷新不在点击路径上，侧栏行由既有的 `turn_end` / 结果帧刷新维持）；未加载成功且仍在该会话 → `useChatStore.getState().reset()`；`resident` 为真 → `refreshStatus()`。
- Removes: `AppState.resumeSession`（调用点只剩 `sessionPanes.focus`，改为 `openSession`）。

- [ ] **Step 1: 写失败测试**

```ts
test('viewing a session costs one transcript request and no resume', async () => {
  const host = scripted({ held: [A], files: { [B]: [{ kind: 'user', id: 'b1', text: 'b 的行', timestamp: 1 }] } })
  reset(host, A)
  await useAppStore.getState().openSession(B)
  assert.deepEqual(kinds(host), ['transcript'])
  assert.equal(useSessionStore.getState().currentPath, B)
  assert.equal(useSessionStore.getState().resident, false)
  assert.equal(useChatStore.getState().nodes.length, 1, 'painted from the file')
  assert.equal(useChatStore.getState().nodes[0]?.kind, 'user')
  assert.equal(useAppStore.getState().busy, false)
  assert.equal(useStatusStore.getState().status, null)
})

test('clicking the session on screen again sends nothing', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  await useAppStore.getState().openSession(A)
  assert.deepEqual(kinds(host), [])
})

test('a held session is viewed with its status', async () => {
  const host = scripted({ held: [A, B], files: {} })
  reset(host, A)
  await useAppStore.getState().openSession(B)
  assert.deepEqual(kinds(host), ['transcript', 'status'])
  assert.equal(useSessionStore.getState().resident, true)
})

test('a late snapshot for a session the person already left does not paint', async () => {
  let release!: () => void
  const host = scripted({
    held: [A],
    files: { [B]: [{ kind: 'user', id: 'b1', text: 'b 的行', timestamp: 1 }], [C]: [{ kind: 'user', id: 'c1', text: 'c 的行', timestamp: 1 }] },
    transcriptGates: { [B]: new Promise<void>((resolve) => { release = resolve }) },
  })
  reset(host, A)
  const toB = useAppStore.getState().openSession(B)
  await useAppStore.getState().openSession(C)
  release()
  await toB
  assert.deepEqual(useChatStore.getState().nodes.map((node) => node.id), ['c1'])
  assert.equal(useSessionStore.getState().currentPath, C)
})

test('a refused snapshot clears the previous conversation', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  useChatStore.getState().applyEvent({ type: 'message_start', message: { role: 'user', text: 'a 的旧行' } } as never)
  await useAppStore.getState().openSession(C)     // C has no file and no slot
  assert.deepEqual(useChatStore.getState().nodes, [])
})

test('a bind that finishes after the person moved on does not pull the view back', async () => {
  let release!: () => void
  const host = scripted({
    held: [A],
    files: { [B]: [], [C]: [{ kind: 'user', id: 'c1', text: 'c 的行', timestamp: 1 }] },
    resumeGate: new Promise<void>((resolve) => { release = resolve }),
  })
  reset(host, B)
  useComposerStore.getState().setDraft('for b')
  const sending = useAppStore.getState().submit()
  await useAppStore.getState().openSession(C)
  release()
  await sending
  assert.equal(useSessionStore.getState().currentPath, C)
  assert.equal(host.log.requests.find((request) => request.type === 'prompt')?.session, B)
})
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd desktop && node --test tests/viewSwitch.test.ts`
Expected: FAIL（`openSession` 发了 `session:resume` 与列表 / 状态请求）

- [ ] **Step 3: 实现**

`viewSwitch.ts` 加 `viewSession`；`appStore.ts` 的 `openSession` 同项目分支改为 `viewSession({ get, set }, path)`，删除 `resumeSession`；`sessionPanes.focus` 的第一段改为 `await useAppStore.getState().openSession(path)`；`App.tsx`：`<SessionView key={sessionPath ?? 'none'} sessionPath={sessionPath} />`。

- [ ] **Step 4: 跑单测确认通过**

Run: `cd desktop && pnpm test && pnpm build`
Expected: PASS

- [ ] **Step 5: 改写并新增 e2e**

`session.spec.ts` 的 `'switching sessions in one project resumes without a project switch'` 改为：

```ts
test('switching sessions in one project views without a resume or a project switch', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('zen.last.cwd', '/work/p'))
  await boot(
    page,
    initialState({
      running: false,
      sessionTranscripts: { '/sessions/b.jsonl': [{ kind: 'user', id: 'b1', text: 'B 会话的对话', timestamp: 1 }] },
    }),
  )
  await page.locator('[data-session-path="/sessions/b.jsonl"]').click()
  // The highlight moves at once; the transcript is the one request the click costs.
  await expect(page.locator('[data-session-path="/sessions/b.jsonl"]')).toHaveAttribute('data-current', 'true')
  await expect(page.locator('[data-session-path="/sessions/a.jsonl"]')).not.toHaveAttribute('data-current', 'true')
  await expect(page.getByText('B 会话的对话')).toBeVisible()
  await expect
    .poll(() =>
      page.evaluate(() =>
        (window.__ZEN_E2E__.calls as { type: string; op?: string; session?: string }[]).some(
          (call) => call.type === 'transcript' && call.session === '/sessions/b.jsonl',
        ),
      ),
    )
    .toBe(true)
  assert.equal(
    await page.evaluate(() => window.__ZEN_E2E__.calls.some((call) => call.type === 'session' && call.op === 'resume')),
    false,
  )
  assert.equal(await page.evaluate(() => window.__ZEN_E2E__.projectOps?.length ?? 0), 0)
  assert.equal(await page.evaluate(() => window.__ZEN_E2E__.starts.length), 1)
})

test('the first message in a viewed session binds it', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('zen.last.cwd', '/work/p'))
  await boot(
    page,
    initialState({
      running: false,
      sessionTranscripts: { '/sessions/b.jsonl': [{ kind: 'user', id: 'b1', text: 'B 会话的对话', timestamp: 1 }] },
    }),
  )
  await page.locator('[data-session-path="/sessions/b.jsonl"]').click()
  await expect(page.getByText('B 会话的对话')).toBeVisible()

  const composer = page.locator('[data-shell-composer] textarea')
  await composer.fill('第二条')
  await composer.press('Enter')
  await expect
    .poll(() =>
      page.evaluate(() => {
        const calls = window.__ZEN_E2E__.calls as { type: string; op?: string; path?: string; session?: string; text?: string }[]
        return calls
          .filter((call) => (call.type === 'session' && call.op === 'resume') || call.type === 'prompt')
          .map((call) => (call.type === 'session' ? `resume:${call.path}` : `prompt:${call.session}:${call.text}`))
      }),
    )
    .toEqual(['resume:/sessions/b.jsonl', 'prompt:/sessions/b.jsonl:第二条'])
})

test('row state does not leak across sessions', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('zen.last.cwd', '/work/p'))
  // Row ids restart at v1 in every session, so both transcripts reuse them.
  const turn = [
    { kind: 'user', id: 'u1', text: 'go', timestamp: 1 },
    {
      id: 't1',
      kind: 'tool',
      call_id: 'c1',
      name: 'read_file',
      args_preview: '{"path":"a.ts"}',
      args: { path: 'a.ts' },
      status: 'ok',
      result_text: 'file',
      duration_ms: 400,
    },
  ]
  await boot(page, initialState({ running: false, sessionTranscripts: { '/sessions/a.jsonl': turn, '/sessions/b.jsonl': turn } }))
  const fold = () => page.getByRole('button', { name: /已处理.*步骤/ })
  await fold().click()
  await expect(fold()).toHaveAttribute('aria-expanded', 'false')

  await page.locator('[data-session-path="/sessions/b.jsonl"]').click()
  await expect(page.locator('[data-session-path="/sessions/b.jsonl"]')).toHaveAttribute('data-current', 'true')
  // b mounts its own rows: the fold a's reader closed is not b's.
  await expect(fold()).toHaveAttribute('aria-expanded', 'true')
})
```

`panes.spec.ts` 的 `'focusing a pane resumes its session and its composer addresses it'`：标题改为 `'focusing a pane views its session and its composer addresses it'`；"点击 pane 头"之后的断言从"发出了 resume"改为"**没有**发出 resume"；回车后的 prompt 断言不变（session 为 b）。

- [ ] **Step 6: 跑 e2e 确认通过**

Run: `cd desktop && pnpm e2e -- session.spec.ts panes.spec.ts`
Expected: PASS

- [ ] **Step 7: 提交**

```bash
git add desktop/src/state/viewSwitch.ts desktop/src/state/appStore.ts desktop/src/App.tsx desktop/src/state/sessionPanes.ts desktop/tests/viewSwitch.test.ts desktop/e2e/session.spec.ts desktop/e2e/panes.spec.ts
git commit -m "feat(desktop): viewing a session no longer binds it to a runtime"
```

---

### Task 8: 其余写操作先绑定、分屏 pane、composer 偏好回退

**Files:**
- Modify: `desktop/src/state/appStore.ts`（`deleteSession` 传 `{ bind: false }`；`forkSession` / `undoLast` / `compactNow` / `promotePending` / `dequeuePending` / `interruptPending` / `clearContinuations` / `clearPending` / `clearTodos` / `renameSession` / `togglePin` 经 Task 6 的 `sendForView`，默认绑定）
- Modify: `desktop/src/state/sessionPanes.ts:219-249,306-329`（静态 pane 的 `submit` / `submitCommand`）、`desktop/src/state/prefs.ts`、`desktop/src/ui/composer/InputBar.tsx:51-55`
- Test: `desktop/tests/viewSwitch.test.ts`、`desktop/tests/sessionPanes.test.ts`、`desktop/tests/prefs.test.ts`

**Interfaces:**
- Produces: `prefModelLabel(ref: string | null): string`（`prefs.ts`）——`provider/model` 取 `/` 之后的部分，null 取 `''`。
- Consumes: `bindSession`、`sendForView`（Task 6）。

- [ ] **Step 1: 写失败测试**

`tests/viewSwitch.test.ts`：

```ts
test('a session op on an unheld view binds first', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, B)
  await useAppStore.getState().compactNow()
  assert.deepEqual(kinds(host).filter((kind) => kind !== 'status' && kind !== 'models' && kind !== 'commands').slice(0, 2),
    ['session:resume', 'session:compact'])
  assert.equal(host.log.requests.find((request) => request.op === 'compact')?.session, B)
})

test('rename and pin bind first', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, B)
  await useAppStore.getState().renameSession('新名字')
  assert.deepEqual(kinds(host).slice(0, 2), ['session:resume', 'command:rename'])
  await useAppStore.getState().togglePin(true)
  // Held since the rename: the pin goes straight out, with no second bind.
  assert.ok(kinds(host).includes('command:pin'))
  assert.equal(kinds(host).filter((kind) => kind === 'session:resume').length, 1)
})

test('cancel never binds', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, B)
  await useAppStore.getState().cancel()
  assert.deepEqual(kinds(host), ['cancel'])
})

test('new carries its own target and never binds first', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, B)
  await useAppStore.getState().newSession()
  assert.equal(kinds(host)[0], 'session:new')
})
```

`tests/sessionPanes.test.ts`：

```ts
test('focusing a static pane views it without a resume', async () => {
  const bridge = scripted({ transcriptStatic: true })
  reset(bridge)
  const store = usePanesStore.getState()
  await store.open(A)
  await store.focus(A)
  assert.equal(useSessionStore.getState().currentPath, A)
  assert.equal(bridge.log.requests.filter((request) => request.op === 'resume').length, 0)
  assert.equal(usePanesStore.getState().panes[1]?.live, false)
})

test('a command in a static pane binds it first', async () => {
  const bridge = scripted({ transcriptStatic: true })
  reset(bridge)
  await usePanesStore.getState().open(A)
  await usePanesStore.getState().runCommand(A, 'retry', '')
  const kinds = bridge.log.requests.map((request) => `${request.type}:${(request as { op?: string }).op ?? (request as { name?: string }).name ?? ''}`)
  assert.ok(kinds.indexOf('session:resume') >= 0 && kinds.indexOf('session:resume') < kinds.indexOf('command:retry'))
})
```

`tests/prefs.test.ts`：

```ts
test('prefModelLabel shows the bare id of a qualified ref', () => {
  assert.equal(prefModelLabel('opencode-go/glm-5.3'), 'glm-5.3')
  assert.equal(prefModelLabel('bare'), 'bare')
  assert.equal(prefModelLabel(null), '')
})
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd desktop && node --test tests/viewSwitch.test.ts tests/sessionPanes.test.ts tests/prefs.test.ts`
Expected: FAIL（未绑定的 `session:compact`、`command:rename` 直接发出；`focus` 仍 resume；`prefModelLabel` 不存在）

- [ ] **Step 3: 实现**

- `appStore.ts`：确认其余列出的操作都经 `sendForView`（默认绑定），无遗漏（`grep -n "client().send" desktop/src/state/appStore.ts` 只剩 `cancel`、`approve`、`resolveAsk`、`exportSession` 与经 `sendForView` 的路径）。
- `sessionPanes.ts`：静态 pane 的 `submit`：`if (!pane.live) { if (!(await bindSession(panesHooks(), path))) { patchPane(path, { draft: text }); return } await loadSnapshot(path) }`（绑定被拒把文字放回 pane；绑定后重取快照，pane 转为 live）；`submitCommand` 在 pane 静态时同样先 `bindSession` 再 `loadSnapshot`。`panesHooks()` 即现有的 `appHandling()`。
- `prefs.ts` 加 `prefModelLabel`；`InputBar.tsx`：`status === null` 时 `mode` / `model` / `thinking` 回退到 `loadPrefs()`（`model` 经 `prefModelLabel`）。
- `panes.spec.ts` 的 `'focusing a pane views its session…'`：回车后的断言补上"`resume:/sessions/b.jsonl` 先于 prompt"。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd desktop && pnpm test && pnpm build && pnpm e2e -- panes.spec.ts`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add desktop/src/state/appStore.ts desktop/src/state/sessionPanes.ts desktop/src/state/prefs.ts desktop/src/ui/composer/InputBar.tsx desktop/tests/viewSwitch.test.ts desktop/tests/sessionPanes.test.ts desktop/tests/prefs.test.ts
git commit -m "feat(desktop): every write binds the viewed session; panes view without a resume"
```

---

### Task 9: 按会话缓存快照（可裁剪）

**Files:**
- Modify: `desktop/src/state/viewSwitch.ts`（`viewSession` 存取快照）
- Test: `desktop/tests/viewSwitch.test.ts`

**Interfaces:**
- Produces: `SESSION_SNAPSHOT_LIMIT = 8`；`sessionSnapshots: PaneCache`（以会话路径为 key）；`viewSession` 离开会话前存 `useChatStore.getState().pane()`，切换后若新会话有缓存则先 `restorePane`，随后由转录校正。`reset()` 里清空它。

- [ ] **Step 1: 写失败测试**

```ts
test('returning to a session paints its cached pane before the snapshot', async () => {
  let release!: () => void
  const host = scripted({
    held: [A],
    files: { [B]: [] },
    transcriptGates: { [A]: new Promise<void>((resolve) => { release = resolve }) },
  })
  reset(host, A)
  useChatStore.getState().applyEvent({ type: 'message_start', message: { role: 'user', text: 'a 的行' } } as never)
  await useAppStore.getState().openSession(B)
  const back = useAppStore.getState().openSession(A)
  // A's snapshot is still in flight; the cached pane is already on screen.
  assert.equal(useChatStore.getState().nodes[0]?.kind, 'user')
  release()
  await back
  assert.equal(useChatStore.getState().nodes[0]?.kind, 'user')
})
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd desktop && node --test tests/viewSwitch.test.ts`
Expected: FAIL（`nodes[0]` 为 `undefined`：A 的转录还在闸门后）

- [ ] **Step 3: 实现**

`viewSession` 里：`setCurrent(path)` 之前 `sessionSnapshots.set(离开的路径, { session: 离开的路径, pane: chat.pane() })`（离开的路径非 null 时）；之后 `const cached = sessionSnapshots.get(path); if (cached !== undefined) chat.restorePane(cached.pane)`。测试的 `reset()` 加 `sessionSnapshots.clear()`。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd desktop && pnpm test && pnpm build && pnpm e2e -- session.spec.ts`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add desktop/src/state/viewSwitch.ts desktop/tests/viewSwitch.test.ts
git commit -m "feat(desktop): cache the last eight session panes for instant back-and-forth"
```

---

### Task 10: 收尾 — 门禁、对照、评审

**Files:**
- Modify: `docs/superpowers/specs/2026-11-29-session-view-switch-design.md`（状态行）

- [ ] **Step 1: 全量门禁**

Run: `bash scripts/check.sh`
Expected: 全绿。`check_worktrees.py` 若因**别人的**工作树报可回收，只记录、不执行 `--apply`。

Run: `cd desktop && pnpm lint:tokens && pnpm lint:motion && pnpm test && pnpm build && pnpm e2e`
Expected: 全绿

- [ ] **Step 2: 量改动后**

同 Task 1 的临时脚本再跑一次，删除脚本。对照表（Task 1 的基线 / 现在）写进给用户的汇报。

| | 改动前（中位数） | 改动后（中位数） |
|---|---|---|
| 同项目切换：点击 → 新会话首行出现 | 基线：__ ms | __ ms |

- [ ] **Step 3: 整分支评审**

用最强模型派一个全新的评审者，范围是 `main..feat/view-switch` 的全部提交与 spec；Review Focus 五条逐条核对；有问题按 `superpowers:requesting-code-review` 的流程修完再过一遍门禁。

- [ ] **Step 4: spec 状态**

状态行改为 `状态：已实现（feat/view-switch，未合并）`，提交：

```bash
git add docs/superpowers/specs/2026-11-29-session-view-switch-design.md
git commit -m "docs: mark the session view-switch spec implemented"
```
