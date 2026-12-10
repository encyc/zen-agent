# 桌面 `/compact` 可见性 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 desktop 里敲 `/compact` 之后能看到它在跑、看到它跑完、看到它为什么没跑。

**Architecture:** 三个独立缺陷逐个修。① 桌面 `runCommand` 把命令卡片推在 `reset_transcript` 刷新**之前**，而 `loadSnapshot` 会用服务端 transcript 整体重建 `nodes`，卡片当场被擦——把它挪到刷新之后并用 `stayed` 门控。② 后端 `compact_now` 把三种互不相同的拒绝（正忙 / 流式中 / transcript 为空）折叠成同一个 `None`，而那个 `None` 的文案正是被 ① 擦掉的那张卡片——改成抛 `CompactionRefused`（带已本地化的原因），让每种拒绝各自说清楚。③ `status` 线上没有 `compacting` 字段，桌面分不清"在压缩"和"在跑回合"——加一个 optional 字段并重新生成 `wire.gen.ts`，桌面据此在 composer 显示压缩中。

**Tech Stack:** Python 3.11+ / asyncio / pytest；TypeScript + zustand（`node --test`）；`scripts/gen_rpc_ts.py` 生成 wire 类型。

**Spec:** `docs/superpowers/specs/2026-12-10-desktop-compact-visibility-design.md`

## Global Constraints

- `zenagent/agent/loop.py` **不得修改**。
- `zenagent.app.chat.ChatController` 的公开方法数上限是 **43**（`docs/architecture/budget.json`）——**不得新增公开方法**；`compact_now` / `compacting` / `cancel_compaction` 已存在，只改行为。
- `zenagent/cli/rpc/ops_session.py::SessionOps._session_op` 上限 **cx 73 / lines 175**，当前正好在上限——**不得增长**，只能把分支抽成模块级函数（同文件已有 `dispatch_session_snapshot` / `session_list_frame` / `disk_transcript` 三个先例）。
- `zenagent/cli/rpc/server.py::RpcServer._handle_line` 上限 **cx 47 / lines 163**——**不得改动**；`_status_result` 是另一个函数，可以改。
- `session op=compact` 的线上答案必须保持 `{"compacted": false}`（桌面从不发它，但协议在）。
- 自动压缩路径（`compact_now(force=True)`）**不得**因拒绝而抛异常——它必须永远不打断 session。
- `desktop/src/rpc/wire.gen.ts` 是生成物，**只能**用 `uv run python scripts/gen_rpc_ts.py` 重新生成，不得手改。
- `desktop/tests/errorWiring.test.ts` 用源码正则钉住 `runCommand` 的拒绝分支：`if (frame.type !== 'result' || !frame.ok) {` … 必须含 `pushCommand` / `refreshStatus` / `return`，且**不含** `handleResultFrame` / `showFrameError`；`runCommand` 必须以 `\n  },` 收尾。改动不得破坏这些形状。
- 新增 i18n key 必须 zh / en 两边都有；`t()` 调用点必须是**字面量**（`tests/test_i18n.py` 与 `desktop/tests/i18nKeys.test.ts` 扫字面量，动态 key 会变成孤儿）。
- 每个 Task 结束提交。worktree `/Users/mac/zen-agent/.agents/worktrees/desktop-compact`，分支 `fix/desktop-compact`。**不推、不合并**。

## Review Focus

- **压缩跑着的时候用户切走会话**：43 秒的摘要期间切到另一个 session，卡片不能落到新会话里。期望：视图变了就不推卡片。→ Task 1 的 `stayed` 测试钉住。
- **`reset_transcript` 的其它命令**：`/new`、`/fork`、`/resume`、`/retry`、`/handoff`、`/import` 走同一条路，它们的卡片今天同样被擦。期望：修一次全部修好，且测试不止覆盖 `/compact`。→ Task 1 用 `/new` + `/compact` 两个用例钉住。
- **自动压缩被新异常打断**：`force=True` 路径若抛 `CompactionRefused`，`_maybe_auto_compact` 会把它当失败记一条 notice，语义就变了。期望：自动路径仍然静默返回 `None`。→ Task 2 的 `force` 测试钉住。
- **旧桌面客户端遇到新 `status` 字段**：字段必须 optional，旧客户端忽略它而不是解析失败。→ Task 4 的协议测试钉住 `optional=True`。
- **TUI / REPL 共用 `commands.py`**：拒绝文案变化会同时改变 TUI 侧 `/compact` 的输出，这不是回归但必须被看见。期望：`tests/test_tui_compact.py` / `tests/test_repl_commands.py` 仍绿。→ Task 2 的全量测试步钉住。

压缩期间按 Esc（`cancel` 不带 `session` 标签，host 落到 active slot）本轮不扩范围，也不新增测试——Task 6 的手动复现清单第 5 条点一遍。

---

### Task 1: 命令卡片活下来

**Files:**
- Modify: `desktop/src/state/turnSlice.ts:170-230`（`runCommand`）
- Test: `desktop/tests/viewSwitch.test.ts`（复用文件顶部已有的 `scripted()` / `reset()` / `kinds()` 假 host）

**Interfaces:**
- Consumes: `useChatStore.getState().pushCommand(name, argument, message)`（已存在，`chatStore.ts:790`）。
- Produces: `runCommand(name, argument)` 的新顺序——**成功路径**的 `pushCommand` 在 `reset_transcript` 刷新块**之后**执行，且只在 `stayed === true` 时执行；**拒绝路径**（`frame.type !== 'result' || !frame.ok`）的 `pushCommand` 位置与形状不变。

- [ ] **Step 1: 写失败测试**

在 `desktop/tests/viewSwitch.test.ts` 末尾追加。先给假 host 加一个 `/compact` 分支（在 `payload.type === 'command' && payload.name === 'new'` 那个分支旁边）：

```ts
if (payload.type === 'command' && payload.name === 'compact') {
  return ok({ reset_transcript: true, message: '已压缩' }) as T
}
```

测试：

```ts
test('a reset_transcript command keeps its card after the transcript refresh', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  await useAppStore.getState().runCommand('compact', '')
  const nodes = useChatStore.getState().nodes
  const card = nodes.find((node) => node.kind === 'command')
  assert.ok(card, 'the /compact card survived the refresh')
  assert.equal(card.name, 'compact')
  assert.equal(card.message, '已压缩')
})

test('a reset_transcript card lands after the transcript it describes', async () => {
  const host = scripted({ held: [A], files: { [A]: [{ kind: 'user', id: 'a1', text: '行', timestamp: 1 }] } })
  reset(host, A)
  await useAppStore.getState().runCommand('compact', '')
  const nodes = useChatStore.getState().nodes
  assert.equal(nodes[nodes.length - 1]?.kind, 'command')
})

test('a card is dropped when the view moved while the command ran', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  const running = useAppStore.getState().runCommand('compact', '')
  useSessionStore.getState().setCurrent(B)
  await running
  assert.equal(useChatStore.getState().nodes.some((node) => node.kind === 'command'), false)
})

test('/new keeps its card too', async () => {
  const host = scripted({ held: [A], files: { [B]: [] } })
  reset(host, A)
  await useAppStore.getState().runCommand('new', '')
  assert.ok(useChatStore.getState().nodes.some((node) => node.kind === 'command'))
})
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd desktop && node --test tests/viewSwitch.test.ts`
Expected: 前两个与最后一个 FAIL（`card` 为 `undefined`）；第三个可能已 PASS（今天的 `pushCommand` 在 `stayed` 之前推，落在被 `loadSnapshot` 覆盖之前——若它已 PASS，保留它作为回归护栏）。

- [ ] **Step 3: 改 `runCommand`**

在 `desktop/src/state/turnSlice.ts` 的 `runCommand` 里：

1. 把 `const stayed = useSessionStore.getState().currentPath === viewAtSend` 从 `if (frame.reset_transcript === true) {` 块里**提到** `handleResultFrame(frame, { set, get })` 之前。
2. 删除成功路径的 `pushCommand`（`if (!name.startsWith('skill:') && frame.screen !== 'memory-manager') { useChatStore.getState().pushCommand(name, argument, message) }`），把它整块**移到** `reset_transcript` 刷新块之后。
3. 移动后的条件加上 `stayed`：`if (stayed && !name.startsWith('skill:') && frame.screen !== 'memory-manager')`。
4. 拒绝分支（`frame.type !== 'result' || !frame.ok`）**一行不动**。

`stayed` 的判断必须用刷新**之前**的 `currentPath`（它已经由 `viewAtSend` 表达）。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd desktop && node --test tests/viewSwitch.test.ts tests/errorWiring.test.ts`
Expected: 全部 PASS。`errorWiring.test.ts` 的源码正则必须仍然匹配——若它红，说明拒绝分支被改动了，回退 Step 3 的第 4 条。

- [ ] **Step 5: 提交**

```bash
git add desktop/src/state/turnSlice.ts desktop/tests/viewSwitch.test.ts
git commit -m "fix(desktop): a reset_transcript command keeps its card"
```

---

### Task 2: 三种拒绝各有准确原因

**Files:**
- Modify: `zenagent/app/compaction_chat.py`（`compact_now` 与新增 `CompactionRefused`）
- Modify: `zenagent/app/commands.py:267-280`（`_compact`）
- Modify: `zenagent/i18n/zh.py`、`zenagent/i18n/en.py`（新增 `cmdmsg.compact_streaming`）
- Test: `tests/test_app_commands.py`

**Interfaces:**
- Produces:
  - `zenagent.app.compaction_chat.CompactionRefused(Exception)`——`__init__(self, message: str)`，`str(exc)` 就是已本地化的原因。
  - `compact_now(chat, *, force: bool = False) -> str | None` 的新契约：`force=False` 时三种拒绝**抛** `CompactionRefused`；`force=True` 时三种拒绝仍然**返回 `None`**。
  - `zenagent.app.commands._compact` 捕获 `CompactionRefused` 并返回 `CommandResult(message=str(exc))`（**不带** `reset_transcript`，卡片因此留得住）。
- Consumes: `zenagent.i18n.t`（`compaction_chat.py` 已导入）。

- [ ] **Step 1: 写失败测试**

在 `tests/test_app_commands.py` 末尾追加（用文件已有的 `services` fixture）：

```python
async def test_compact_refuses_with_the_busy_reason_while_a_turn_runs(services):
    from zenagent.app.commands import build_default_commands

    services.chat._running = True
    result = await build_default_commands(services).dispatch("compact", "")
    assert result.message == t("cmdmsg.compact_busy")
    assert result.reset_transcript is False


async def test_compact_refuses_with_the_streaming_reason(services, monkeypatch):
    from zenagent.app.commands import build_default_commands

    monkeypatch.setattr(services.runtime.agent, "_run", object())
    result = await build_default_commands(services).dispatch("compact", "")
    assert result.message == t("cmdmsg.compact_streaming")
    assert result.reset_transcript is False


async def test_compact_refuses_with_the_empty_reason_on_a_fresh_session(services):
    from zenagent.app.commands import build_default_commands

    services.runtime.agent.replace_messages([])
    result = await build_default_commands(services).dispatch("compact", "")
    assert result.message == t("cmdmsg.nothing_to_compact")
    assert result.reset_transcript is False


async def test_the_automatic_path_still_answers_none_instead_of_raising(services):
    services.runtime.agent.replace_messages([])
    assert await services.chat.compact_now(force=True) is None
```

（文件顶部若无 `from zenagent.i18n import t` 就补上。）

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest tests/test_app_commands.py -k compact -v`
Expected: 前三个 FAIL——今天三种拒绝都返回 `t("cmdmsg.nothing_to_compact")` 且 `reset_transcript is True`；第四个可能已 PASS，保留作护栏。

- [ ] **Step 3: 加 `CompactionRefused` 并改 `compact_now`**

`zenagent/app/compaction_chat.py`：

1. 模块级新增：

```python
class CompactionRefused(Exception):
    """A manual ``/compact`` that did not run; the message is already
    localized, so every caller shows the same reason."""
```

2. `compact_now` 的三个早退改成"自动路径静默、手动路径说明原因"。拒绝条件与 `commands.py` 的守卫**对齐**——用 `chat.busy or chat._running`（`busy` 覆盖 `_task`/`_compacting`，`_running` 补上守卫今天漏掉的那一半）：

```python
if not force and (chat.busy or chat._running):
    raise CompactionRefused(t("cmdmsg.compact_busy"))
if runtime.agent.is_streaming:
    if force:
        return None
    raise CompactionRefused(t("cmdmsg.compact_streaming"))
if not runtime.agent.messages:
    if force:
        return None
    raise CompactionRefused(t("cmdmsg.nothing_to_compact"))
```

- [ ] **Step 4: 改 `_compact`**

`zenagent/app/commands.py:267-280`：

1. 删掉 `if services.chat.busy and not services.chat.compacting: return CommandResult(message=t("cmdmsg.compact_busy"))`——判断已经收进 `compact_now` 一处。
2. 加 `from zenagent.app.compaction_chat import CompactionRefused`（模块级；`compaction_chat` 不 import `commands`，无环）。
3. `try` 块加一个 `except CompactionRefused as exc: return CommandResult(message=str(exc))`，放在 `except (ValueError, RuntimeError)` **之前**。
4. 最后一条 `return CommandResult(message=message or t("cmdmsg.nothing_to_compact"), reset_transcript=True)` 保持不变（`compact_now` 的返回类型仍是 `str | None`，mypy 需要这个兜底）。

- [ ] **Step 5: 加 i18n key**

`zenagent/i18n/zh.py` 与 `zenagent/i18n/en.py` 各加一条，位置紧邻已有的 `cmdmsg.compact_busy`：

- zh：`"cmdmsg.compact_streaming": "agent 正在输出时不能压缩"`
- en：`"cmdmsg.compact_streaming": "cannot compact while the agent is streaming"`

- [ ] **Step 6: 跑测试确认通过**

Run: `uv run pytest tests/test_app_commands.py tests/test_compact.py tests/test_tui_compact.py tests/test_repl_commands.py -q`
Expected: 全部 PASS。`tests/test_tui_compact.py` / `tests/test_repl_commands.py` 若因文案变化红，按新契约改断言，不要回退实现。

- [ ] **Step 7: 提交**

```bash
git add zenagent/app/compaction_chat.py zenagent/app/commands.py zenagent/i18n/zh.py zenagent/i18n/en.py tests/test_app_commands.py
git commit -m "fix(compact): each refusal says why it refused"
```

---

### Task 3: `session op=compact` 保持线上答案

**Files:**
- Modify: `zenagent/cli/rpc/ops_session.py:678-684`（`_session_op` 的 compact 分支）+ 文件级新增一个模块级协程
- Test: `tests/test_rpc_v2.py`

**Interfaces:**
- Consumes: Task 2 的 `zenagent.app.compaction_chat.CompactionRefused`。
- Produces: 模块级 `async def _compact_session(ops, request_id) -> dict`；`_session_op` 里 `if op == "compact": return await _compact_session(self, request_id)`。线上答案不变：成功 `{"compacted": True, "path": ...}`，拒绝 `{"compacted": False}`。

- [ ] **Step 1: 写失败测试**

在 `tests/test_rpc_v2.py` 里加一个用例，沿用该文件已有的 `RpcServer` 搭建方式（`runtime_factory` + `ChatController` + `AppServices` + `queue` / `frames`）：

```python
async def test_a_refused_session_compact_answers_false_instead_of_failing(runtime_factory):
    from zenagent.app.compaction_chat import CompactionRefused

    # ... build runtime / chat / server as the file's other cases do ...

    async def refuse(*args, **kwargs):
        raise CompactionRefused("cannot compact while the agent is working")

    monkeypatch.setattr(chat, "compact_now", refuse)
    await queue.put(json.dumps({"type": "session", "op": "compact", "id": "c"}))
    answered = await wait_for(frames, "c", timeout=2.0)
    assert answered["type"] == "result"
    assert answered["ok"] is True
    assert answered["compacted"] is False
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest tests/test_rpc_v2.py -k compact -v`
Expected: FAIL——`CompactionRefused` 落进 `_session_op` 的 `except Exception`，发出 `failure_frame`（`code="session_failed"`）。

- [ ] **Step 3: 抽出模块级协程**

`zenagent/cli/rpc/ops_session.py`：

1. 文件顶部 `from zenagent.app.compaction_chat import CompactionRefused`。
2. 新增模块级协程（放在 `disk_transcript` 旁边，与 `dispatch_session_snapshot` 同一风格）：

```python
async def _compact_session(ops, request_id) -> dict:
    """``session op=compact``: a refusal is an answer, not a failure.

    ``compact_now`` raises ``CompactionRefused`` for a manual refusal since
    the reason became user-visible; this op keeps its historical wire answer
    (``compacted: false``) so an older client sees no change.
    """
    if ops.chat is None:
        raise Refusal("compaction needs a runtime")
    try:
        notice = await ops.chat.compact_now()
    except CompactionRefused:
        return {"compacted": False}
    if notice is None:
        return {"compacted": False}
    return {"compacted": True, "path": str(ops.runtime.session.path)}
```

3. `_session_op` 里把原来 7 行的 compact 分支换成 `if op == "compact": return await _compact_session(self, request_id)`——`_session_op` 因此**变短**，预算（cx 73 / lines 175）不会红。

- [ ] **Step 4: 跑测试确认通过**

Run: `uv run pytest tests/test_rpc_v2.py tests/test_rpc_session_routing.py -q && python3 scripts/check_shape.py`
Expected: 全部 PASS，`check_shape.py` 无输出（exit 0）。

- [ ] **Step 5: 提交**

```bash
git add zenagent/cli/rpc/ops_session.py tests/test_rpc_v2.py
git commit -m "fix(rpc): a refused session compact stays an answer"
```

---

### Task 4: `status.compacting` 上线

**Files:**
- Modify: `zenagent/app/views.py:268-330`（`RunStatus`）
- Modify: `zenagent/app/chat.py:185-215`（`status` 属性里的 `RunStatus(...)` 构造）
- Modify: `zenagent/cli/rpc/server.py:622-660`（`_status_result`）
- Modify: `zenagent/cli/rpc/protocol/_chat.py:454-486`（`status` OpSpec）
- Regenerate: `desktop/src/rpc/wire.gen.ts`
- Test: `tests/test_rpc_compact_concurrency.py`

**Interfaces:**
- Produces:
  - `zenagent.app.views.RunStatus.compacting: bool = False`
  - `status` 线上多一个 **optional** 字段 `compacting`（BOOL）
  - `desktop/src/rpc/wire.gen.ts` 的 `StatusResult` 因此带上 `compacting?: boolean`
- Consumes: `ChatController.compacting`（`chat.py:607` 已存在的公开 property，**不新增**）。

- [ ] **Step 1: 写失败测试**

在 `tests/test_rpc_compact_concurrency.py` 的 `test_status_is_answered_while_a_compaction_streams` 里，紧跟现有的 `assert status["running"] is True` 加一行：

```python
assert status["compacting"] is True
```

再在 `test_cancel_stops_a_compaction_and_writes_nothing` 里，`cancel` 收到 `cancelled: true` 之后、发 `{"type": "cancel"}` 之前的位置加：

```python
await queue.put(json.dumps({"type": "status", "id": "s2"}))
settled = await wait_for(frames, "s2", timeout=1.0)
assert settled["compacting"] is False
```

（`wait_for` 与 `frames` 是该文件已有的 helper。）

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest tests/test_rpc_compact_concurrency.py -v`
Expected: FAIL——`KeyError: 'compacting'`。

- [ ] **Step 3: 加字段**

1. `zenagent/app/views.py` 的 `RunStatus`，在 `running: bool` 之后加：

```python
    #: True while a compaction (manual or automatic) owns the agent; the
    #: frontend tells it apart from a running turn.
    compacting: bool = False
```

2. `zenagent/app/chat.py` 的 `status` 属性，在 `RunStatus(...)` 构造里 `running=self._running or self._compacting,` 之后加 `compacting=self._compacting,`。（`ChatController` 的公开方法数不变。）
3. `zenagent/cli/rpc/server.py` 的 `_status_result`，在 `payload["busy"] = self.chat.busy` 之后加 `payload["compacting"] = self.chat.compacting`。（**不要**动 `_handle_line`。）
4. `zenagent/cli/rpc/protocol/_chat.py` 的 `"status"` OpSpec，在 `"busy": Field(BOOL, optional=True),` 之后加 `"compacting": Field(BOOL, optional=True),`。

- [ ] **Step 4: 重新生成 wire 类型**

Run: `uv run python scripts/gen_rpc_ts.py`
Expected: `desktop/src/rpc/wire.gen.ts` 被改写，`StatusResult` 多出 `compacting?: boolean`。

- [ ] **Step 5: 跑测试确认通过**

Run: `uv run pytest tests/test_rpc_compact_concurrency.py tests/test_rpc_protocol.py tests/test_rpc_contract.py -q && uv run python scripts/gen_rpc_ts.py --check && python3 scripts/check_shape.py`
Expected: 全部 PASS；`--check` 报 fresh；`check_shape.py` exit 0。

- [ ] **Step 6: 提交**

```bash
git add zenagent/app/views.py zenagent/app/chat.py zenagent/cli/rpc/server.py zenagent/cli/rpc/protocol/_chat.py desktop/src/rpc/wire.gen.ts tests/test_rpc_compact_concurrency.py
git commit -m "feat(rpc): status says when a compaction owns the agent"
```

---

### Task 5: 桌面显示"正在压缩上下文"

**Files:**
- Modify: `desktop/src/ui/composer/InputBar.tsx`（`busy` / `placeholder` / `primary` 三处）
- Modify: `desktop/src/i18n/messages.ts`（zh 与 en 两个 catalog 各加一条）
- Test: `desktop/tests/i18nKeys.test.ts`（已有，护栏）+ 新增 `desktop/tests/compactingComposer.test.ts`

**Interfaces:**
- Consumes: Task 4 的 `StatusResult.compacting?: boolean`（经 `useStatusStore`）。
- Produces: `InputBar` 在 `status?.compacting === true` 时：占位符换成 `composer.placeholder.compacting`，主按钮按 busy 处理（`stop` / `steer`），Esc 可取消。

- [ ] **Step 1: 写失败测试**

新建 `desktop/tests/compactingComposer.test.ts`，照 `desktop/tests/errorWiring.test.ts` 的源码扫描风格（`readFileSync` + 正则断言）：

```ts
/** A compaction is not a turn: the composer must say so instead of showing
 * the ordinary "running" line, and it must stay cancellable. */

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const here = dirname(fileURLToPath(import.meta.url))
const read = (rel: string) => readFileSync(join(here, '..', 'src', rel), 'utf8')

test('the composer reads status.compacting', () => {
  const bar = read('ui/composer/InputBar.tsx')
  assert.match(bar, /status\?\.compacting === true/)
})

test('a compaction gets its own placeholder, not the running one', () => {
  const bar = read('ui/composer/InputBar.tsx')
  assert.match(bar, /composer\.placeholder\.compacting/)
})

test('a compaction counts as busy, so Esc still cancels it', () => {
  const bar = read('ui/composer/InputBar.tsx')
  assert.match(bar, /compacting/)
  // The busy flag must be derived from the compaction too, not only from
  // the store: the stop affordance and Esc both hang off it.
  assert.match(bar, /const busy = [^;]*compacting/)
})
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd desktop && node --test tests/compactingComposer.test.ts`
Expected: 三个用例全 FAIL。

- [ ] **Step 3: 改 `InputBar`**

`desktop/src/ui/composer/InputBar.tsx`：

1. 在 `const status = useStatusStore((state) => state.status)` 之后加 `const compacting = status?.compacting === true`。
2. 把 `const busy = useAppStore((state) => state.busy)` 改成 `const appBusy = useAppStore((state) => state.busy)`，并在 `compacting` 定义之后加 `const busy = appBusy || compacting`（`busy` 的下游——`doSubmit` 的 steer 分支、`primary` 按钮、`placeholder`、Esc——全部不动）。
3. `placeholder` 改成：`compacting ? t('composer.placeholder.compacting') : busy ? t('composer.placeholder.busy') : mode === 'plan' ? t('composer.placeholder.plan') : t('composer.placeholder')`。

- [ ] **Step 4: 加 i18n key**

`desktop/src/i18n/messages.ts`，zh 与 en 两个 catalog 各加一条（紧邻 `composer.placeholder.busy`）：

- zh：`'composer.placeholder.compacting': '正在压缩上下文… Esc 中断'`
- en：`'composer.placeholder.compacting': 'Compacting context… Esc to stop'`

- [ ] **Step 5: 跑测试确认通过**

Run: `cd desktop && node --test tests/compactingComposer.test.ts tests/i18nKeys.test.ts && pnpm lint && pnpm build`
Expected: 全部 PASS；`tsc --noEmit` 干净（`status.compacting` 来自重新生成的 `wire.gen.ts`）。

- [ ] **Step 6: 提交**

```bash
git add desktop/src/ui/composer/InputBar.tsx desktop/src/i18n/messages.ts desktop/tests/compactingComposer.test.ts
git commit -m "feat(desktop): the composer says when a compaction is running"
```

---

### Task 6: 全量闸门与手动复现

**Files:** 无代码改动（只允许修前面 Task 留下的红）。

**Interfaces:**
- Consumes: Task 1–5 的全部提交。
- Produces: 一条绿的分支 + 一份复现结论。

- [ ] **Step 1: 跑后端闸门**

Run: `scripts/check.sh`
Expected: ruff / mypy / `check_shape.py` / `gen_rpc_ts.py --check` / `check_worktrees.py` / pytest 全绿。

- [ ] **Step 2: 跑桌面闸门**

Run: `cd desktop && pnpm test && pnpm lint && pnpm build`
Expected: 全绿。

- [ ] **Step 3: 手动复现（必须真的做一遍）**

在 worktree 里起桌面端，在一个**有真实对话**的 session 上依次确认：

1. 敲 `/compact` → 输入框清空，composer 占位符变成"正在压缩上下文… Esc 中断"；
2. 跑完后对话栏底部出现 `/compact` 命令卡片，带后端返回的文案；
3. 若后端拒绝，卡片上写的是**具体原因**（正忙 / 流式中 / 没有可压缩的内容），不是笼统的一句；
4. 压缩期间切到另一个 session 再切回来 —— 卡片不会出现在另一个会话里；
5. 压缩期间按 Esc → 取消，session 文件里**不**出现 `compaction` 记录；
6. 打开 `~/.zenagent/usage/*.jsonl`，确认多了一条 `"source": "compact"`。

- [ ] **Step 4: 回报**

把第 3 步观察到的**真实拒绝原因**（或成功）写进回报。如果真实原因不在 Task 2 覆盖的三种之内，**不要猜着修**——停下报告，另开一轮。

- [ ] **Step 5: 提交（仅当闸门或复现暴露了需要修的东西）**

```bash
git add -A
git commit -m "fix(compact): <what the reproduction turned up>"
```

不推、不合并——等用户明确要求。
