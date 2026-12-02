# 嵌入式宿主公开面补齐 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让"不是 coding agent 的宿主"只用公开面跑起 `Runtime` + `ChatController`：自己的系统提示、自己钉住的会话文件、关掉 coding-agent 的后台脚手架。

**Architecture:** 新逻辑集中在新的 `zenagent/app/embedding.py`（`build_prompt`、`attach_session`），`runtime.py` 只加 `RuntimeOptions` 字段与一个转发钩子，`bootstrap.py` 负责装配分流。这样既避开 `runtime.py` 的 863 行 allowlist 上限（现在 853，且要求只减不增），又让"宿主语义"集中在一处。

**Tech Stack:** Python 3.11 / pytest / mypy（棘轮）/ ruff；仓库 gate 是 `scripts/check.sh`。

**Spec:** `docs/superpowers/specs/2026-12-02-embedding-host-sdk-impl-design.md`

## Global Constraints

- `zenagent/app/runtime.py` 在 `docs/architecture/allowlist.json` 里记 863 行，**只能缩不能涨过 863**。每个改动 `runtime.py` 的任务都要跑 `python3 scripts/check_architecture.py`。
- **不改** `zenagent/prompts/__init__.py`：`tests/golden/` 是字节级契约，`compose_system` 已经写好了 override 分支。
- `AgentProfile.extra_prompt` 语义不变：仍然追加。
- 不加 `.pyi`、不加向后兼容垫片；统一 `from __future__ import annotations`。
- 新 warning 用纯英文串（照 `runtime.py::_note_session_scope` 的先例），**不加 i18n key**（catalog 有 800 entry 预算）。
- 单测命令：`.venv/bin/python -m pytest <path> -q`。全量 gate：`UV_CACHE_DIR="$PWD/.uv-cache" bash scripts/check.sh`（本沙箱里 uv 不能写 `~/.cache`）。
- 已知与本计划无关的噪声：`tests/test_terminal.py` 两个用例在本环境 `out of pty devices` 失败，改动前后一致。

## Review Focus

- **`session_path` 指向平台预建的空文件（0 字节）**：必须按 resume 打开、`unused_session is False`、`close()` 之后文件仍在——不能当成"本进程创建的空会话"删掉。
- **`session_path` 的父目录不存在，或传的是相对路径**：不抛错，`runtime.session.path` 与传入值逐字相同。
- **`system_prompt` 之后宿主切 `plan`/`auto`**（`Runtime.set_mode`）：不得追加 mode note，否则 bot 会收到一段编造的子代理纪律。
- **`system_prompt` 与 `extra_prompt` 同时给**：结果是 `"BASE\n\nEXTRA"`，顺序固定；extension prompt 文本被丢弃时只记一条 warning。
- **`coding_scaffolding=False` 的关闭路径**：`close()` 不解引用计数、重复 `close()` 不抛。

---

### Task 1: 宿主系统提示（`RuntimeOptions.system_prompt`，A 方案）

**Files:**
- Create: `zenagent/app/embedding.py`
- Modify: `zenagent/app/runtime.py:109-142`（`RuntimeOptions`）、`:324`（`_prompt_with_mode`）、`:447`（`_build_prompt`）、`:56-70`（import 块）
- Test: `tests/test_embedding_host.py`（新建）

**Interfaces:**
- Produces: `zenagent.app.embedding.build_prompt(runtime: Runtime, tools: list) -> RenderedPrompt`
- Consumes: `Runtime._options`、`Runtime.cwd`、`Runtime.profile`、`Runtime._skill_entries`、`Runtime.memory_store`、`Runtime._extension_prompt`、`Runtime._extension_sections`、`Runtime.limits.max_context_bytes`、`Runtime._note(message)`

- [ ] **Step 1: 写失败测试**

新建 `tests/test_embedding_host.py`（Task 1 只用到两处 import；Task 2 会补全这个文件头，
先别写用不到的 import，ruff 会报 F401）：

```python
"""The public surface an embedding host needs: its prompt, its session file."""

from __future__ import annotations

from conftest import text_stream


async def test_system_prompt_replaces_the_base_prompt(runtime_factory):
    runtime = await runtime_factory(
        system_prompt="YOU ARE BOT X", stream_fn=text_stream()
    )

    assert runtime.agent.system_prompt == "YOU ARE BOT X"


async def test_extra_prompt_still_appends_after_the_override(runtime_factory):
    runtime = await runtime_factory(
        system_prompt="BASE", extra_prompt="EXTRA", stream_fn=text_stream()
    )

    assert runtime.agent.system_prompt == "BASE\n\nEXTRA"


async def test_override_ignores_the_mode_note(runtime_factory):
    runtime = await runtime_factory(system_prompt="BOT", stream_fn=text_stream())

    runtime.set_mode("plan")
    assert runtime.agent.system_prompt == "BOT"

    runtime.set_mode("auto")
    assert runtime.agent.system_prompt == "BOT"


async def test_extension_prompt_is_dropped_with_one_warning(runtime_factory):
    runtime = await runtime_factory(system_prompt="BOT", stream_fn=text_stream())
    runtime._extension_prompt = "EXTENSION ONLY TEXT"

    assert "EXTENSION ONLY TEXT" not in runtime._build_prompt([])
    assert "EXTENSION ONLY TEXT" not in runtime._build_prompt([])

    matching = [w for w in runtime.warnings if "extension prompt" in w]
    assert len(matching) == 1
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/python -m pytest tests/test_embedding_host.py -q`
Expected: 4 failed（`TypeError: __init__() got an unexpected keyword argument 'system_prompt'`）

- [ ] **Step 3: 实现 `embedding.build_prompt`**

新建 `zenagent/app/embedding.py`。两个分支：`system_prompt is None` 时**原样搬运** `runtime._build_prompt` 现有的函数体；否则走 override：

```python
"""Host-facing seams: a host's own prompt and its pinned session file.

Kept out of ``runtime.py``: that module is allowlisted at 863 lines and may
only shrink. ``RuntimeOptions`` is the public knob; this is how assembly
honors it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from zenagent.agent.memory_store import format_memory_index
from zenagent.context_files import discover_context_files, load_context_files
from zenagent.prompts import PromptContext, RenderedPrompt, compose_system

if TYPE_CHECKING:
    from zenagent.app.runtime import Runtime


def build_prompt(runtime: Runtime, tools: list) -> RenderedPrompt:
    """The system prompt: the host's own text when given, else the coding one."""
    override = runtime._options.system_prompt if runtime._options is not None else None
    if override is not None:
        return _host_prompt(runtime, override)
    context_text = (
        load_context_files(
            discover_context_files(runtime.cwd),
            max_bytes=runtime.limits.max_context_bytes,
        )
        if runtime.profile.context_files
        else ""
    )
    memory_index = (
        format_memory_index(runtime.memory_store)
        if runtime.memory_store is not None
        else ""
    )
    return compose_system(
        PromptContext(
            cwd=runtime.cwd,
            tool_names=tuple(tool.name for tool in tools),
            context_text=context_text,
            skill_entries=runtime._skill_entries,
            memory_index=memory_index,
            extension_fragments=tuple(
                fragment
                for fragment in (runtime._extension_prompt, runtime.profile.extra_prompt)
                if fragment
            ),
            extension_sections=runtime._extension_sections,
            include_context=runtime.profile.context_files,
            include_mode=False,
        )
    )


def _host_prompt(runtime: Runtime, override: str) -> RenderedPrompt:
    """Only the host's text: base blocks, context, skills and memory are off.

    ``extra_prompt`` still appends — it is the one channel whose documented
    meaning is "add after the prompt", and the host may use it on top of its
    own persona. A loaded extension's prompt text has no such contract, so it
    is dropped with one warning instead of silently reshaping the persona.
    """
    if runtime._extension_prompt.strip():
        runtime._note(
            "extension prompt text ignored: system_prompt replaces the base prompt"
        )
    return compose_system(
        PromptContext(
            cwd=runtime.cwd,
            tool_names=(),
            system_override=override,
            extension_fragments=(runtime.profile.extra_prompt,)
            if runtime.profile.extra_prompt
            else (),
            include_context=False,
            include_skills=False,
            include_memory=False,
            include_mode=False,
        )
    )
```

`attach_session` 属于 Task 2，本任务先不写。

- [ ] **Step 4: 接上 `RuntimeOptions` 与两个钩子**

`zenagent/app/runtime.py` 的 `RuntimeOptions`（`model_id` / `resume` 附近）加：

```python
    #: Host-supplied system prompt: replaces the base blocks entirely
    #: (``AgentProfile.extra_prompt`` still appends). ``None`` keeps the
    #: coding-agent prompt.
    system_prompt: str | None = None
```

`_prompt_with_mode`（`:324`）第一行加早退，override 时不追加 mode note、也不改 `prompt_report`：

```python
        if self._options is not None and self._options.system_prompt is not None:
            return self._base_prompt
```

`_build_prompt`（`:447`）整体换成转发（原函数体已搬到 `_coding_prompt` 那条路径上）：

```python
    def _build_prompt(self, tools: list) -> str:
        rendered = build_prompt(self, tools)
        self._base_prompt_report = rendered
        self.prompt_report = rendered
        return rendered.text
```

import 块：加 `from zenagent.app.embedding import build_prompt`；删掉搬走后不再使用的
`discover_context_files`、`load_context_files`、`format_memory_index`、`PromptContext`、
`compose_system`（`RenderedBlock` / `RenderedPrompt` / `estimate_text_tokens` 仍被
`_prompt_with_mode` 使用，保留）。

- [ ] **Step 5: 跑测试确认通过**

Run: `.venv/bin/python -m pytest tests/test_embedding_host.py -q`
Expected: 4 passed

- [ ] **Step 6: 确认没有抬高行数预算、提示字节没动**

```bash
python3 scripts/check_architecture.py          # 期望 ok，且 runtime.py 行数 <= 863
.venv/bin/python -m pytest tests/test_prompts_golden.py tests/test_prompts_compose.py -q
.venv/bin/ruff check zenagent/app/embedding.py zenagent/app/runtime.py
.venv/bin/mypy zenagent
```
Expected: 全绿；`runtime.py` 比改动前更短。

- [ ] **Step 7: 提交**

```bash
git add zenagent/app/embedding.py zenagent/app/runtime.py tests/test_embedding_host.py
git commit -m "feat(app): let an embedding host replace the system prompt"
```

---

### Task 2: 宿主会话落点（`RuntimeOptions.session_path`）

**Files:**
- Modify: `zenagent/app/embedding.py`（加 `attach_session`）
- Modify: `zenagent/app/runtime.py`（`RuntimeOptions` 加字段）
- Modify: `zenagent/app/bootstrap.py:174`（session 分支）
- Test: `tests/test_embedding_host.py`

**Interfaces:**
- Consumes: `embedding.build_prompt`（Task 1）
- Produces: `zenagent.app.embedding.attach_session(runtime: Runtime, path: Path | str, resume: Path | str | None = None) -> Session`

- [ ] **Step 1: 写失败测试**

先把 `tests/test_embedding_host.py` 的文件头补成（import 必须在文件顶部，否则 ruff E402）：

```python
"""The public surface an embedding host needs: its prompt, its session file."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import text_stream
from zenagent.app.chat import ChatController
```

再追加：

```python
async def test_session_path_is_honored_and_lazy(runtime_factory, tmp_path):
    target = tmp_path / "not-yet" / "conv-1.jsonl"

    runtime = await runtime_factory(session_path=target, stream_fn=text_stream())

    assert runtime.session.path == target
    assert target.parent.is_dir(), "the host's directory is created for it"
    assert not target.exists(), "a lazy session writes nothing until a message"
    assert not any("resume" in w for w in runtime.warnings)


async def test_session_path_resumes_an_existing_transcript(runtime_factory, tmp_path):
    target = tmp_path / "platform" / "conv-1.jsonl"
    first = await runtime_factory(session_path=target, stream_fn=text_stream("hello"))
    chat = ChatController(first)
    await chat.submit("hi")
    await chat.wait_for_idle()
    written = len(first.session.messages)
    await first.close()

    second = await runtime_factory(session_path=target, stream_fn=text_stream())

    assert written > 0
    assert len(second.session.messages) >= written
    assert not any("resume" in w for w in second.warnings)
    assert not any("unscoped" in w for w in second.warnings)


async def test_session_path_rejects_resume(runtime_factory, tmp_path):
    with pytest.raises(ValueError, match="mutually exclusive"):
        await runtime_factory(
            session_path=tmp_path / "a.jsonl", resume=tmp_path / "b.jsonl"
        )


async def test_close_never_removes_a_host_pinned_file(runtime_factory, tmp_path):
    target = tmp_path / "precreated.jsonl"
    target.write_text("")  # the platform opened the file before the host booted

    runtime = await runtime_factory(session_path=target, stream_fn=text_stream())

    assert runtime.unused_session is False
    await runtime.close()
    assert target.exists()


async def test_session_path_is_not_rewritten(runtime_factory, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    runtime = await runtime_factory(session_path="rel.jsonl", stream_fn=text_stream())

    assert runtime.session.path == Path("rel.jsonl")
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/python -m pytest tests/test_embedding_host.py -q`
Expected: 新增 5 个失败，`TypeError: unexpected keyword argument 'session_path'`

- [ ] **Step 3: 实现 `attach_session`**

`zenagent/app/embedding.py` 顶部补上这一版才用到的 import：

```python
import contextlib
from pathlib import Path

from zenagent.agent.session import Session
from zenagent.app import records
```

然后追加函数：

```python
def attach_session(
    runtime: Runtime, path: Path | str, resume: Path | str | None = None
) -> Session:
    """Bind the host's session file: resume it when it exists, else start there.

    ``resume`` is the CLI's knob; giving both is a caller bug, not a precedence
    puzzle. The host's path is never rewired: a missing file becomes a lazy
    session (nothing is written until the first message), and the path is not
    added to ``Runtime._created_sessions`` — so ``close()`` can never unlink a
    file the platform is already accounting for.
    """
    if resume is not None:
        raise ValueError("session_path and resume are mutually exclusive")
    target = Path(path).expanduser()
    if target.is_file():
        session = records.open_session(target, cwd=runtime.root)
    else:
        session = records.open_session(target, lazy=True, cwd=runtime.root)
        with contextlib.suppress(OSError):
            target.parent.mkdir(parents=True, exist_ok=True)
    runtime._touch_project()
    return session
```

注意**不要**调用 `runtime._note_session_scope(...)`：平台路径不在
`~/.zenagent/projects/<key>/sessions/` 下，那个检查会判成 `legacy (unscoped)`，
从第二次 boot 起每次多一条警告。

- [ ] **Step 4: 接上字段与装配分支**

`RuntimeOptions` 加：

```python
    #: Host-pinned session file. Existing → resume; missing → a lazy new
    #: session at exactly this path. Mutually exclusive with ``resume``.
    session_path: Path | str | None = None
```

`zenagent/app/bootstrap.py:174` 把一行赋值换成（`attach_session` 从
`zenagent.app.embedding` 导入）：

```python
    runtime.session = (
        attach_session(runtime, options.session_path, options.resume)
        if options.session_path is not None
        else runtime._open_session(options.resume)
    )
```

`Runtime._open_session` 保持只处理 `resume`，签名不动（`tests/test_bootstrap.py`
用 `def spy(self, resume)` 猴补丁它）。

- [ ] **Step 5: 跑测试确认通过**

Run: `.venv/bin/python -m pytest tests/test_embedding_host.py tests/test_app_runtime.py tests/test_bootstrap.py tests/test_project_scoped_runtime.py -q`
Expected: 全 passed

- [ ] **Step 6: 提交**

```bash
git add zenagent/app/embedding.py zenagent/app/runtime.py zenagent/app/bootstrap.py tests/test_embedding_host.py
git commit -m "feat(app): let an embedding host pin the session file"
```

---

### Task 3: 脚手架开关（`RuntimeOptions.coding_scaffolding`）

**Files:**
- Modify: `zenagent/app/runtime.py`（`RuntimeOptions` 加字段）
- Modify: `zenagent/app/bootstrap.py:176`（journal）、`:186`（jobs）、`:192`（LSP）、`:241`（task tool）、`:340`（titler/hint cache）
- Test: `tests/test_embedding_host.py`

**Interfaces:**
- Produces: `RuntimeOptions.coding_scaffolding: bool`（默认 `True`）
- 依赖已有字段：`Runtime._jobs_acquired`、`Runtime._lsp_acquired`、`Runtime.task_tool`、`Runtime.journal`、`Runtime.auto_titler`、`Runtime.hint_cache`

- [ ] **Step 1: 写失败测试**

追加到 `tests/test_embedding_host.py`：

```python
async def test_coding_scaffolding_off_skips_background_resources(runtime_factory):
    runtime = await runtime_factory(
        coding_scaffolding=False, stream_fn=text_stream()
    )

    assert runtime.task_tool is None
    assert runtime.journal is None
    assert runtime._jobs_acquired is False
    assert runtime._lsp_acquired is False


async def test_coding_scaffolding_off_closes_cleanly(runtime_factory):
    runtime = await runtime_factory(
        coding_scaffolding=False, stream_fn=text_stream()
    )

    await runtime.close()
    await runtime.close()


async def test_coding_scaffolding_off_skips_the_titler(runtime_factory):
    runtime = await runtime_factory(coding_scaffolding=False)

    assert runtime.auto_titler is None
    assert runtime.hint_cache is None


async def test_coding_scaffolding_defaults_on(runtime_factory):
    runtime = await runtime_factory()

    assert runtime.task_tool is not None
    assert runtime.journal is not None
    assert runtime.auto_titler is not None
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/python -m pytest tests/test_embedding_host.py -q -k scaffolding`
Expected: 4 failed（`TypeError: unexpected keyword argument 'coding_scaffolding'`）

- [ ] **Step 3: 加字段并分流**

`RuntimeOptions` 加：

```python
    #: ``False`` skips the coding-agent scaffolding an unattended host never
    #: uses: background jobs, LSP clients, the task tool, journal backups and
    #: the auto-titler/skill-hint caches.
    coding_scaffolding: bool = True
```

`bootstrap.py`：在 `try:` 之前取一次局部值

```python
    scaffold = options.coding_scaffolding
```

然后：

- `runtime.journal = journal_for(...)` 包进 `if scaffold:`；
- `build_todo_tool(...)` **保持无条件**（它只是内存状态，没有工具调用就不落盘）；
- `acquire_job_manager()` 那一小段（含 `_jobs_acquired = True`）包进 `if scaffold:`；
- `acquire_clients()` 那一小段（含 `_lsp_acquired = True`）包进 `if scaffold:`；
- `runtime.task_tool = build_task_tool(...)` 整段包进 `if scaffold:`（缩进整块，不加行）；
- `if stream_fn is None:` 改成 `if stream_fn is None and scaffold:`（titler 与
  `hint_cache` 一起跳过——两者都是给 zen 自己的会话/技能 UI 用的）。

`Runtime.close()` 不用改：`if self._jobs_acquired:` / `if self._lsp_acquired:` 已经是
防护，`journal is None` 时 `attach_journal` 也不会挂。

- [ ] **Step 4: 跑测试确认通过**

Run: `.venv/bin/python -m pytest tests/test_embedding_host.py -q`
Expected: 全 passed

- [ ] **Step 5: 确认 bootstrap 没被改坏**

Run: `.venv/bin/python -m pytest tests/test_bootstrap.py tests/test_app_runtime.py tests/test_runtime_profile_assembly.py -q`
Expected: 全 passed（`tests/test_bootstrap.py` 依赖 `build_task_tool` 在默认路径上仍被调用）

- [ ] **Step 6: 提交**

```bash
git add zenagent/app/runtime.py zenagent/app/bootstrap.py tests/test_embedding_host.py
git commit -m "feat(app): add one switch for the coding-agent scaffolding"
```

---

### Task 4: `examples/unattended_bot.py`

**Files:**
- Create: `examples/unattended_bot.py`
- Modify: `examples/README.md`（表格 + 命令）
- Modify: `tests/test_examples.py`（`NAMES` + 一个实跑用例）

**Interfaces:**
- Consumes: `RuntimeOptions.system_prompt` / `.session_path` / `.coding_scaffolding`（Task 1-3）
- Produces: `examples/unattended_bot.py::main() -> int`（`0` 表示全部断言成立）

- [ ] **Step 1: 写失败测试**

`tests/test_examples.py`：`NAMES` 加 `"unattended_bot"`，并追加

```python
async def test_unattended_bot_example_runs_offline():
    module = load("unattended_bot")
    assert await module.main() == 0
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/python -m pytest tests/test_examples.py -q -k unattended`
Expected: FAIL（文件不存在）

- [ ] **Step 3: 写示例**

`examples/unattended_bot.py`：一个群消息 bot 的最小形态——自己的系统提示、平台钉住的
会话文件、关掉的脚手架、`reply_to_channel` 工具，把 `AgentEvent` 投影成 wire 帧。
结构照 `examples/custom_tool.py` 的离线 fake-stream 手法：

```python
REPLY = AgentTool(
    name="reply_to_channel",
    description="Post a message to the group this bot is serving.",
    parameters={
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    },
    execute=reply_to_channel,
    approval="read",
)
```

`reply_to_channel(call_id, args, abort, on_update=None)` 返回
`ToolResultAgent(content=[TextContent(text=f"posted: {args['text']}")], details=...)`。

`offline_stream()` 两轮：第一轮 `toolcall_start` / `toolcall_end` 调
`reply_to_channel({"text": "你好，我在。"})`，`stop_reason="tool_use"`；第二轮（`messages`
里已有 `ToolResultMessage`）吐 `text_delta` 文本然后 `stop`。

`main()`：

```python
async def main() -> int:
    workdir = Path(tempfile.mkdtemp(prefix="zenbot-"))
    session_path = workdir / "conv-42.jsonl"
    runtime = await Runtime.bootstrap(
        RuntimeOptions(
            root=workdir,
            tools=[REPLY],
            system_prompt=BOT_PROMPT,
            session_path=session_path,
            coding_scaffolding=False,
            read_only=True,
            profile=AgentProfile(
                mcp=False,
                skills=False,
                templates=False,
                plugins=False,
                context_files=False,
            ),
        ),
        stream_fn=offline_stream(),
        allow_missing_key=True,
    )
    frames: list[dict] = []

    def on_event(event) -> None:
        frame = project(event)
        if frame is not None:
            frames.append(frame)

    try:
        runtime.agent.subscribe(on_event)
        chat = ChatController(runtime)
        await chat.submit("有人在吗？")
        await chat.wait_for_idle()
    finally:
        await runtime.close()

    for frame in frames:
        print(frame)
    print(f"session: {session_path}")

    return (
        0
        if runtime.agent.system_prompt == BOT_PROMPT
        and session_path.is_file()
        and any(f["name"] == "reply_to_channel" for f in frames if f["frame"] == "tool_call")
        else 1
    )
```

`project(event)`：`text_delta` → `{"frame": "text_delta", "delta": event.delta}`；
`toolcall_end` → `{"frame": "tool_call", "name": event.tool_call.name,
"arguments": event.tool_call.arguments}`；其余 `None`。

- [ ] **Step 4: 跑测试确认通过**

Run: `.venv/bin/python -m pytest tests/test_examples.py -q`
Expected: 全 passed；`UV_CACHE_DIR="$PWD/.uv-cache" uv run python examples/unattended_bot.py`
打印两帧、写出会话文件并退出 0（不需要 key）。

- [ ] **Step 5: 更新 `examples/README.md`**

表格加一行：

```markdown
| `unattended_bot.py` | an unattended host: its own system prompt, a session file it pins, no coding scaffolding | fake | no |
```

命令区加 `uv run python examples/unattended_bot.py    # offline, no key needed`，并在
"Which one do I want?" 加一条："**A bot or job runner without a human.** `unattended_bot.py`.
`system_prompt` replaces the coding-agent prompt, `session_path` is the transcript you
already track, `coding_scaffolding=False` drops what the bot never uses."

- [ ] **Step 6: 提交**

```bash
git add examples/unattended_bot.py examples/README.md tests/test_examples.py
git commit -m "feat(examples): an unattended bot on the public embedding surface"
```

---

### Task 5: 文档与 CHANGELOG

**Files:**
- Modify: `docs/guide/rpc-sdk.md`（公开面清单、`TranscriptBuilder`、`ContextGuard`、三个新字段）
- Modify: `CHANGELOG.md`（`## Unreleased` → `### Added`）

**Interfaces:**
- Consumes: Task 1-4 落地后的真实行为

- [ ] **Step 1: 公开面清单补 `TranscriptBuilder`**

`docs/guide/rpc-sdk.md` 的「公开面」那一条末尾改成：

```markdown
- **公开面**：`zenagent/__init__.py` 的 `__all__`，加上本文出现的 `Agent`、
  `Runtime` / `RuntimeOptions`、`ChatController`，以及 `zenagent.app.views` 的视图类型
  （`TranscriptView`、`MessageView`、`ToolCallView`、`JobView` 等），还有把
  `AgentEvent` 映射成视图的 `TranscriptBuilder`。
```

- [ ] **Step 2: 加一段 `TranscriptBuilder` 用法**

放在「常用 API」表之后（下面这段要按原样进 `docs/guide/rpc-sdk.md`，文档里的代码块
正常写三层反引号）：

````markdown
自己投影事件（wire 增量帧、自带渲染层）时用 `TranscriptBuilder`，它和
`ChatController.transcript` 是同一套映射：

```python
from zenagent.app.views import TranscriptBuilder

builder = TranscriptBuilder()
unsubscribe = runtime.agent.subscribe(lambda event: builder.apply(event))  # True = repaint
for view in builder.views:            # list[TranscriptView]
    ...
builder.finalize()                    # run 中途死掉时收尾最后一行
```
````

- [ ] **Step 3: 写清 `ContextGuard` 的身份**

「覆盖范围」那一条后加一行：

```markdown
- 嵌入方**不要** `from zenagent.config import ...`：上下文守卫由 `Runtime` 建好，用
  `runtime.guard`；`zenagent.config` 仍在 mypy 基线内，不作为契约面。
```

- [ ] **Step 4: 写清三个新字段**

在「需要会话、MCP、skills、审批与命令时用 app 层」那段之后加一个小节：

```markdown
### 嵌入自己的宿主

不是 coding agent 的宿主（聊天 bot、任务执行器）只需要三个开关：

| 字段 | 行为 |
|---|---|
| `RuntimeOptions.system_prompt` | 整段替换基础系统提示（`AgentProfile.extra_prompt` 仍追加）；context files / skills / memory / extension 提示与 mode note 都不再拼上去 |
| `RuntimeOptions.session_path` | 宿主钉住的会话文件：存在则续写，不存在则懒建（第一次写盘才出现）；与 `resume` 同时给会报错 |
| `RuntimeOptions.coding_scaffolding` | `False` 跳过后台 bash 任务管理器、LSP 客户端、子代理工具、快照日记与自动标题 |

`examples/unattended_bot.py` 是这三者的完整用法。
```

- [ ] **Step 5: CHANGELOG**

`## Unreleased` 的 `### Fixed` 之前加：

```markdown
### Added

- **An embedding host can bring its own prompt and its own session file.** Two
  new `RuntimeOptions` fields: `system_prompt` replaces the coding-agent base
  prompt outright (`AgentProfile.extra_prompt` still appends to it), and
  `session_path` names the transcript file the host already tracks — resumed
  when it exists, created lazily when it does not, and never removed by
  `close()`. `coding_scaffolding=False` drops what an unattended host never
  uses: the background job manager, LSP clients, the subagent tool, journal
  backups and the auto-titler. `examples/unattended_bot.py` runs a
  `ChatController` end to end on exactly those three knobs.
```

- [ ] **Step 6: 全量 gate**

```bash
UV_CACHE_DIR="$PWD/.uv-cache" bash scripts/check.sh
```

Expected: lint / mypy / architecture / wire / hygiene / tests 全绿（`tests/test_terminal.py`
的两个 pty 用例在本环境已知失败，与改动无关）。

- [ ] **Step 7: 提交**

```bash
git add docs/guide/rpc-sdk.md CHANGELOG.md
git commit -m "docs: document the embedding host surface"
```
