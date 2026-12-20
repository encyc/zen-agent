"""App-layer integration tests for Coding Swarm (/swarm, wiring, approvals, lifecycle)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from zenagent.agent import Agent
from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.agent.session import Session
from zenagent.app.approval_router import (
    ApprovalRouter,
    approval_event_for,
    register_approval,
)
from zenagent.app.chat import ChatController
from zenagent.app.commands.registry import AppServices, build_default_commands
from zenagent.app.commands.swarm import run_swarm_command
from zenagent.app.models import ModelManager
from zenagent.app.permissions import PermissionBroker, build_permission_gate
from zenagent.app.runtime.core import Runtime
from zenagent.app.safety import GuardPolicy
from zenagent.app.sessions.manager import SessionManager
from zenagent.config import ContextGuard
from zenagent.events import AbortToken, AssistantEvent
from zenagent.providers.catalog import CompatFlags, Cost, Model, ProviderConfig
from zenagent.swarm.store import swarm_dir
from zenagent.types import (
    AssistantMessage,
    SystemMessage,
    TextContent,
    ToolCall,
    ToolResultMessage,
    Usage,
    UserMessage,
)

SWARM_TOOL_NAMES = {"swarm", "post_message", "read_board", "swarm_wait"}


def _make_model(model_id: str = "demo-model", provider: str = "demo") -> Model:
    return Model(
        id=model_id,
        provider=provider,
        api="openai-completions",
        base_url="https://example.invalid/v1",
        context_window=64000,
        max_tokens=4096,
        reasoning=False,
        cost=Cost(),
        compat=CompatFlags(),
    )


def _dummy_write_tool() -> AgentTool:
    async def execute(
        _call_id: str,
        args: dict[str, Any],
        _abort: AbortToken | None,
        _on_update: Any,
    ) -> ToolResultAgent:
        return ToolResultAgent(content=[TextContent(text=f"wrote {args.get('path', '')}")])

    return AgentTool(
        name="write_file",
        description="Write a file",
        parameters={"type": "object", "properties": {"path": {"type": "string"}}},
        execute=execute,
        approval="write",
    )


def _dummy_read_tool() -> AgentTool:
    async def execute(
        _call_id: str,
        args: dict[str, Any],
        _abort: AbortToken | None,
        _on_update: Any,
    ) -> ToolResultAgent:
        return ToolResultAgent(content=[TextContent(text="ok")])

    return AgentTool(
        name="read_file",
        description="Read a file",
        parameters={"type": "object", "properties": {"path": {"type": "string"}}},
        execute=execute,
        approval="read",
    )


def _make_runtime(
    tmp_path: Path,
    *,
    model: Model | None,
    stream_fn: Any = None,
    mode: str = "ask",
    broker: PermissionBroker | None = None,
    extra_tools: list[AgentTool] | None = None,
) -> Runtime:
    sessions_root = tmp_path / "sessions"
    sessions_root.mkdir(parents=True, exist_ok=True)
    session_path = sessions_root / "2026-12-20-test.jsonl"
    session = Session(session_path, cwd=tmp_path)
    session.materialize()

    rt = Runtime()
    rt.cwd = tmp_path
    rt.root = tmp_path
    rt.model = model
    rt._mode = mode
    rt.guard = ContextGuard(context_window=64000, api="openai-completions")
    if model is not None:
        rt.catalog = {
            model.provider: ProviderConfig(
                id=model.provider,
                name=model.provider,
                base_url=model.base_url,
                api_key_env="DEMO_API_KEY",
                adapter=model.api,
                models=[model],
            )
        }
    else:
        rt.catalog = {}

    if broker is None:
        gate = build_permission_gate(
            interactive=False,
            mode=mode,
            policy=GuardPolicy(workspace=tmp_path),
        )
        broker = PermissionBroker.wrap(gate)
    rt.gate = broker

    tools = list(extra_tools) if extra_tools is not None else [_dummy_read_tool(), _dummy_write_tool()]
    rt._base_tools = list(tools)
    rt._custom_tools = list(tools)
    rt.agent = Agent(
        model=model,
        system_prompt="You are a coding assistant.",
        tools=list(tools),
        api_key="test-key" if model is not None else "",
        stream_fn=stream_fn,
        before_tool_call=broker.before_tool_call,
    )
    rt._session = session
    return rt


def _assistant_msg(
    content: list[Any], *, stop_reason: str = "stop"
) -> AssistantMessage:
    return AssistantMessage(
        content=content,
        provider="demo",
        model="demo-model",
        usage=Usage(input=10, output=5),
        stop_reason=stop_reason,  # type: ignore[arg-type]
        timestamp=1,
    )


def _text_reply_stream(reply_text: str):
    async def stream_fn(model, messages, tools, options):
        msg = _assistant_msg([TextContent(text=reply_text)], stop_reason="stop")
        yield AssistantEvent(type="done", partial=msg, reason="stop")

    return stream_fn


async def test_slash_swarm_refuses_without_selected_model(tmp_path: Path):
    rt = _make_runtime(tmp_path, model=None)
    chat = ChatController(rt)
    services = AppServices(
        runtime=rt,
        chat=chat,
        models=ModelManager(rt),
        sessions=SessionManager(rt),
    )
    registry = build_default_commands(services)

    res = await registry.dispatch("swarm", "refactor auth module")
    assert res.message is not None
    assert "model" in res.message.lower()
    assert not chat.runtime.swarm.active
    assert SWARM_TOOL_NAMES.isdisjoint({t.name for t in rt.agent.tools})


async def test_slash_swarm_activates_mounts_tools_and_close_unmounts(tmp_path: Path):
    model = _make_model()
    rt = _make_runtime(tmp_path, model=model, stream_fn=_text_reply_stream("ack"))
    chat = ChatController(rt)

    base_prompt = rt.agent.system_prompt
    assert SWARM_TOOL_NAMES.isdisjoint({t.name for t in rt.agent.tools})

    # Activate via command helper
    msg = await run_swarm_command("build feature X", chat.runtime.swarm)
    assert "activated" in msg.lower() or "active" in msg.lower()
    assert chat.runtime.swarm.active
    assert SWARM_TOOL_NAMES.issubset({t.name for t in rt.agent.tools})
    assert rt.agent.system_prompt != base_prompt
    assert chat.runtime.swarm.session is not None
    assert chat.runtime.swarm.session.board.head_seq() >= 1

    # Close unmounts tools & prompt, preserves board read-only
    close_msg = await run_swarm_command("close", chat.runtime.swarm)
    assert "closed" in close_msg.lower()
    assert not chat.runtime.swarm.active
    assert SWARM_TOOL_NAMES.isdisjoint({t.name for t in rt.agent.tools})
    assert rt.agent.system_prompt == base_prompt
    assert chat.runtime.swarm.session is not None
    assert chat.runtime.swarm.session.state.status == "closed"
    assert len(chat.runtime.swarm.session.board.read(limit=20)) >= 1


async def test_user_message_interrupts_coordinator_swarm_wait_without_stopping_workers(
    tmp_path: Path,
):
    model = _make_model()
    worker_started = asyncio.Event()
    worker_release = asyncio.Event()
    wait_called = asyncio.Event()
    wait_results: list[str] = []

    async def stream_fn(m, messages, tools, options):
        # Worker prompt contains "[Board #" from SwarmSession._worker_loop
        last_user = ""
        sys_text = ""
        for message in messages:
            if isinstance(message, SystemMessage):
                sys_text = message.content
                break
        for message in reversed(messages):
            if isinstance(message, UserMessage):
                content = message.content
                if isinstance(content, str):
                    last_user = content
                elif isinstance(content, list):
                    last_user = " ".join(getattr(b, "text", "") for b in content)
                break

        # Detect worker vs coordinator by system prompt
        if "Swarm Worker" in sys_text or ("worker" in sys_text.lower() and "backend" in sys_text):
            worker_started.set()
            await worker_release.wait()
            msg = _assistant_msg([TextContent(text="worker done")], stop_reason="stop")
            yield AssistantEvent(type="done", partial=msg, reason="stop")
            return

        # Coordinator first turn: call swarm_wait(since=100)
        has_tool_result = any(
            isinstance(message, ToolResultMessage) for message in messages
        )
        if not has_tool_result and "start waiting" in last_user:
            wait_called.set()
            msg = _assistant_msg(
                [
                    ToolCall(
                        id="tc-wait-1",
                        name="swarm_wait",
                        arguments={"since": 100, "mentions_only": True},
                    )
                ],
                stop_reason="tool_use",
            )
            yield AssistantEvent(type="done", partial=msg, reason="tool_use")
            return

        if has_tool_result:
            for message in messages:
                if isinstance(message, ToolResultMessage):
                    for blk in message.content:
                        if hasattr(blk, "text"):
                            wait_results.append(blk.text)

        msg = _assistant_msg(
            [TextContent(text=f"coordinator handled: {last_user}")],
            stop_reason="stop",
        )
        yield AssistantEvent(type="done", partial=msg, reason="stop")

    rt = _make_runtime(tmp_path, model=model, stream_fn=stream_fn)
    chat = ChatController(rt)
    await chat.runtime.swarm.activate("coord test")
    assert chat.runtime.swarm.session is not None

    # Spawn a background worker that stays working
    await chat.runtime.swarm.session.add_members(
        "coordinator", name="backend", brief="implement API", workspace="inherit"
    )
    await asyncio.wait_for(worker_started.wait(), timeout=2.0)
    assert chat.runtime.swarm.session.state.members["backend"].state == "working"

    # Start coordinator turn that suspends inside swarm_wait
    await chat.submit("start waiting")
    await asyncio.wait_for(wait_called.wait(), timeout=2.0)
    # Yield so swarm_wait actually parks
    for _ in range(20):
        if chat.runtime.swarm.session._coordinator_waiting:
            break
        await asyncio.sleep(0.01)
    assert chat.runtime.swarm.session._coordinator_waiting

    # User sends a new message in main chat -> must interrupt swarm_wait immediately
    await chat.submit("actually prioritize tests")
    await asyncio.wait_for(chat.wait_for_idle(), timeout=3.0)

    # Coordinator's swarm_wait returned with interrupted=true
    assert any('"interrupted": true' in r for r in wait_results)
    # Background worker was NOT stopped
    assert chat.runtime.swarm.session.state.members["backend"].state == "working"

    # Clean up worker
    worker_release.set()
    await chat.runtime.swarm.shutdown()


async def test_coordinator_abort_does_not_stop_workers(tmp_path: Path):
    model = _make_model()
    worker_started = asyncio.Event()
    worker_release = asyncio.Event()
    coord_started = asyncio.Event()

    async def stream_fn(m, messages, tools, options):
        sys_text = ""
        for message in messages:
            if isinstance(message, SystemMessage):
                sys_text = message.content
                break
        if "backend" in sys_text and "Swarm" in sys_text:
            worker_started.set()
            await worker_release.wait()
            msg = _assistant_msg([TextContent(text="worker finished")], stop_reason="stop")
            yield AssistantEvent(type="done", partial=msg, reason="stop")
            return

        coord_started.set()
        if options.abort is not None:
            await options.abort.wait()
        msg = _assistant_msg([TextContent(text="")], stop_reason="aborted")
        yield AssistantEvent(type="done", partial=msg, reason="aborted")

    rt = _make_runtime(tmp_path, model=model, stream_fn=stream_fn)
    chat = ChatController(rt)
    await chat.runtime.swarm.activate("abort isolation test")
    assert chat.runtime.swarm.session is not None

    await chat.runtime.swarm.session.add_members(
        "coordinator", name="backend", brief="long task", workspace="inherit"
    )
    await asyncio.wait_for(worker_started.wait(), timeout=2.0)

    await chat.submit("coordinator long turn")
    await asyncio.wait_for(coord_started.wait(), timeout=2.0)

    # Clicking Stop/Abort in main chat interrupts only Coordinator
    chat.abort()
    await asyncio.wait_for(chat.wait_for_idle(), timeout=2.0)

    assert rt.agent.termination == "aborted"
    assert chat.runtime.swarm.session.state.members["backend"].state == "working"

    worker_release.set()
    await chat.runtime.swarm.shutdown()


async def test_coordinator_wakes_on_board_mention_via_trusted_envelope(tmp_path: Path):
    model = _make_model()
    seen_prompts: list[str] = []

    async def stream_fn(m, messages, tools, options):
        for message in reversed(messages):
            if isinstance(message, UserMessage):
                content = message.content
                text = content if isinstance(content, str) else " ".join(
                    getattr(b, "text", "") for b in content
                )
                seen_prompts.append(text)
                break
        msg = _assistant_msg([TextContent(text="noted")], stop_reason="stop")
        yield AssistantEvent(type="done", partial=msg, reason="stop")

    rt = _make_runtime(tmp_path, model=model, stream_fn=stream_fn)
    chat = ChatController(rt)
    await chat.runtime.swarm.activate("wakeup test")
    assert chat.runtime.swarm.session is not None

    # Trigger 5 consecutive @coordinator wakes (> Agent.MAX_CHAINED_WAKES == 3)
    for i in range(1, 6):
        await chat.runtime.swarm.session.post("backend", f"@coordinator status update #{i}")
        await asyncio.wait_for(chat.wait_for_idle(), timeout=2.0)

    assert len(seen_prompts) == 5
    for i, prompt in enumerate(seen_prompts, 1):
        assert "<swarm-board-event>" in prompt
        assert f"status update #{i}" in prompt
        assert "<background-result" not in prompt


async def test_worker_approval_routes_with_swarm_agent_id(tmp_path: Path):
    model = _make_model()
    router = ApprovalRouter()
    seen_events: list[dict[str, Any]] = []
    approval_seen = asyncio.Event()

    class _FakeServer:
        project = "demo-proj"
        runtime = None

    fake_server = _FakeServer()

    async def confirm(tool_name: str, arguments: dict, verdict=None) -> str:
        req_id = f"req-{len(seen_events) + 1}"
        ev = approval_event_for(fake_server, req_id, tool_name, str(arguments), verdict)
        seen_events.append(ev)
        fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        register_approval(router, fake_server, req_id, fut)
        approval_seen.set()
        try:
            return await fut
        finally:
            router.forget(req_id)

    gate = build_permission_gate(
        interactive=False,
        mode="ask",
        policy=GuardPolicy(workspace=tmp_path),
    )
    broker = PermissionBroker.wrap(gate)
    broker.set_confirm(confirm)

    worker_done = asyncio.Event()

    async def stream_fn(m, messages, tools, options):
        has_tool_result = any(
            isinstance(message, ToolResultMessage) for message in messages
        )
        if not has_tool_result:
            msg = _assistant_msg(
                [
                    ToolCall(
                        id="tc-write-1",
                        name="write_file",
                        arguments={"path": str(tmp_path / "hello.txt")},
                    )
                ],
                stop_reason="tool_use",
            )
            yield AssistantEvent(type="done", partial=msg, reason="tool_use")
            return
        worker_done.set()
        msg = _assistant_msg([TextContent(text="write completed")], stop_reason="stop")
        yield AssistantEvent(type="done", partial=msg, reason="stop")

    rt = _make_runtime(
        tmp_path,
        model=model,
        stream_fn=stream_fn,
        mode="ask",
        broker=broker,
    )
    fake_server.runtime = rt
    chat = ChatController(rt)
    await chat.runtime.swarm.activate("approval test")
    assert chat.runtime.swarm.session is not None

    await chat.runtime.swarm.session.add_members(
        "coordinator", name="backend", brief="write hello.txt", workspace="inherit"
    )
    await asyncio.wait_for(approval_seen.wait(), timeout=2.0)

    pending = router.pending()
    assert len(pending) == 1
    assert pending[0]["agentId"] == "swarm:backend"
    assert seen_events[0]["agentId"] == "swarm:backend"

    assert router.resolve(pending[0]["requestId"], "allow")
    await asyncio.wait_for(worker_done.wait(), timeout=2.0)
    await chat.runtime.swarm.shutdown()


async def test_session_delete_trashes_swarm_dir(tmp_path: Path):
    model = _make_model()
    rt = _make_runtime(tmp_path, model=model, stream_fn=_text_reply_stream("ok"))
    chat = ChatController(rt)
    await chat.runtime.swarm.activate("trash test")

    session_path = rt.session.path
    sdir = swarm_dir(session_path)
    assert sdir.is_dir()

    mgr = SessionManager(rt)
    mgr.delete(session_path)

    assert not sdir.exists()
    trashed = session_path.parent / ".trash" / f"{session_path.stem}.swarm"
    assert trashed.is_dir()


async def test_session_switch_unmounts_swarm_and_restores_on_return(tmp_path: Path):
    model = _make_model()
    rt = _make_runtime(tmp_path, model=model, stream_fn=_text_reply_stream("ok"))
    rt._base_prompt = rt.agent.system_prompt
    chat = ChatController(rt)

    swarm_session = rt.session
    base_prompt = rt.agent.system_prompt

    await chat.runtime.swarm.activate("session switch test")
    assert chat.runtime.swarm.active
    assert SWARM_TOOL_NAMES.issubset({t.name for t in rt.agent.tools})
    assert "Swarm" in rt.agent.system_prompt

    # Switch to a plain session -> must unmount Swarm tools & prompt
    plain_path = swarm_session.path.parent / "2026-12-20-plain.jsonl"
    plain_session = Session(plain_path, cwd=tmp_path)
    plain_session.materialize()
    rt.session = plain_session

    assert not chat.runtime.swarm.active
    assert chat.runtime.swarm.session is None
    assert SWARM_TOOL_NAMES.isdisjoint({t.name for t in rt.agent.tools})
    assert rt.agent.system_prompt == base_prompt

    # Switch back to the Swarm session -> must restore Swarm tools & prompt
    await rt.switch_session(swarm_session.path)
    assert chat.runtime.swarm.active
    assert chat.runtime.swarm.session is not None
    assert SWARM_TOOL_NAMES.issubset({t.name for t in rt.agent.tools})
    assert "Swarm" in rt.agent.system_prompt


async def test_mode_switch_and_recompose_preserve_swarm_mount(tmp_path: Path):
    model = _make_model()
    rt = _make_runtime(tmp_path, model=model, stream_fn=_text_reply_stream("ok"))
    rt._base_prompt = rt.agent.system_prompt
    chat = ChatController(rt)

    await chat.runtime.swarm.activate("recompose test")
    assert chat.runtime.swarm.active
    assert SWARM_TOOL_NAMES.issubset({t.name for t in rt.agent.tools})

    # Mode change rewrites agent.system_prompt via refresh_prompt_on_mode_change()
    rt.set_mode("plan")
    assert SWARM_TOOL_NAMES.issubset({t.name for t in rt.agent.tools})
    assert chat.runtime.swarm._mounted_prompt_suffix
    assert chat.runtime.swarm._mounted_prompt_suffix in rt.agent.system_prompt
    assert rt.agent.system_prompt.count(chat.runtime.swarm._mounted_prompt_suffix) == 1

    rt.set_mode("auto")
    assert SWARM_TOOL_NAMES.issubset({t.name for t in rt.agent.tools})
    assert rt.agent.system_prompt.count(chat.runtime.swarm._mounted_prompt_suffix) == 1

    # recompose() rebuilds agent.tools and agent.system_prompt from scratch
    rt._recompose()
    tool_names = [t.name for t in rt.agent.tools]
    assert SWARM_TOOL_NAMES.issubset(set(tool_names))
    assert len(tool_names) == len(set(tool_names))
    assert chat.runtime.swarm._mounted_prompt_suffix in rt.agent.system_prompt
    assert rt.agent.system_prompt.count(chat.runtime.swarm._mounted_prompt_suffix) == 1


async def test_drain_coordinator_wake_restores_batch_when_submit_rejected(tmp_path: Path):
    model = _make_model()
    rt = _make_runtime(tmp_path, model=model, stream_fn=_text_reply_stream("ok"))
    chat = ChatController(rt)
    await chat.runtime.swarm.activate("wake retry test")
    assert chat.runtime.swarm.session is not None

    from zenagent.swarm.types import BoardMessage

    m1 = BoardMessage(seq=1, ts=1.0, author="backend", text="@coordinator first")
    m2 = BoardMessage(seq=2, ts=2.0, author="backend", text="@coordinator second")
    chat.runtime.swarm._pending_board_wakes.extend([m1, m2])

    # Force submit_swarm_turn to reject once
    import zenagent.app.swarm_wiring as sw_mod

    orig_submit = sw_mod.submit_swarm_turn
    sw_mod.submit_swarm_turn = lambda _chat, _text: False  # type: ignore[assignment]
    try:
        assert chat.runtime.swarm.drain_coordinator_wake() is False
    finally:
        sw_mod.submit_swarm_turn = orig_submit  # type: ignore[assignment]

    # Batch must be restored in order at the front of the queue
    assert [m.seq for m in chat.runtime.swarm._pending_board_wakes] == [1, 2]

    # Next drain succeeds and clears the queue
    assert chat.runtime.swarm.drain_coordinator_wake() is True
    await asyncio.wait_for(chat.wait_for_idle(), timeout=2.0)
    assert chat.runtime.swarm._pending_board_wakes == []


async def test_coordinator_wakes_on_fresh_mention_after_user_abort(tmp_path: Path):
    model = _make_model()
    coord_started = asyncio.Event()
    woke_prompts: list[str] = []
    aborted_once = False

    async def stream_fn(m, messages, tools, options):
        nonlocal aborted_once
        last_user = ""
        for message in reversed(messages):
            if isinstance(message, UserMessage):
                content = message.content
                last_user = content if isinstance(content, str) else ""
                break
        if not aborted_once and "long turn" in last_user:
            aborted_once = True
            coord_started.set()
            if options.abort is not None:
                await options.abort.wait()
            msg = _assistant_msg([TextContent(text="")], stop_reason="aborted")
            yield AssistantEvent(type="done", partial=msg, reason="aborted")
            return
        woke_prompts.append(last_user)
        msg = _assistant_msg([TextContent(text="handled")], stop_reason="stop")
        yield AssistantEvent(type="done", partial=msg, reason="stop")

    rt = _make_runtime(tmp_path, model=model, stream_fn=stream_fn)
    chat = ChatController(rt)
    await chat.runtime.swarm.activate("post-abort wake test")
    assert chat.runtime.swarm.session is not None

    await chat.submit("long turn")
    await asyncio.wait_for(coord_started.wait(), timeout=2.0)

    # Queue a board mention while Coordinator is running, then abort Coordinator
    await chat.runtime.swarm.session.post("backend", "@coordinator during abort")
    chat.abort()
    await asyncio.wait_for(chat.wait_for_idle(), timeout=2.0)

    # Turn ended with abort -> after_turn drain skipped auto-wake
    assert rt.agent.termination == "aborted"
    assert woke_prompts == []
    assert len(chat.runtime.swarm._pending_board_wakes) == 1

    # Fresh @coordinator mention arriving while idle MUST wake Coordinator
    await chat.runtime.swarm.session.post("backend", "@coordinator after abort")
    await asyncio.wait_for(chat.wait_for_idle(), timeout=2.0)

    assert len(woke_prompts) == 1
    assert "<swarm-board-event>" in woke_prompts[0]
    assert "during abort" in woke_prompts[0]
    assert "after abort" in woke_prompts[0]


async def test_swarm_command_status_and_close_argument_parsing(tmp_path: Path):
    model = _make_model()
    rt = _make_runtime(tmp_path, model=model, stream_fn=_text_reply_stream("ok"))
    chat = ChatController(rt)

    # Case-insensitive single-token status
    st = await run_swarm_command("STATUS", chat.runtime.swarm)
    assert "no active swarm" in st.lower()

    # Multi-word "close ..." is treated as an objective, not a close command
    msg = await run_swarm_command("close the race condition", chat.runtime.swarm)
    assert "activated" in msg.lower()
    assert chat.runtime.swarm.active

    # Multi-word "status ..." is also treated as an objective
    msg2 = await run_swarm_command("status page needs dark mode", chat.runtime.swarm)
    assert "added objective" in msg2.lower()
    assert chat.runtime.swarm.active

    # Exact "close --force" closes the swarm
    closed = await run_swarm_command("close --force", chat.runtime.swarm)
    assert "closed" in closed.lower()
    assert not chat.runtime.swarm.active
