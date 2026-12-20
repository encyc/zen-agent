"""RPC protocol, live event streaming, slot pool protection, and host shutdown tests for Coding Swarm."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

from zenagent.agent import Agent
from zenagent.agent.session import Session
from zenagent.app.chat import ChatController
from zenagent.app.commands.registry import AppServices, build_default_commands
from zenagent.app.models import ModelManager
from zenagent.app.permissions import PermissionBroker, build_permission_gate
from zenagent.app.runtime.bootstrap import PreparedFrontend
from zenagent.app.runtime.core import Runtime, RuntimeOptions
from zenagent.app.safety import GuardPolicy
from zenagent.app.sessions.manager import SessionManager
from zenagent.cli.rpc.host import RpcHost
from zenagent.cli.rpc.ops_swarm import attach_host_swarm_listener
from zenagent.cli.rpc.slot import RuntimeSlot
from zenagent.cli.rpc.slot_pool import (
    WARM_S,
    _idle_since,
    _slot_has_running_swarm,
    sweep_idle_slots,
)
from zenagent.config import ContextGuard
from zenagent.events import AssistantEvent
from zenagent.providers.catalog import CompatFlags, Cost, Model, ProviderConfig
from zenagent.swarm.store import SwarmStore, swarm_dir
from zenagent.types import AssistantMessage, TextContent, Usage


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


def _static_stream(reply: str = "ok"):
    async def stream_fn(_model: Any, _messages: Any, _tools: Any, _options: Any):
        partial = AssistantMessage(
            content=[],
            provider="demo",
            model="demo-model",
            usage=Usage(),
            stop_reason="pending",
            timestamp=1,
        )
        yield AssistantEvent(type="start", partial=partial)
        block = TextContent(text=reply)
        partial.content.append(block)
        yield AssistantEvent(
            type="text_delta", partial=partial, content_index=0, delta=reply
        )
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    return stream_fn


def _blocking_stream(started: asyncio.Event, release: asyncio.Event):
    async def stream_fn(_model: Any, _messages: Any, _tools: Any, _options: Any):
        started.set()
        await release.wait()
        partial = AssistantMessage(
            content=[TextContent(text="done")],
            provider="demo",
            model="demo-model",
            usage=Usage(),
            stop_reason="stop",
            timestamp=1,
        )
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    return stream_fn


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test User")
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-m", "initial")
    return path


def _make_slot(
    root: Path,
    *,
    session_name: str = "s1.jsonl",
    stream_fn: Any = None,
    writes: list[dict[str, Any]],
    key: str | None = None,
) -> RuntimeSlot:
    model = _make_model()
    sessions_dir = root / ".sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    session = Session(sessions_dir / session_name, cwd=root)
    session.materialize()

    gate = build_permission_gate(
        interactive=False,
        mode="ask",
        policy=GuardPolicy(workspace=root),
    )
    broker = PermissionBroker.wrap(gate)

    runtime = Runtime()
    runtime.cwd = root
    runtime.root = root
    runtime.model = model
    runtime._mode = "ask"
    runtime.guard = ContextGuard(context_window=64000, api="openai-completions")
    runtime.catalog = {
        "demo": ProviderConfig(
            id="demo",
            name="demo",
            base_url="https://example.invalid/v1",
            api_key_env="DEMO_API_KEY",
            adapter=model.api,
            models=[model],
        )
    }
    runtime.gate = broker
    runtime._base_tools = []
    runtime._custom_tools = []
    runtime.agent = Agent(
        model=model,
        system_prompt="You are a coding assistant.",
        tools=[],
        api_key="test-key",
        stream_fn=stream_fn or _static_stream(),
        before_tool_call=broker.before_tool_call,
    )
    runtime._session = session

    chat = ChatController(runtime)
    runtime.swarm.attach_chat(chat)
    services = AppServices(
        runtime=runtime,
        chat=chat,
        models=ModelManager(runtime),
        sessions=SessionManager(runtime),
    )
    prepared = PreparedFrontend(
        runtime=runtime,
        broker=broker,
        chat=chat,
        services=services,
        commands=build_default_commands(services),
    )

    def _collect(line: str) -> None:
        writes.append(json.loads(line))

    return RuntimeSlot.adopt(prepared, write_line=_collect, key=key)


def _make_host(
    slot: RuntimeSlot,
    *,
    writes: list[dict[str, Any]],
) -> RpcHost:
    def _collect(line: str) -> None:
        writes.append(json.loads(line))

    return RpcHost(
        initial=slot,
        options=RuntimeOptions(root=slot.root),
        read_line=None,
        write_line=_collect,
    )


def _find_result(writes: list[dict[str, Any]], request_id: str) -> dict[str, Any]:
    for frame in writes:
        if frame.get("id") == request_id:
            return frame
    raise AssertionError(f"missing result frame for id={request_id!r}")


def _swarm_events(writes: list[dict[str, Any]], event_type: str) -> list[dict[str, Any]]:
    return [
        frame
        for frame in writes
        if frame.get("type") == "event"
        and isinstance(frame.get("event"), dict)
        and frame["event"].get("type") == event_type
    ]


async def test_rpc_swarm_snapshot_post_and_events(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    writes: list[dict[str, Any]] = []
    slot = _make_slot(repo, writes=writes)
    host = _make_host(slot, writes=writes)

    try:
        # Before activation, swarm_snapshot returns snapshot=None
        await host._handle_line(json.dumps({"type": "swarm_snapshot", "id": "s0"}))
        res0 = _find_result(writes, "s0")
        assert res0["type"] == "result" and res0["ok"] is True
        assert res0["snapshot"] is None

        # Activate swarm and spawn a worker
        await slot.runtime.swarm.activate("Build RPC layer")
        assert slot.runtime.swarm.session is not None
        await slot.runtime.swarm.session.add_members(
            "coordinator",
            name="backend",
            brief="Implement RPC handlers",
            workspace="inherit",
        )
        await asyncio.sleep(0.05)
        writes.clear()

        # Post via RPC swarm_post
        await host._handle_line(
            json.dumps(
                {
                    "type": "swarm_post",
                    "id": "p1",
                    "text": "@backend please check edge cases",
                }
            )
        )
        post_res = _find_result(writes, "p1")
        assert post_res["ok"] is True
        assert post_res["message"]["author"] == "user"
        assert "backend" in post_res["message"]["mentions"]

        # Verify swarm_board_message event was pushed with session_path
        board_events = _swarm_events(writes, "swarm_board_message")
        assert board_events
        assert board_events[0]["event"]["session_path"] == slot.session_path
        assert board_events[0]["event"]["author"] == "user"

        # Fetch full snapshot via RPC
        await host._handle_line(json.dumps({"type": "swarm_snapshot", "id": "s1"}))
        snap = _find_result(writes, "s1")["snapshot"]
        assert snap is not None and snap["status"] == "active"
        assert any(m["name"] == "backend" for m in snap["members"])
        assert any(m["author"] == "user" for m in snap["messages"])

        # Fetch member transcript via RPC
        await asyncio.sleep(0.05)
        await host._handle_line(
            json.dumps(
                {"type": "swarm_member_transcript", "id": "t1", "name": "backend"}
            )
        )
        tr_res = _find_result(writes, "t1")
        assert tr_res["ok"] is True and tr_res["available"] is True
        assert tr_res["name"] == "backend" and tr_res["total"] >= 1
    finally:
        await host.close()


async def test_rpc_swarm_action_kill_dirty_returns_confirmation_required(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path / "repo")
    writes: list[dict[str, Any]] = []
    slot = _make_slot(repo, writes=writes)
    host = _make_host(slot, writes=writes)

    try:
        await slot.runtime.swarm.activate("Worktree dirty check")
        assert slot.runtime.swarm.session is not None
        records = await slot.runtime.swarm.session.add_members(
            "coordinator",
            name="worker1",
            brief="Edit files in worktree",
            workspace="share",
        )
        await asyncio.sleep(0.05)
        wt_path = Path(records[0].worktree_path)
        assert wt_path.is_dir()

        # Make the worktree dirty
        (wt_path / "uncommitted.py").write_text("x = 1\n", encoding="utf-8")

        # Kill without force -> structured confirmation response
        await host._handle_line(
            json.dumps(
                {
                    "type": "swarm_action",
                    "id": "k1",
                    "action": "kill_member",
                    "name": "worker1",
                    "force": False,
                }
            )
        )
        res1 = next(f for f in writes if f.get("id") == "k1")
        assert res1["type"] == "result"
        assert res1["ok"] is False
        assert res1["dirty"] is True
        assert "uncommitted.py" in res1["changed_files"]
        assert wt_path.is_dir()
        assert slot.runtime.swarm.session.state.members["worker1"].state != "killed"

        # Kill with force=True -> succeeds and removes worktree
        await host._handle_line(
            json.dumps(
                {
                    "type": "swarm_action",
                    "id": "k2",
                    "action": "kill_member",
                    "name": "worker1",
                    "force": True,
                }
            )
        )
        res2 = next(f for f in writes if f.get("id") == "k2")
        assert res2["type"] == "result"
        assert res2["ok"] is True
        assert slot.runtime.swarm.session.state.members["worker1"].state == "killed"
        assert not wt_path.exists()
    finally:
        await host.close()


async def test_slot_pool_protects_slot_with_running_swarm(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    started = asyncio.Event()
    release = asyncio.Event()
    writes: list[dict[str, Any]] = []

    slot_a = _make_slot(
        repo,
        session_name="a.jsonl",
        stream_fn=_blocking_stream(started, release),
        writes=writes,
        key="proj",
    )
    slot_b = _make_slot(
        repo,
        session_name="b.jsonl",
        writes=writes,
        key="proj#2",
    )
    host = _make_host(slot_a, writes=writes)

    async def _build_b(key: str) -> RuntimeSlot:
        slot_b.key = key
        return slot_b

    await host.slots.spawn(base=slot_a.project_key, build=_build_b)
    # Switch active slot to slot_b so slot_a is unclaimed
    host.slots.activate(slot_b)

    try:
        await slot_a.runtime.swarm.activate("Background swarm")
        assert slot_a.runtime.swarm.session is not None
        await slot_a.runtime.swarm.session.add_members(
            "coordinator",
            name="builder",
            brief="Run long task",
            workspace="inherit",
        )
        await asyncio.wait_for(started.wait(), timeout=2.0)

        assert _slot_has_running_swarm(slot_a) is True

        # Sweep at t=0 and t=WARM_S+100: slot_a must NOT be reaped while worker is working
        _idle_since.clear()
        assert await sweep_idle_slots(host, now=0.0) == 0
        assert await sweep_idle_slots(host, now=WARM_S + 100.0) == 0
        assert slot_a.key in host.slots

        # Let worker finish -> enters waiting (no working members)
        release.set()
        for _ in range(50):
            if not _slot_has_running_swarm(slot_a):
                break
            await asyncio.sleep(0.02)
        assert _slot_has_running_swarm(slot_a) is False

        # Now idle sweep starts clock at t=2000 and reaps after WARM_S
        slot_a_session_path = slot_a.runtime.session.path
        assert await sweep_idle_slots(host, now=2000.0) == 0
        assert await sweep_idle_slots(host, now=2000.0 + WARM_S + 1.0) == 1
        assert slot_a.key not in host.slots

        # Reaping a waiting swarm slot must shut down its worker tasks and persist stopped state
        assert not slot_a.runtime.swarm.session._tasks
        persisted = SwarmStore(swarm_dir(slot_a_session_path)).load_state()
        assert persisted is not None
        assert persisted.members["builder"].state == "stopped"
    finally:
        release.set()
        _idle_since.clear()
        await host.close()


async def test_slot_key_reuse_preserves_swarm_event_streaming(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    writes: list[dict[str, Any]] = []

    slot_a = _make_slot(repo, session_name="a.jsonl", writes=writes)
    slot_b = _make_slot(repo, session_name="b.jsonl", writes=writes)
    host = _make_host(slot_a, writes=writes)

    async def _build_b(key: str) -> RuntimeSlot:
        slot_b.key = key
        return slot_b

    await host.slots.spawn(base=slot_a.project_key, build=_build_b)
    host.slots.activate(slot_b)

    try:
        reused_key = slot_a.key
        # Drop slot_a -> closes slot_a and frees its registry key
        await host.slots.drop(reused_key)
        assert reused_key not in host.slots

        # Spawn slot_c reusing the exact same slot key
        slot_c = _make_slot(repo, session_name="c.jsonl", writes=writes)

        async def _build_c(key: str) -> RuntimeSlot:
            slot_c.key = key
            return slot_c

        spawned = await host.slots.spawn(base=slot_a.project_key, build=_build_c)
        assert spawned is slot_c
        assert slot_c.key == reused_key
        attach_host_swarm_listener(host, slot_c)

        writes.clear()
        await slot_c.runtime.swarm.activate("Reused key swarm")
        assert slot_c.runtime.swarm.session is not None
        await slot_c.runtime.swarm.session.post("user", "hello reused slot")

        board_events = _swarm_events(writes, "swarm_board_message")
        assert board_events
        assert board_events[-1]["event"]["session_path"] == slot_c.session_path
        assert board_events[-1]["event"]["text"] == "hello reused slot"

        # Payload keys must not clobber reserved event type or session_path
        writes.clear()
        await slot_c.runtime.swarm.on_swarm_event(
            "swarm_member_stream",
            {"type": "clobber", "session_path": "/wrong", "delta": "hi"},
        )
        stream_events = _swarm_events(writes, "swarm_member_stream")
        assert len(stream_events) == 1
        assert stream_events[0]["event"]["type"] == "swarm_member_stream"
        assert stream_events[0]["event"]["session_path"] == slot_c.session_path
        assert stream_events[0]["event"]["delta"] == "hi"
    finally:
        await host.close()


async def test_rpc_host_close_shuts_down_active_swarms(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    started = asyncio.Event()
    release = asyncio.Event()
    writes: list[dict[str, Any]] = []

    slot = _make_slot(
        repo,
        session_name="close_test.jsonl",
        stream_fn=_blocking_stream(started, release),
        writes=writes,
    )
    host = _make_host(slot, writes=writes)
    session_path = slot.runtime.session.path

    await slot.runtime.swarm.activate("Shutdown test")
    assert slot.runtime.swarm.session is not None
    await slot.runtime.swarm.session.add_members(
        "coordinator",
        name="runner",
        brief="Long running work",
        workspace="inherit",
    )
    await asyncio.wait_for(started.wait(), timeout=2.0)
    assert slot.runtime.swarm.session.state.members["runner"].state == "working"

    # Closing the host must gracefully shut down active swarms and persist stopped state
    await host.close()

    persisted = SwarmStore(swarm_dir(session_path)).load_state()
    assert persisted is not None
    assert persisted.status == "active"
    assert persisted.members["runner"].state == "stopped"
