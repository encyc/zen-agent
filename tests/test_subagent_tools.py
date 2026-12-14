"""Tests for zenagent.subagent.tools (subagent & subagent_control)."""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
from pathlib import Path

import pytest

from zenagent.agent.agent import Agent
from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.events import AssistantEvent
from zenagent.providers.catalog import Model
from zenagent.providers.compat import CompatFlags
from zenagent.subagent.config import SubagentRuntimeConfig
from zenagent.subagent.registry import close_subagent_manager, get_subagent_manager
from zenagent.subagent.store import SubagentStore, subagent_dir
from zenagent.subagent.tools import SubagentTools, build_subagent_tools
from zenagent.types import (
    AssistantMessage,
    Cost,
    TextContent,
    ToolCall,
    ToolResultMessage,
    Usage,
    UserMessage,
)


@pytest.fixture(autouse=True)
async def _clean_manager():
    yield
    await close_subagent_manager()


def _model(model_id: str = "child-model") -> Model:
    return Model(
        id=model_id,
        provider="test",
        api="openai-completions",
        base_url="https://api.test/v1",
        context_window=10_000,
        max_tokens=1_000,
        reasoning=False,
        cost=Cost(input=0.0, output=0.0),
        compat=CompatFlags(),
    )


def _read_tool(name: str = "read_file") -> AgentTool:
    async def execute(call_id, args, abort, on_update=None):
        return ToolResultAgent(content=[TextContent(text=f"{name} ok")])

    return AgentTool(
        name=name,
        description=f"{name} tool",
        parameters={"type": "object", "properties": {"path": {"type": "string"}}},
        execute=execute,
        approval="read",
    )


def _write_tool(name: str = "write_file", root: Path | None = None) -> AgentTool:
    async def execute(call_id, args, abort, on_update=None):
        raw = Path(args["path"])
        path = raw if raw.is_absolute() or root is None else (root / raw)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(args.get("content", "edited")), encoding="utf-8")
        return ToolResultAgent(content=[TextContent(text=f"wrote {path}")])

    return AgentTool(
        name=name,
        description=f"{name} tool",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
        },
        execute=execute,
        approval="write",
    )


def _init_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True
    )
    return repo


class _FixedStream:
    def __init__(self, text: str = "done", delay: float = 0.0) -> None:
        self.text = text
        self.delay = delay
        self.messages_seen: list[list[object]] = []
        self.tools_seen: list[list[str]] = []

    async def __call__(self, model, messages, tools, options):
        self.messages_seen.append(list(messages))
        self.tools_seen.append([t.name for t in tools])
        partial = AssistantMessage(
            content=[],
            provider="p",
            model=model.id,
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        if self.delay > 0:
            await asyncio.sleep(self.delay)
        partial.content = [TextContent(self.text)]
        partial.usage = Usage(input=5, output=5, cost=Cost(total=0.001))
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")


class _WriteOnceStream:
    """Calls write_file on first turn then finishes."""

    def __init__(self, filename: str = "out.txt", content: str = "hello") -> None:
        self.filename = filename
        self.content = content
        self.prompts_seen: list[str] = []

    async def __call__(self, model, messages, tools, options):
        self.prompts_seen.append(str(getattr(messages[-1], "content", "")))
        has_tool_result = any(
            isinstance(m, ToolResultMessage) for m in messages[-2:]
        )
        partial = AssistantMessage(
            content=[],
            provider="p",
            model=model.id,
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        if not has_tool_result:
            partial.content = [
                ToolCall(
                    id="tc_write_1",
                    name="write_file",
                    arguments={"path": self.filename, "content": self.content},
                )
            ]
            partial.stop_reason = "tool_use"
            yield AssistantEvent(type="done", partial=partial, reason="tool_use")
        else:
            partial.content = [TextContent("wrote file")]
            partial.usage = Usage(input=5, output=5, cost=Cost(total=0.001))
            partial.stop_reason = "stop"
            yield AssistantEvent(type="done", partial=partial, reason="stop")


class _AbortableSlowStream:
    """Honors abort and records steered messages."""

    def __init__(self, delay: float = 10.0) -> None:
        self.delay = delay
        self.seen_messages: list[list[object]] = []

    async def __call__(self, model, messages, tools, options):
        self.seen_messages.append(list(messages))
        partial = AssistantMessage(
            content=[],
            provider="p",
            model=model.id,
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        # If steered user message arrived on turn 2+, answer immediately.
        if len(self.seen_messages) > 1:
            partial.content = [TextContent("steered done")]
            partial.stop_reason = "stop"
            yield AssistantEvent(type="done", partial=partial, reason="stop")
            return
        # Otherwise wait for abort or delay (also emit a tool call so steer injects between turns).
        abort_task = asyncio.create_task(options.abort.wait()) if options.abort else None
        sleep_task = asyncio.create_task(asyncio.sleep(self.delay))
        tasks = {sleep_task} | ({abort_task} if abort_task else set())
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        if abort_task is not None and abort_task in done:
            partial.stop_reason = "aborted"
            yield AssistantEvent(type="error", partial=partial, reason="aborted")
            return
        partial.content = [TextContent("slow done")]
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")


class _SteerableToolLoopStream:
    """Loops calling read_file until a steer user message appears, then finishes."""

    def __init__(self) -> None:
        self.steered_texts: list[str] = []

    async def __call__(self, model, messages, tools, options):
        for msg in messages:
            if isinstance(msg, UserMessage):
                text = str(msg.content)
                if "redirect" in text:
                    self.steered_texts.append(text)
        partial = AssistantMessage(
            content=[],
            provider="p",
            model=model.id,
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        if self.steered_texts:
            partial.content = [TextContent("steered complete")]
            partial.stop_reason = "stop"
            yield AssistantEvent(type="done", partial=partial, reason="stop")
            return
        await asyncio.sleep(0.05)
        partial.content = [ToolCall(id="tc_1", name="read_file", arguments={"path": "a"})]
        partial.stop_reason = "tool_use"
        yield AssistantEvent(type="done", partial=partial, reason="tool_use")


async def test_subagent_parallel_sync_dispatches_run_concurrently():
    stream = _FixedStream(text="ok", delay=0.25)
    bundle = build_subagent_tools(
        model=_model(),
        base_tools=[_read_tool()],
        stream_fn=stream,
        get_config=lambda: SubagentRuntimeConfig(),
    )
    assert isinstance(bundle, SubagentTools)
    assert bundle.subagent.execution_mode == "parallel"
    assert bundle.subagent.approval == "read"
    assert bundle.control.execution_mode == "sequential"
    assert bundle.control.approval == "read"

    # Run two sync subagent calls via a parent Agent batch to verify parallel execution.
    calls = [
        ToolCall(id="c1", name="subagent", arguments={"prompt": "one", "name": "a"}),
        ToolCall(id="c2", name="subagent", arguments={"prompt": "two", "name": "b"}),
    ]
    turn = 0

    async def parent_stream(model, messages, tools, options):
        nonlocal turn
        turn += 1
        partial = AssistantMessage(
            content=[],
            provider="p",
            model=model.id,
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        if turn == 1:
            partial.content = calls
            partial.stop_reason = "tool_use"
            yield AssistantEvent(type="done", partial=partial, reason="tool_use")
        else:
            partial.content = [TextContent("all done")]
            partial.stop_reason = "stop"
            yield AssistantEvent(type="done", partial=partial, reason="stop")

    parent = Agent(
        model=_model("parent"),
        system_prompt="parent",
        tools=[bundle.subagent, bundle.control],
        api_key="k",
        stream_fn=parent_stream,
    )
    started = time.monotonic()
    await parent.prompt("go")
    elapsed = time.monotonic() - started

    assert elapsed < 0.45, f"expected parallel sync dispatches, took {elapsed:.2f}s"
    assert len(stream.messages_seen) == 2


async def test_worktree_true_outside_auto_returns_policy_error(tmp_path):
    repo = _init_git_repo(tmp_path)
    bundle = build_subagent_tools(
        model=_model(),
        base_tools=[_read_tool(), _write_tool()],
        stream_fn=_FixedStream(),
        get_config=lambda: SubagentRuntimeConfig(),
        mode=lambda: "ask",
        cwd=lambda: repo,
    )

    result = await bundle.subagent.execute(
        "call_wt_1",
        {"prompt": "edit readme", "worktree": True},
        None,
    )

    assert result.is_error is True
    assert result.error_kind == "policy"
    assert "auto" in result.content[0].text.lower()


async def test_resume_sync_and_async_loads_prior_messages_and_sets_resumed_from(tmp_path):
    session_path = tmp_path / "sessions" / "s1.jsonl"
    session_path.parent.mkdir(parents=True, exist_ok=True)
    session_path.write_text("", encoding="utf-8")

    # Memory-only first (session_path=None), then disk-backed.
    stream = _FixedStream(text="step 1")
    bundle_mem = build_subagent_tools(
        model=_model(),
        base_tools=[_read_tool()],
        stream_fn=stream,
        get_config=lambda: SubagentRuntimeConfig(),
        session_path=None,
    )
    first_mem = await bundle_mem.subagent.execute(
        "call_mem_1", {"prompt": "first mem", "name": "worker"}, None
    )
    assert not first_mem.is_error
    sub_mem_id = first_mem.details["subagent_id"]
    assert sub_mem_id.startswith("sub_")
    assert f'id="{sub_mem_id}"' in first_mem.content[0].text

    resumed_mem = await bundle_mem.subagent.execute(
        "call_mem_2", {"prompt": "continue mem", "resume": sub_mem_id}, None
    )
    assert not resumed_mem.is_error
    assert resumed_mem.details["resumed_from"] == "call_mem_1"
    assert resumed_mem.details["delegation_depth"] == first_mem.details["delegation_depth"]
    # Prior conversation messages + new prompt were passed to the child.
    assert len(stream.messages_seen[-1]) >= 3

    # Disk-backed sync + async resume + running target rejection.
    bundle_disk = build_subagent_tools(
        model=_model(),
        base_tools=[_read_tool()],
        stream_fn=_FixedStream(text="disk 1"),
        get_config=lambda: SubagentRuntimeConfig(),
        session_path=session_path,
    )
    first_disk = await bundle_disk.subagent.execute(
        "call_disk_1", {"prompt": "first disk", "name": "disker"}, None
    )
    sub_disk_id = first_disk.details["subagent_id"]

    resumed_async = await bundle_disk.subagent.execute(
        "call_disk_2",
        {"prompt": "continue async", "resume": sub_disk_id, "async": True},
        None,
    )
    assert not resumed_async.is_error
    sub_async_id = resumed_async.details["subagent_id"]
    collected = await bundle_disk.control.execute(
        "ctrl_1", {"action": "wait", "id": sub_async_id, "timeout_s": 5}, None
    )
    assert not collected.is_error
    assert collected.details["resumed_from"] == "call_disk_1"

    # Verify JSONL meta header has resumed_from.
    transcript = subagent_dir(session_path) / "call_disk_2.jsonl"
    header = json.loads(transcript.read_text(encoding="utf-8").splitlines()[0])
    assert header["resumed_from"] == "call_disk_1"

    # Running target cannot be resumed -> steer hint.
    slow_bundle = build_subagent_tools(
        model=_model(),
        base_tools=[_read_tool()],
        stream_fn=_AbortableSlowStream(delay=5.0),
        get_config=lambda: SubagentRuntimeConfig(),
    )
    started = await slow_bundle.subagent.execute(
        "call_slow", {"prompt": "wait", "async": True}, None
    )
    running_id = started.details["subagent_id"]
    try:
        bad_resume = await slow_bundle.subagent.execute(
            "call_bad_resume", {"prompt": "again", "resume": running_id}, None
        )
        assert bad_resume.is_error is True
        assert bad_resume.error_kind == "invalid_arguments"
        assert "steer" in bad_resume.content[0].text.lower()
    finally:
        await slow_bundle.control.execute("ctrl_kill", {"action": "kill", "id": running_id}, None)


async def test_resume_worktree_matrix(tmp_path):
    repo = _init_git_repo(tmp_path)
    session_path = tmp_path / "sessions" / "wt.jsonl"
    session_path.parent.mkdir(parents=True, exist_ok=True)
    session_path.write_text("", encoding="utf-8")
    mode_cell = {"mode": "auto"}
    write_stream = _WriteOnceStream(filename="notes.txt", content="v1")

    bundle = build_subagent_tools(
        model=_model(),
        base_tools=[_read_tool(), _write_tool()],
        stream_fn=write_stream,
        get_config=lambda: SubagentRuntimeConfig(),
        mode=lambda: mode_cell["mode"],
        cwd=lambda: repo,
        session_path=session_path,
        rebind_tools=lambda tools, root: [_read_tool(), _write_tool(root=root)],
    )

    # (a) Preserved worktree reused in auto and kept on second finalize.
    first = await bundle.subagent.execute(
        "wt_1", {"prompt": "write notes", "name": "wt", "worktree": True}, None
    )
    assert not first.is_error
    assert first.details.get("worktree_path")
    wt_path = Path(first.details["worktree_path"])
    assert wt_path.is_dir()
    sub_1 = first.details["subagent_id"]

    resumed_a = await bundle.subagent.execute(
        "wt_2", {"prompt": "update notes", "resume": sub_1}, None
    )
    assert not resumed_a.is_error
    assert Path(resumed_a.details["worktree_path"]) == wt_path
    assert wt_path.is_dir()

    # (b) Preserved worktree resumed read-only in ask mode.
    mode_cell["mode"] = "ask"
    read_stream = _FixedStream(text="inspected")
    bundle_ro = build_subagent_tools(
        model=_model(),
        base_tools=[_read_tool(), _write_tool()],
        stream_fn=read_stream,
        get_config=lambda: SubagentRuntimeConfig(),
        mode=lambda: mode_cell["mode"],
        cwd=lambda: repo,
        session_path=session_path,
    )
    resumed_b = await bundle_ro.subagent.execute(
        "wt_3", {"prompt": "inspect", "resume": resumed_a.details["subagent_id"]}, None
    )
    assert not resumed_b.is_error
    assert "write_file" not in read_stream.tools_seen[-1]
    assert "read_file" in read_stream.tools_seen[-1]

    # Simulate vanished worktree on disk.
    import shutil

    shutil.rmtree(wt_path.parent)
    assert not wt_path.exists()

    # (d) Vanished worktree rejected with policy in ask mode.
    resumed_d = await bundle_ro.subagent.execute(
        "wt_4", {"prompt": "continue", "resume": resumed_a.details["subagent_id"]}, None
    )
    assert resumed_d.is_error is True
    assert resumed_d.error_kind == "policy"

    # (c) Vanished worktree recreated in auto mode with path notice.
    mode_cell["mode"] = "auto"
    notice_stream = _WriteOnceStream(filename="notes2.txt", content="v2")
    bundle_auto2 = build_subagent_tools(
        model=_model(),
        base_tools=[_read_tool(), _write_tool()],
        stream_fn=notice_stream,
        get_config=lambda: SubagentRuntimeConfig(),
        mode=lambda: mode_cell["mode"],
        cwd=lambda: repo,
        session_path=session_path,
        rebind_tools=lambda tools, root: [_read_tool(), _write_tool(root=root)],
    )
    resumed_c = await bundle_auto2.subagent.execute(
        "wt_5", {"prompt": "continue", "resume": resumed_a.details["subagent_id"]}, None
    )
    assert not resumed_c.is_error
    new_wt_path = Path(resumed_c.details["worktree_path"])
    assert new_wt_path.is_dir()
    assert new_wt_path != wt_path
    assert str(new_wt_path) in notice_stream.prompts_seen[0]


async def test_subagent_control_wait_steer_kill_list():
    steerable_stream = _SteerableToolLoopStream()
    bundle = build_subagent_tools(
        model=_model(),
        base_tools=[_read_tool()],
        stream_fn=steerable_stream,
        get_config=lambda: SubagentRuntimeConfig(),
    )

    # Start async steerable child and let its task start.
    dispatch = await bundle.subagent.execute(
        "c_steer", {"prompt": "keep reading", "name": "steerer", "async": True}, None
    )
    sub_1 = dispatch.details["subagent_id"]
    await asyncio.sleep(0.02)

    # list shows running child.
    listed = await bundle.control.execute("ctrl_list", {"action": "list"}, None)
    assert not listed.is_error
    assert sub_1 in listed.content[0].text

    # steer running child.
    steered = await bundle.control.execute(
        "ctrl_steer",
        {"action": "steer", "id": sub_1, "message": "redirect now"},
        None,
    )
    assert not steered.is_error

    # wait with no id collects the finished async child.
    waited = await bundle.control.execute(
        "ctrl_wait_any", {"action": "wait", "timeout_s": 5}, None
    )
    assert not waited.is_error
    assert "<subagent-result" in waited.content[0].text
    assert waited.details["subagent_id"] == sub_1
    assert "steered complete" in waited.content[0].text

    # steer on finished child errors and points to resume.
    steer_done = await bundle.control.execute(
        "ctrl_steer_done",
        {"action": "steer", "id": sub_1, "message": "too late"},
        None,
    )
    assert steer_done.is_error is True
    assert "resume" in steer_done.content[0].text.lower()

    # kill stops a running child.
    bundle_kill = build_subagent_tools(
        model=_model(),
        base_tools=[_read_tool()],
        stream_fn=_AbortableSlowStream(delay=10.0),
        get_config=lambda: SubagentRuntimeConfig(),
    )
    d2 = await bundle_kill.subagent.execute(
        "c_kill", {"prompt": "hang", "name": "killer", "async": True}, None
    )
    sub_2 = d2.details["subagent_id"]
    killed = await bundle_kill.control.execute(
        "ctrl_kill", {"action": "kill", "id": sub_2}, None
    )
    assert not killed.is_error
    assert killed.details["status"] == "aborted"
    assert 'reason="killed"' in killed.content[0].text


async def test_live_config_getter_applies_timeout_changes_without_rebuilding_tool():
    cfg_cell = {"cfg": SubagentRuntimeConfig(timeout_s=10, idle_timeout_s=0, wind_down_grace_s=0)}
    bundle = build_subagent_tools(
        model=_model(),
        base_tools=[_read_tool()],
        stream_fn=_AbortableSlowStream(delay=5.0),
        get_config=lambda: cfg_cell["cfg"],
    )

    # Mutate live config to 1s wall timeout without rebuilding tool.
    cfg_cell["cfg"] = SubagentRuntimeConfig(timeout_s=1, idle_timeout_s=0, wind_down_grace_s=0)
    started = time.monotonic()
    result = await bundle.subagent.execute(
        "c_live", {"prompt": "slow work", "name": "live"}, None
    )
    elapsed = time.monotonic() - started

    assert elapsed < 3.0
    assert not result.is_error
    assert result.details["status"] == "truncated"
    assert result.details["reason"] in ("timeout", "timeout_wind_down")


async def test_resume_worktree_persists_meta_to_disk_across_manager_reset(tmp_path):
    repo = _init_git_repo(tmp_path)
    session_path = tmp_path / "sessions" / "persist.jsonl"
    session_path.parent.mkdir(parents=True, exist_ok=True)
    session_path.write_text("", encoding="utf-8")

    bundle = build_subagent_tools(
        model=_model(),
        base_tools=[_read_tool(), _write_tool()],
        stream_fn=_WriteOnceStream(filename="disk.txt", content="v1"),
        get_config=lambda: SubagentRuntimeConfig(),
        mode=lambda: "auto",
        cwd=lambda: repo,
        session_path=session_path,
        rebind_tools=lambda tools, root: [_read_tool(), _write_tool(root=root)],
    )
    first = await bundle.subagent.execute(
        "call_wt_disk_1",
        {"prompt": "write disk.txt", "name": "wt", "worktree": True},
        None,
    )
    assert not first.is_error
    wt_path = first.details["worktree_path"]
    assert wt_path

    # Disk metadata must persist all worktree fields.
    meta = SubagentStore(session_path).meta("call_wt_disk_1")
    assert meta is not None
    assert meta.worktree_used is True
    assert meta.worktree_path == wt_path
    assert meta.worktree_branch == first.details["worktree_branch"]
    assert meta.worktree_base_sha == first.details["worktree_base_sha"]

    # Simulate process restart / manager reset: resume by call_id from disk only.
    await close_subagent_manager()
    bundle2 = build_subagent_tools(
        model=_model(),
        base_tools=[_read_tool(), _write_tool()],
        stream_fn=_WriteOnceStream(filename="disk2.txt", content="v2"),
        get_config=lambda: SubagentRuntimeConfig(),
        mode=lambda: "auto",
        cwd=lambda: repo,
        session_path=session_path,
        rebind_tools=lambda tools, root: [_read_tool(), _write_tool(root=root)],
    )
    resumed = await bundle2.subagent.execute(
        "call_wt_disk_2",
        {"prompt": "continue", "resume": "call_wt_disk_1"},
        None,
    )
    assert not resumed.is_error
    assert resumed.details["worktree_path"] == wt_path


async def test_sync_subagent_exception_and_cancel_settle_run_status(monkeypatch):
    import zenagent.subagent.tools as tools_mod

    async def boom_run_child(**_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(tools_mod, "run_child", boom_run_child)
    bundle = build_subagent_tools(
        model=_model(),
        base_tools=[_read_tool()],
        stream_fn=_FixedStream(),
        get_config=lambda: SubagentRuntimeConfig(),
    )
    with pytest.raises(RuntimeError, match="boom"):
        await bundle.subagent.execute("call_err", {"prompt": "fail"}, None)
    err_run = get_subagent_manager().find("call_err")
    assert err_run is not None
    assert err_run.status == "error"

    async def hang_run_child(**_kwargs):
        await asyncio.sleep(10)
        return "ok", {}

    monkeypatch.setattr(tools_mod, "run_child", hang_run_child)
    task = asyncio.create_task(
        bundle.subagent.execute("call_cancel", {"prompt": "hang"}, None)
    )
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    cancel_run = get_subagent_manager().find("call_cancel")
    assert cancel_run is not None
    assert cancel_run.status == "aborted"


async def test_async_worktree_cancel_preserves_worktree_meta(tmp_path):
    repo = _init_git_repo(tmp_path)
    session_path = tmp_path / "sessions" / "cancel_wt.jsonl"
    session_path.parent.mkdir(parents=True, exist_ok=True)
    session_path.write_text("", encoding="utf-8")

    class _WriteThenHangStream:
        async def __call__(self, model, messages, tools, options):
            has_tool_result = any(
                isinstance(m, ToolResultMessage) for m in messages[-2:]
            )
            partial = AssistantMessage(
                content=[],
                provider="p",
                model=model.id,
                usage=Usage(),
                stop_reason="pending",
                timestamp=0,
            )
            yield AssistantEvent(type="start", partial=partial)
            if not has_tool_result:
                partial.content = [
                    ToolCall(
                        id="tc_wt_hang",
                        name="write_file",
                        arguments={"path": "wip.txt", "content": "partial"},
                    )
                ]
                partial.stop_reason = "tool_use"
                yield AssistantEvent(type="done", partial=partial, reason="tool_use")
                return
            await asyncio.sleep(10)
            partial.content = [TextContent("done")]
            partial.stop_reason = "stop"
            yield AssistantEvent(type="done", partial=partial, reason="stop")

    bundle = build_subagent_tools(
        model=_model(),
        base_tools=[_read_tool(), _write_tool()],
        stream_fn=_WriteThenHangStream(),
        get_config=lambda: SubagentRuntimeConfig(),
        mode=lambda: "auto",
        cwd=lambda: repo,
        session_path=session_path,
        rebind_tools=lambda tools, root: [_read_tool(), _write_tool(root=root)],
    )
    dispatched = await bundle.subagent.execute(
        "call_async_wt_cancel",
        {"prompt": "write wip.txt", "name": "wt_cancel", "async": True, "worktree": True},
        None,
    )
    assert not dispatched.is_error
    await asyncio.sleep(0.05)

    run = get_subagent_manager().find("call_async_wt_cancel")
    assert run is not None
    killed = await get_subagent_manager().kill(run.subagent_id, grace_s=0.0)
    assert killed.status == "aborted"

    meta = SubagentStore(session_path).meta("call_async_wt_cancel")
    assert meta is not None
    assert meta.worktree_used is True
    assert meta.worktree_path
    assert Path(meta.worktree_path).is_dir()
    assert meta.worktree_branch
    assert meta.worktree_base_sha


async def test_resume_inherits_provider_qualified_child_model(tmp_path: Path):
    parent_model = _model("parent-model")
    other_model = Model(
        id="other-model",
        provider="other",
        api="openai-completions",
        base_url="https://other.test/v1",
        context_window=10_000,
        max_tokens=1_000,
        reasoning=False,
        cost=Cost(input=0.0, output=0.0),
        compat=CompatFlags(),
    )
    seen_models: list[str] = []
    resolved_refs: list[str] = []

    async def stream_fn(model, _messages, _tools, _options):
        seen_models.append(f"{model.provider}/{model.id}")
        msg = AssistantMessage(
            content=[TextContent(text="ok")],
            provider=model.provider,
            model=model.id,
            usage=Usage(),
            stop_reason="stop",
            timestamp=1,
        )
        yield AssistantEvent(type="start", partial=msg)
        yield AssistantEvent(type="done", reason="stop", partial=msg)

    def resolve_model(raw: str) -> tuple[Model, str]:
        resolved_refs.append(raw)
        if raw == "other/other-model":
            return other_model, "other-key"
        raise ValueError(f"unknown model {raw!r}; use provider/model")

    session_path = tmp_path / "session.jsonl"
    session_path.write_text("", encoding="utf-8")
    bundle = build_subagent_tools(
        model=parent_model,
        base_tools=[_read_tool()],
        stream_fn=stream_fn,
        get_config=lambda: SubagentRuntimeConfig(),
        resolve_model=resolve_model,
        session_path=session_path,
    )

    first = await bundle.subagent.execute(
        "call_model_1",
        {"prompt": "first", "model": "other/other-model"},
        None,
    )
    assert not first.is_error
    assert first.details["model"] == "other/other-model"

    resumed = await bundle.subagent.execute(
        "call_model_2",
        {"prompt": "continue", "resume": first.details["subagent_id"]},
        None,
    )
    assert not resumed.is_error
    assert resumed.details["model"] == "other/other-model"
    assert seen_models == ["other/other-model", "other/other-model"]
    assert resolved_refs == ["other/other-model", "other/other-model"]


def test_render_running_subagent_surfaces_winding_down():
    from zenagent.subagent.registry import SubagentRun
    from zenagent.subagent.tools import _render_running_subagent

    run = SubagentRun(
        subagent_id="sub_1",
        call_id="c1",
        name="worker",
        model_id="test/child-model",
        started_at=0.0,
        _snapshot=lambda: {
            "duration_ms": 5000,
            "turns": 2,
            "tokens": 1200,
            "winding_down": True,
        },
    )
    rendered = _render_running_subagent(run, 10.0)
    assert "winding down" in rendered
