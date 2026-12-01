# Python 类型面（py.typed）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让下游 `import zenagent` 时拿到**为真**的类型提示——发布 `py.typed`，把 7 个 SDK 门面模块移出 mypy 棘轮并修复由此暴露的 27 个类型错误，由现有 gate 永久守护。

**Architecture:** py.typed 只是"承诺有类型"；真实收益取决于注解真假。这条路径用仓库现成的 mypy 棘轮做机制：把这些模块从 `ignore_errors` 白名单删除，用现有 gate（非 strict：`python_version=3.11`、`ignore_missing_imports=true`）检查并修复，直到全绿。不引入 `.pyi`、不生成文档、不动 RPC/扩展协议。

**Tech Stack:** Python 3.11 typing、mypy（非 strict + 棘轮 override）、uv build backend、pytest。

**Spec:** [docs/superpowers/specs/2026-12-01-py-typed-sdk-surface-design.md](../specs/2026-12-01-py-typed-sdk-surface-design.md)

## Global Constraints

- 最终 `uv run mypy zenagent` 必须全绿（Task 8 删掉棘轮条目后）。
- 每个修复任务用这条**代理命令**验证该文件（模拟"该模块不在棘轮里"时 gate 的视角）：
  `uv run mypy --config-file=/dev/null --python-version 3.11 --ignore-missing-imports <file>`
- **禁止**用任何形式"消错"：不加 `# type: ignore`、不把类型放宽成 `Any`、不把模块重新加回棘轮、不新增 `ignore_errors`。修的是注解的真实性。
- 不新建 `.pyi`；不做文档生成运行；`docs/architecture.md:68`、`docs/guide/rpc-sdk.md:24` 的过期 `PROTOCOL_VERSION=3` 本次不动。
- 保持每步提交后全局 `uv run mypy zenagent` 仍绿（前 7 个任务靠棘轮暂时屏蔽，Task 8 一次性翻闸）。

## Review Focus

这些是类型修复**最可能**咬到使用者的地方，各自在拥有该代码的任务里加测试钉住：

1. **修注解时误改运行时行为**——消息解析过滤内容块（Task 2）、`ChatController.transcript` 由 `list[ToolCallView]` 变为 `list[TranscriptView]`（Task 6）等，可能让依赖旧行为的调用方出问题。
2. **`gate` 放宽成联合类型后，某消费点只认 `PermissionGate`**——必须在消费点诚实地 `isinstance` 收窄，不能反向放宽（Task 7）。
3. **`py.typed` 在磁盘上但没进 wheel**——下游照样拿不到类型（Task 1、Task 8）。
4. **`settle_tool_status` 返回了 `status` 五值 Literal 之外的值**——下游穷尽分支会崩（Task 5）。
5. **`job_views` 的 `_JobLike` Protocol 与真实 `Job` 条目结构不符**——调用点冒新错（Task 5）。

---

### Task 1: 发布 `py.typed`

**Files:**
- Create: `zenagent/py.typed`（空文件）
- Test: `tests/test_typing_marker.py`
- Modify: `pyproject.toml`（仅当 wheel 未自动包含时）

**Interfaces:**
- Produces: 磁盘与 wheel 中的 `zenagent/py.typed` 标记。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_typing_marker.py
from pathlib import Path
import zenagent

def test_py_typed_marker_present():
    marker = Path(zenagent.__file__).parent / "py.typed"
    assert marker.is_file()
```

- [ ] **Step 2: 运行看它失败**

Run: `uv run pytest tests/test_typing_marker.py -q`
Expected: FAIL（标记不存在）

- [ ] **Step 3: 创建空标记文件 `zenagent/py.typed`**

（内容为空即可。）

- [ ] **Step 4: 运行看它通过**

Run: `uv run pytest tests/test_typing_marker.py -q`
Expected: PASS

- [ ] **Step 5: 确认进 wheel**

Run: `uv build --wheel && python -c "import glob,zipfile; w=sorted(glob.glob('dist/*.whl'))[-1]; print('zenagent/py.typed' in zipfile.ZipFile(w).namelist())"`
Expected: `True`。若为 `False`，在 `pyproject.toml` 的 uv build backend 配置里把 `py.typed` 加入打包包含项，再重跑至 `True`。

- [ ] **Step 6: 提交**

```bash
git add zenagent/py.typed tests/test_typing_marker.py pyproject.toml
git commit -m "feat(typing): ship py.typed so downstream gets real hints"
```

---

### Task 2: `types.py` 消息内容按角色过滤（343/360）

**Files:**
- Modify: `zenagent/types.py`（`_from_json` 里 `role == "assistant"` 与 `role == "toolResult"` 两处构造）
- Test: `tests/test_types.py`（或现有消息解析测试文件）

**Interfaces:**
- Consumes: `_blocks_from_json` 返回宽联合 `list[TextContent | ThinkingContent | ImageContent | ToolCall]`。
- Produces: 构造 `AssistantMessage` / `ToolResultMessage` 时，content 收窄到各自允许的块类型。

- [ ] **Step 1: 写失败测试**

```python
def test_assistant_message_keeps_text_and_thinking_only():
    from zenagent.types import _from_json  # 或对应公开构造函数
    msg = _from_json({
        "role": "assistant",
        "content": [{"type": "text", "text": "hi"}, {"type": "thinking", "text": "hmm"}],
        "provider": "x", "model": "m", "usage": {}, "stop_reason": "stop", "timestamp": 0,
    })
    kinds = {type(b).__name__ for b in msg.content}
    assert "TextContent" in kinds and "ThinkingContent" in kinds
    assert "ImageContent" not in kinds
```

（若 `_from_json` 非公开，用其真实入口名；断言不变。）

- [ ] **Step 2: 运行看它失败（类型层面）**

Run: `uv run mypy --config-file=/dev/null --python-version 3.11 --ignore-missing-imports zenagent/types.py`
Expected: 仍报 `types.py:343` / `types.py:360` 的 `arg-type`（红）

- [ ] **Step 3: 在两个构造点按角色过滤**

在 `role == "assistant"` 分支构造前：

```python
allowed = (TextContent, ThinkingContent, ToolCall)
blocks = [b for b in _blocks_from_json(_require(d, "content", "assistant message"), "assistant message content") if isinstance(b, allowed)]
```

在 `role == "toolResult"` 分支构造前：

```python
allowed = (TextContent, ImageContent)
blocks = [b for b in _blocks_from_json(_require(d, "content", "toolResult message"), "toolResult message content") if isinstance(b, allowed)]
```

把构造里的 `content=_blocks_from_json(...)` 换成 `content=blocks`。

- [ ] **Step 4: 验证类型与测试**

Run: `uv run mypy --config-file=/dev/null --python-version 3.11 --ignore-missing-imports zenagent/types.py`
Expected: `Success`
Run: `uv run pytest tests/ -k "type or json or message" -q`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add zenagent/types.py tests/
git commit -m "fix(types): role-filter message content blocks to honest unions"
```

---

### Task 3: `compact.py` 空消息列表注解（273）

**Files:**
- Modify: `zenagent/app/compact.py`（`safe_stream(fn, agent.model, request, [], options)` 调用处）

**Interfaces:**
- Produces: `safe_stream` 收到的第 4 参是精确的 `list[Message]`（空）。

- [ ] **Step 1: 确认红灯**

Run: `uv run mypy --config-file=/dev/null --python-version 3.11 --ignore-missing-imports zenagent/app/compact.py`
Expected: `compact.py:273` `arg-type`（`list[object]` vs 消息联合）

- [ ] **Step 2: 提取带注解的空列表**

把 `safe_stream(fn, agent.model, request, [], options)` 的第 4 参换成预先声明的变量：

```python
no_messages: list[Message] = []
async for event in safe_stream(fn, agent.model, request, no_messages, options):
```

（确保 `Message` 已 import；若没有，加 `from zenagent.types import Message`。）

- [ ] **Step 3: 验证**

Run: `uv run mypy --config-file=/dev/null --python-version 3.11 --ignore-missing-imports zenagent/app/compact.py`
Expected: `Success`
Run: `uv run pytest tests/ -k compact -q`
Expected: PASS

- [ ] **Step 4: 提交**

```bash
git add zenagent/app/compact.py
git commit -m "fix(compact): annotate empty summarizer message list"
```

---

### Task 4: `commands.py` memory `rm` 的 store 空收窄（572）

**Files:**
- Modify: `zenagent/app/commands.py`（`_memory` 的 `head == "rm"` 分支）

**Interfaces:**
- Consumes: `store = services.runtime.memory_store`（`MemoryStore | None`）。

- [ ] **Step 1: 确认红灯**

Run: `uv run mypy --config-file=/dev/null --python-version 3.11 --ignore-missing-imports zenagent/app/commands.py`
Expected: `commands.py:572` `union-attr`

- [ ] **Step 2: 在 `store.delete_entry(...)` 前加收窄**

在 `rm` 分支 `entry is None` 早退之后、`store.delete_entry(...)` 之前加：

```python
# store 为 None 时上面 read_entry 已返回 None、已早退，这里必然非空
assert store is not None
```

- [ ] **Step 3: 验证**

Run: `uv run mypy --config-file=/dev/null --python-version 3.11 --ignore-missing-imports zenagent/app/commands.py`
Expected: `Success`
Run: `uv run pytest tests/ -k "command or memory" -q`
Expected: PASS

- [ ] **Step 4: 提交**

```bash
git add zenagent/app/commands.py
git commit -m "fix(commands): narrow memory store before delete on /memory rm"
```

---

### Task 5: `views.py` 13 处（主导任务）

**Files:**
- Modify: `zenagent/app/views.py`
- Test: `tests/` 中现有 views/jobs 测试 + 新增两条

**Interfaces:**
- Produces: 模块级 `ToolCallStatus = Literal["running","ok","error","interrupted","timed_out"]`；`settle_tool_status(...) -> Literal["ok","error","timed_out","interrupted"]`；`_JobLike(Protocol)`。

- [ ] **Step 1: 写失败测试**

```python
def test_settle_tool_status_values():
    from zenagent.app.views import settle_tool_status
    assert settle_tool_status(True, None) == "error"
    assert settle_tool_status(False, {"timed_out": True}) == "timed_out"
    assert settle_tool_status(False, {"aborted": True}) == "interrupted"
    assert settle_tool_status(False, {"exit_code": -9}) == "interrupted"
    assert settle_tool_status(False, {"exit_code": 0}) == "ok"

def test_job_views_maps_job_like():
    from types import SimpleNamespace
    from zenagent.app.views import job_views
    job = SimpleNamespace(id="j1", command="ls", status="running",
                          started_at=1.0, duration_ms=None, exit_code=None)
    out = job_views([job])
    assert out[0].id == "j1" and out[0].status == "running"
```

- [ ] **Step 2: 确认红灯**

Run: `uv run mypy --config-file=/dev/null --python-version 3.11 --ignore-missing-imports zenagent/app/views.py`
Expected: 13 errors（382、393、468、475、490–495、643、648、652）

- [ ] **Step 3: 加 `ToolCallStatus` 别名，并统一 status 与其返回**

- 在 `class ToolCallView` 之前加：
  ```python
  ToolCallStatus = Literal["running", "ok", "error", "interrupted", "timed_out"]
  ```
- 把 `ToolCallView.status: Literal[...] = "running"` 改为 `status: ToolCallStatus = "running"`。
- `settle_tool_status` 返回类型改为 `-> Literal["ok", "error", "timed_out", "interrupted"]`（修 393/475/652）。

- [ ] **Step 4: 修 `_apply_tool_records` 的 dict.get（382）**

```python
call_id = record.get("call_id")
if not isinstance(call_id, str):
    continue
card = cards.get(call_id)
if card is None:
    continue
```

- [ ] **Step 5: 修变量名复用导致的 Optional 赋值（468 / 643 / 648）**

- `ToolResultMessage` 分支：把重复使用的 `card` 改成独立名 `result_card`（`result_card = cards.get(...)` … 后续 `result_card.*`）。
- `TranscriptBuilder` 的 `tool_execution_update` 分支用 `pending`、`tool_execution_end` 分支用 `finished` 作为独立局部名（避免与 `tool_execution_start` 分支已绑定的 `card` 冲突）。

- [ ] **Step 6: `job_views` 用 Protocol 替掉 `Iterable[object]`（490–495）**

在 `job_views` 之前加（确保 import `Protocol`，view 文件顶部来自 `typing`）：

```python
class _JobLike(Protocol):
    id: str
    command: str
    status: JobStatusView
    started_at: float
    duration_ms: int | None
    exit_code: int | None

def job_views(jobs: Iterable[_JobLike]) -> list[JobView]: ...
```

（`JobStatusView` 已在本文件定义；`Job` 的 `status` 值域与之相同，结构匹配。）

- [ ] **Step 7: 验证**

Run: `uv run mypy --config-file=/dev/null --python-version 3.11 --ignore-missing-imports zenagent/app/views.py`
Expected: `Success`
Run: `uv run pytest tests/ -k "views or jobs" -q`
Expected: PASS

- [ ] **Step 8: 提交**

```bash
git add zenagent/app/views.py tests/
git commit -m "fix(views): honest tool status literal, name reuse, job protocol"
```

---

### Task 6: `chat.py` transcript 真类型 + `.text`（119/133/134/625）

**Files:**
- Modify: `zenagent/app/chat.py`
- Test: 现有 chat 测试 + 新增一条

**Interfaces:**
- Consumes: `zenagent.app.views.TranscriptView = MessageView | ToolCallView | DividerView`。
- Produces: `ChatController.transcript -> list[TranscriptView]`。

- [ ] **Step 1: 写失败测试（钉住 `.text` 修复）**

```python
def test_last_assistant_text_reads_message_view(controller_with_assistant):
    # 构造一个 transcript 含 assistant MessageView(text="plan!"),
    assert controller_with_assistant.last_assistant_text() == "plan!"
```

（用现有测试夹具构造 controller；断言 assistant 散文被正确返回，而不是因类型错而漏读。）

- [ ] **Step 2: 确认红灯**

Run: `uv run mypy --config-file=/dev/null --python-version 3.11 --ignore-missing-imports zenagent/app/chat.py`
Expected: 4 errors（119、133、134、625）

- [ ] **Step 3: transcript 返回真类型**

- 在 `from zenagent.app.views import (...)` 里加入 `TranscriptView`。
- `def transcript(self) -> list[ToolCallView]:` 改为 `-> list[TranscriptView]:`（body 不变：`return list(self._builder.views)`）。

- [ ] **Step 4: `last_assistant_text` 用 isinstance 收窄**

```python
for view in reversed(self.transcript):
    if isinstance(view, MessageView) and view.kind == "assistant" and view.text.strip():
        return view.text.strip()
return ""
```

- [ ] **Step 5: `session.path` 收窄（625）**

在 `else:` 分支（`divider_at` 非空分支）里、`Session(session.path)` 之前加：

```python
assert session is not None  # divider_at 来自 session，走到这里 session 必在
```

- [ ] **Step 6: 验证**

Run: `uv run mypy --config-file=/dev/null --python-version 3.11 --ignore-missing-imports zenagent/app/chat.py`
Expected: `Success`。若 `transcript` 类型修正让**其它文件**报新错（下游把它当 `ToolCallView` 用），在那些消费点用 `isinstance`/精确注解诚实收窄，**不要**回退 `transcript` 的类型。
Run: `uv run pytest tests/ -k "chat or transcript" -q`
Expected: PASS

- [ ] **Step 7: 提交**

```bash
git add zenagent/app/chat.py tests/
git commit -m "fix(chat): transcript returns honest view union; read assistant text safely"
```

---

### Task 7: `runtime.py`/`bootstrap.py` 属性与签名（176/214/241/296/363/449）

**Files:**
- Modify: `zenagent/app/runtime.py`
- Modify: `zenagent/app/bootstrap.py`
- Test: 现有 runtime/bootstrap 测试

**Interfaces:**
- Consumes: `PermissionGate`、`PermissionBroker`（`zenagent.app.permissions`）；`SnapshotJournal`、`TaskTool`、`stream_fn_for`。
- Produces: `Runtime.journal: SnapshotJournal | None`、`Runtime.task_tool: TaskTool | None`、`Runtime.extension_files: list[str | Path]`、`Runtime.gate: PermissionGate | PermissionBroker | None`。

- [ ] **Step 1: 确认红灯**

Run: `uv run mypy --config-file=/dev/null --python-version 3.11 --ignore-missing-imports zenagent/app/bootstrap.py`
Expected: 6 errors（176、214、241、296、363、449）

- [ ] **Step 2: 在 `runtime.py` 给属性加真类型**

- `self.extension_files: list[str] = []` → `list[str | Path]`（确保 `Path` 已 import）。
- `self.gate: PermissionGate | None = None` → `PermissionGate | PermissionBroker | None`（把 `PermissionBroker` 加入 `from zenagent.app.permissions import ...`）。
- `self.journal = None` → `self.journal: SnapshotJournal | None = None`
- `self.task_tool = None` → `self.task_tool: TaskTool | None = None`
  对 `SnapshotJournal`/`TaskTool` 用 `if TYPE_CHECKING:` 导入以避免循环（参照文件里既有的 TYPE_CHECKING 写法）。

- [ ] **Step 3: 在 `runtime.py` 放宽 `bootstrap` 的 `gate` 参数**

`gate: PermissionGate | None = None` → `gate: PermissionGate | PermissionBroker | None = None`（`Runtime.bootstrap` 签名内）。

- [ ] **Step 4: 在 `bootstrap.py` 修 `assemble`**

- `assemble` 的 `gate` 参数：`PermissionGate | None` → `PermissionGate | PermissionBroker | None`（并 import `PermissionBroker`）。
- `assemble` 末尾 `return runtime` → `return`（函数声明 `-> None`，就地 mutate runtime；`Runtime.bootstrap` 自己 `return runtime`）。
- `ModelVerifier(stream_fn=agent.stream_fn, ...)` 的 `stream_fn=` 改为 `stream_fn or agent.stream_fn or stream_fn_for(agent.model)`（沿用 `compact.py:269` 的既有回落惯例；确保 `stream_fn_for` 已 import，来自 `zenagent.providers.registry`）。

- [ ] **Step 5: 验证**

Run: `uv run mypy --config-file=/dev/null --python-version 3.11 --ignore-missing-imports zenagent/app/runtime.py zenagent/app/bootstrap.py`
Expected: `Success`。`gate` 放宽若让某消费点报错，在该点用 `isinstance(..., PermissionGate)` 诚实收窄，**不要**再放宽。
Run: `uv run pytest tests/ -k "runtime or bootstrap" -q`
Expected: PASS

- [ ] **Step 6: 提交**

```bash
git add zenagent/app/runtime.py zenagent/app/bootstrap.py
git commit -m "fix(app): honest attr types; gate accepts broker; assemble returns None"
```

---

### Task 8: 翻闸——移除棘轮条目并全量验证

**Files:**
- Modify: `pyproject.toml`（`[[tool.mypy.overrides]]` 的 `module = [...]`）

- [ ] **Step 1: 删除 7 个 SDK 模块的 override 条目**

从列表删除：`zenagent.app.bootstrap`、`zenagent.app.chat`、`zenagent.app.commands`、`zenagent.app.compact`、`zenagent.app.runtime`、`zenagent.app.views`、`zenagent.types`。（保留其余 60 个；同文件的"Do NOT add modules"注释保留。）

- [ ] **Step 2: 全量类型 gate**

Run: `uv run mypy zenagent`
Expected: `Success: no issues found`（若报错，回到所属任务诚实修复；**不得**加回条目或加 ignore）

- [ ] **Step 3: 全量测试**

Run: `uv run pytest -q`
Expected: PASS

- [ ] **Step 4: 复核 wheel 与无"消错"残留**

Run: `uv build --wheel && python -c "import glob,zipfile; w=sorted(glob.glob('dist/*.whl'))[-1]; print('zenagent/py.typed' in zipfile.ZipFile(w).namelist())"`
Expected: `True`
Run: `grep -rn "# type: ignore" zenagent/app/views.py zenagent/app/chat.py zenagent/app/bootstrap.py zenagent/app/runtime.py zenagent/app/compact.py zenagent/app/commands.py zenagent/types.py || echo "no ignores"`
Expected: `no ignores`（若命中，说明在用 ignore 消错——改为真实修复）

- [ ] **Step 5: 提交**

```bash
git add pyproject.toml
git commit -m "chore(typing): drop the 7 SDK modules from the mypy ratchet"
```
