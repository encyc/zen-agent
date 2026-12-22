"""Tests for SwarmSession runtime, prompts, and the 4 core Swarm AgentTools."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest

from zenagent.events import AbortToken
from zenagent.swarm.board import BoardStore
from zenagent.swarm.prompts import build_coordinator_prompt, build_worker_prompt
from zenagent.swarm.runtime import SwarmSession
from zenagent.swarm.store import SwarmStore
from zenagent.swarm.tools import build_swarm_tools
from zenagent.swarm.types import BoardMessage, MemberRecord
from zenagent.swarm.workspace import SwarmWorkspaceManager
from zenagent.types import (
    AssistantMessage,
    Message,
    TextContent,
    ToolCall,
    Usage,
    UserMessage,
)


class FakeWorkerAgent:
    """Lightweight in-memory Agent double for testing SwarmSession."""

    def __init__(
        self,
        member: MemberRecord,
        *,
        system_prompt: str,
        tools: list[Any],
        messages: list[Message],
        on_prompt: Any = None,
    ) -> None:
        self.member_name = member.name
        self.model = member.model
        self.system_prompt = system_prompt
        self.tools = list(tools)
        self._messages: list[Message] = list(messages)
        self._on_prompt = on_prompt
        self.prompts_received: list[str] = []
        self.aborted = False

    @property
    def messages(self) -> list[Message]:
        return list(self._messages)

    def abort(self) -> None:
        self.aborted = True

    async def prompt(self, text: str) -> None:
        self.prompts_received.append(text)
        now_ms = int(time.time() * 1000)
        self._messages.append(UserMessage(content=text, timestamp=now_ms))
        if self._on_prompt is not None:
            result = self._on_prompt(self, text)
            if asyncio.iscoroutine(result):
                await result
        if not (self._messages and isinstance(self._messages[-1], AssistantMessage)):
            self._messages.append(
                AssistantMessage(
                    content=[TextContent(text=f"ack:{self.member_name}:{len(self.prompts_received)}")],
                    provider="test",
                    model=self.model,
                    usage=Usage(),
                    stop_reason="stop",
                    timestamp=int(time.time() * 1000),
                )
            )


class FakeCallbacks:
    """Mock SwarmHostCallbacks capturing worker creation, wakes, and events."""

    def __init__(
        self,
        *,
        coordinator_model: str | None = "openai/gpt-5",
        coordinator_messages: list[Message] | None = None,
        read_only: bool = False,
        on_prompt: Any = None,
    ) -> None:
        self.coordinator_model = coordinator_model
        self.coordinator_messages = list(coordinator_messages or [])
        self.read_only = read_only
        self.on_prompt = on_prompt
        self.created_agents: dict[str, list[FakeWorkerAgent]] = {}
        self.coordinator_wakes: list[list[BoardMessage]] = []
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.available_models = [
            {"id": "openai/gpt-5", "name": "GPT-5", "recommended": True},
            {"id": "anthropic/claude-sonnet-4", "name": "Claude Sonnet 4", "recommended": True},
            {"id": "google/gemini-2.5-flash", "name": "Gemini 2.5 Flash", "recommended": False},
        ]

    def create_worker_agent(
        self,
        member: MemberRecord,
        *,
        system_prompt: str,
        tools: list[Any],
        messages: list[Message],
    ) -> FakeWorkerAgent:
        agent = FakeWorkerAgent(
            member,
            system_prompt=system_prompt,
            tools=tools,
            messages=messages,
            on_prompt=self.on_prompt,
        )
        self.created_agents.setdefault(member.name, []).append(agent)
        return agent

    def list_models(self, *, all: bool = False) -> list[dict[str, Any]]:
        if all:
            return list(self.available_models)
        return [m for m in self.available_models if m.get("recommended")]

    def resolve_model(self, model_spec: str) -> str:
        spec = model_spec.strip()
        for entry in self.available_models:
            if spec in (entry["id"], entry["name"]):
                return str(entry["id"])
        raise ValueError(f"Unknown model: {model_spec!r}")

    def get_coordinator_messages(self) -> list[Message]:
        return list(self.coordinator_messages)

    def get_coordinator_model(self) -> str | None:
        return self.coordinator_model

    async def on_coordinator_wake(self, messages: list[BoardMessage]) -> None:
        self.coordinator_wakes.append(list(messages))

    async def on_swarm_event(self, event_type: str, payload: dict[str, Any]) -> None:
        self.events.append((event_type, dict(payload)))

    def is_read_only(self) -> bool:
        return self.read_only


def _make_session(
    tmp_path: Path,
    callbacks: FakeCallbacks | None = None,
    *,
    swarm_id: str = "swarm-test-1",
) -> tuple[SwarmSession, FakeCallbacks]:
    cb = callbacks or FakeCallbacks()
    root = tmp_path / "swarm_data"
    store = SwarmStore(root)
    board = BoardStore(store.board_path)
    workspace_mgr = SwarmWorkspaceManager()
    session = SwarmSession(
        swarm_id=swarm_id,
        base_dir=tmp_path,
        store=store,
        board=board,
        workspace_manager=workspace_mgr,
        callbacks=cb,
    )
    return session, cb


async def _wait_until(predicate: Any, *, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("Condition not satisfied before timeout")


@pytest.mark.asyncio
async def test_add_single_homogeneous_and_sharded_members(tmp_path: Path) -> None:
    session, cb = _make_session(tmp_path)
    try:
        single = await session.add_members(
            "coordinator", name="backend", brief="Build API layer"
        )
        assert [m.name for m in single] == ["backend"]

        homog = await session.add_members(
            "coordinator", name="worker", brief="Audit module", n=3
        )
        assert [m.name for m in homog] == ["worker-1", "worker-2", "worker-3"]

        sharded = await session.add_members(
            "coordinator",
            name="shard",
            brief="Migrate tests",
            tasks=["auth", "billing"],
        )
        assert [m.name for m in sharded] == ["shard-1", "shard-2"]

        board = session.read_board(limit=20)
        texts = [m["text"] for m in board["messages"]]
        assert any("@backend" in t and "Build API layer" in t for t in texts)
        assert any("@worker-3" in t and "Audit module" in t for t in texts)
        assert any("@shard-1" in t and "auth" in t for t in texts)
        assert any("@shard-2" in t and "billing" in t for t in texts)

        # Wait for all spawned workers to finish their first turn and auto-park.
        await _wait_until(
            lambda: all(m.state == "waiting" for m in session.status_records())
        )
        assert len(cb.created_agents) == 6
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_add_inherits_caller_model_and_rejects_when_unset(tmp_path: Path) -> None:
    # Unset coordinator model must reject add without falling back to any default.
    cb_unset = FakeCallbacks(coordinator_model=None)
    session_unset, _ = _make_session(tmp_path / "unset", cb_unset)
    try:
        with pytest.raises(ValueError, match="model"):
            await session_unset.add_members(
                "coordinator", name="alpha", brief="Should fail without model"
            )
    finally:
        await session_unset.shutdown()

    # Coordinator with explicit model -> worker inherits it; helper inherits worker's model.
    cb = FakeCallbacks(coordinator_model="openai/gpt-5")
    session, _ = _make_session(tmp_path / "set", cb)
    try:
        workers = await session.add_members(
            "coordinator", name="lead", brief="Lead work"
        )
        assert workers[0].model == "openai/gpt-5"

        custom = await session.add_members(
            "coordinator",
            name="specialist",
            brief="Special work",
            model="Claude Sonnet 4",
        )
        assert custom[0].model == "anthropic/claude-sonnet-4"

        helpers = await session.add_members(
            "specialist", name="helper", brief="Subtask"
        )
        assert helpers[0].model == "anthropic/claude-sonnet-4"
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_fork_copies_sanitized_history(tmp_path: Path) -> None:
    dangling_history: list[Message] = [
        UserMessage(content="Investigate bug #42", timestamp=1000),
        AssistantMessage(
            content=[
                TextContent(text="Checking logs"),
                ToolCall(id="call_dangling_1", name="read_file", arguments={"path": "a.py"}),
            ],
            provider="openai",
            model="openai/gpt-5",
            usage=Usage(),
            stop_reason="tool_use",
            timestamp=1001,
        ),
    ]
    cb = FakeCallbacks(coordinator_messages=dangling_history)
    session, _ = _make_session(tmp_path, cb)
    try:
        forked = await session.add_members(
            "coordinator",
            name="forked",
            brief="Continue from coordinator context",
            fork="coordinator",
        )
        assert forked[0].forked_from == "coordinator"
        await _wait_until(
            lambda: all(m.state == "waiting" for m in session.status_records())
        )

        # Persisted transcript should contain the coordinator history PLUS a synthetic
        # closing ToolResultMessage for call_dangling_1.
        loaded = session.store.load_member_messages("forked")
        assert any(
            getattr(m, "tool_call_id", None) == "call_dangling_1" for m in loaded
        )
        assert any(
            isinstance(m, UserMessage) and m.content == "Investigate bug #42"
            for m in loaded
        )

        # Forking from an existing worker also works.
        forked2 = await session.add_members(
            "coordinator",
            name="forked2",
            brief="Branch off forked",
            fork="forked",
        )
        assert forked2[0].forked_from == "forked"
        await _wait_until(
            lambda: all(m.state == "waiting" for m in session.status_records())
        )
        loaded2 = session.store.load_member_messages("forked2")
        assert len(loaded2) >= len(loaded)
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_owner_permissions_and_non_cascading_kill(tmp_path: Path) -> None:
    session, _ = _make_session(tmp_path)
    try:
        await session.add_members("coordinator", name="alice", brief="Work A")
        await session.add_members("coordinator", name="bob", brief="Work B")
        await session.add_members("alice", name="alice-h", brief="Helper for alice")
        await _wait_until(
            lambda: all(m.state == "waiting" for m in session.status_records())
        )

        # Depth > 2 must fail (coordinator=0 -> alice=1 -> alice-h=2 -> too-deep=3).
        with pytest.raises(ValueError, match="depth"):
            await session.add_members("alice-h", name="too-deep", brief="Nope")

        # Worker cannot kill or switch model of peer or coordinator.
        with pytest.raises(PermissionError):
            await session.kill_member("alice", name="bob")
        with pytest.raises(PermissionError):
            await session.switch_model("alice", name="bob", model="anthropic/claude-sonnet-4")
        with pytest.raises(PermissionError):
            await session.switch_model("alice", name="coordinator", model="anthropic/claude-sonnet-4")
        with pytest.raises(PermissionError):
            await session.set_title("alice", "Hijacked")

        # Coordinator killing alice must NOT kill alice's helper.
        await session.kill_member("coordinator", name="alice")
        records = {m.name: m for m in session.status_records()}
        assert records["alice"].state == "killed"
        assert records["alice-h"].state != "killed"

        # Max alive members (12) guardrail: currently 2 alive (bob, alice-h).
        # Adding 10 more succeeds (total 12), adding 1 more fails.
        await session.add_members("coordinator", name="batch", brief="Fill", n=10)
        with pytest.raises(ValueError, match="limit"):
            await session.add_members("coordinator", name="overflow", brief="Too many")
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_swarm_wait_returns_immediately_when_missed_messages_exist(
    tmp_path: Path,
) -> None:
    session, _ = _make_session(tmp_path)
    try:
        await session.add_members("coordinator", name="worker", brief="Initial brief")
        await _wait_until(
            lambda: all(m.state == "waiting" for m in session.status_records())
        )
        old_seq = session.board.head_seq()

        # Post a message mentioning worker while we simulate worker having stale `since=old_seq`.
        posted = await session.post("coordinator", "@worker urgent update")
        assert posted.seq > old_seq

        # wait_for_board with since=old_seq must return immediately without hanging.
        msgs = await asyncio.wait_for(
            session.wait_for_board("worker", since=old_seq, mentions_only=True),
            timeout=0.5,
        )
        assert any(m.seq == posted.seq for m in msgs)
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_at_all_does_not_revive_stopped_members_but_direct_mention_does(
    tmp_path: Path,
) -> None:
    session, cb = _make_session(tmp_path)
    try:
        await session.add_members("coordinator", name="w1", brief="Task 1")
        await session.add_members("coordinator", name="w2", brief="Task 2")
        await _wait_until(
            lambda: all(m.state == "waiting" for m in session.status_records())
        )

        # Stop all -> both become stopped.
        await session.stop_all()
        assert all(m.state == "stopped" for m in session.status_records())
        w1_count_before = len(cb.created_agents["w1"])
        w2_count_before = len(cb.created_agents["w2"])

        # @all must NOT revive stopped members.
        await session.post("coordinator", "@all status check")
        await asyncio.sleep(0.05)
        records = {m.name: m for m in session.status_records()}
        assert records["w1"].state == "stopped"
        assert records["w2"].state == "stopped"
        assert len(cb.created_agents["w1"]) == w1_count_before
        assert len(cb.created_agents["w2"]) == w2_count_before

        # Direct @w1 MUST revive w1 in-place while leaving w2 stopped.
        await session.post("coordinator", "@w1 please resume your work")
        await _wait_until(
            lambda: len(cb.created_agents["w1"]) == w1_count_before + 1
            and {m.name: m for m in session.status_records()}["w1"].state == "waiting"
        )
        records = {m.name: m for m in session.status_records()}
        assert records["w2"].state == "stopped"
        assert len(cb.created_agents["w2"]) == w2_count_before
        # Revived w1 received the waking post.
        revived_agent = cb.created_agents["w1"][-1]
        assert any("please resume your work" in p for p in revived_agent.prompts_received)
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_hot_switch_model_keeps_history_and_refuses_working_member(
    tmp_path: Path,
) -> None:
    gate = asyncio.Event()
    started = asyncio.Event()

    async def slow_prompt(agent: FakeWorkerAgent, text: str) -> None:
        if agent.member_name == "busy" and len(agent.prompts_received) == 1:
            started.set()
            await gate.wait()

    cb = FakeCallbacks(on_prompt=slow_prompt)
    session, _ = _make_session(tmp_path, cb)
    try:
        await session.add_members("coordinator", name="busy", brief="Long task")
        await session.add_members("coordinator", name="grp", brief="Group work", n=2)
        await started.wait()
        await _wait_until(
            lambda: {m.name: m for m in session.status_records()}["grp-1"].state == "waiting"
            and {m.name: m for m in session.status_records()}["grp-2"].state == "waiting"
        )

        # Switching a working member must be refused.
        with pytest.raises(RuntimeError, match="working"):
            await session.switch_model(
                "coordinator", name="busy", model="anthropic/claude-sonnet-4"
            )

        # Switching a waiting group by base name succeeds, keeps history, and wakes them.
        switched = await session.switch_model(
            "coordinator", name="grp", model="anthropic/claude-sonnet-4"
        )
        assert sorted(switched) == ["grp-1", "grp-2"]
        await _wait_until(
            lambda: {m.name: m for m in session.status_records()}["grp-1"].state == "waiting"
            and len(cb.created_agents["grp-1"]) == 2
        )
        new_agent = cb.created_agents["grp-1"][-1]
        assert new_agent.model == "anthropic/claude-sonnet-4"
        # History from the first run was preserved.
        assert len(new_agent.messages) >= 4
        assert any("switched" in p.lower() for p in new_agent.prompts_received)

        # Release busy worker and test name="all" after everyone is waiting.
        gate.set()
        await _wait_until(
            lambda: all(m.state == "waiting" for m in session.status_records())
        )
        switched_all = await session.switch_model(
            "coordinator", name="all", model="google/gemini-2.5-flash"
        )
        assert set(switched_all) == {"busy", "grp-1", "grp-2"}
    finally:
        gate.set()
        await session.shutdown()


@pytest.mark.asyncio
async def test_tools_schema_and_execution(tmp_path: Path) -> None:
    session, _cb = _make_session(tmp_path)
    try:
        tools = {t.name: t for t in build_swarm_tools(session, caller="coordinator")}
        assert set(tools) == {"swarm", "post_message", "read_board", "swarm_wait"}
        assert tools["swarm_wait"].timeout_s is None

        # Validate prompts helpers produce non-empty protocol text.
        coord_prompt = build_coordinator_prompt(session)
        assert "swarm_wait" in coord_prompt and "post_message" in coord_prompt
        assert "Your Part" in coord_prompt
        assert "wakeup doorbell" in coord_prompt
        assert "#seq" in coord_prompt

        def noop_update(_res: Any) -> None:
            return None

        # 1. swarm(action="title")
        res_title = await tools["swarm"].execute(
            "c1", {"action": "title", "title": "Refactor Auth"}, None, noop_update
        )
        assert not res_title.is_error
        assert session.snapshot().title == "Refactor Auth"

        # 2. swarm(action="models")
        res_models = await tools["swarm"].execute(
            "c2", {"action": "models", "all": True}, None, noop_update
        )
        assert not res_models.is_error
        assert "google/gemini-2.5-flash" in res_models.content[0].text

        # 3. swarm(action="add")
        res_add = await tools["swarm"].execute(
            "c3",
            {"action": "add", "name": "reviewer", "brief": "Review auth diff"},
            None,
            noop_update,
        )
        assert not res_add.is_error
        assert "reviewer" in res_add.content[0].text

        worker_prompt = build_worker_prompt(
            session.status_records()[0], "Review auth diff"
        )
        assert "reviewer" in worker_prompt and "Review auth diff" in worker_prompt
        assert "[done]" in worker_prompt
        assert "wakeup doorbell" in worker_prompt

        # 4. post_message
        res_post = await tools["post_message"].execute(
            "c4", {"text": "@reviewer focus on token expiry"}, None, noop_update
        )
        assert not res_post.is_error
        post_data = json.loads(res_post.content[0].text)
        assert post_data["seq"] >= 2
        assert "reviewer" in post_data["mentions"]

        # 5. read_board (messages & status)
        res_board = await tools["read_board"].execute(
            "c5", {"since": 0, "limit": 10}, None, noop_update
        )
        assert not res_board.is_error
        board_data = json.loads(res_board.content[0].text)
        assert len(board_data["messages"]) >= 2

        res_status = await tools["read_board"].execute(
            "c6", {"status": True}, None, noop_update
        )
        assert not res_status.is_error
        status_data = json.loads(res_status.content[0].text)
        assert any(m["name"] == "reviewer" for m in status_data["members"])

        # 6. swarm_wait interrupted by interrupt_coordinator_wait
        await _wait_until(
            lambda: {m.name: m for m in session.status_records()}["reviewer"].state == "waiting"
        )
        head_before_wait = session.board.head_seq()
        wait_task = asyncio.create_task(
            tools["swarm_wait"].execute(
                "c7",
                {"since": head_before_wait, "mentions_only": True},
                None,
                noop_update,
            )
        )
        await asyncio.sleep(0.05)
        session.interrupt_coordinator_wait()
        res_wait = await asyncio.wait_for(wait_task, timeout=1.0)
        assert not res_wait.is_error
        wait_data = json.loads(res_wait.content[0].text)
        assert wait_data.get("interrupted") is True

        # 7. Invalid action returns is_error=True rather than raising
        res_bad = await tools["swarm"].execute(
            "c8", {"action": "unknown_action"}, None, noop_update
        )
        assert res_bad.is_error
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_worker_exception_posts_error_and_recovers_to_waiting(
    tmp_path: Path,
) -> None:
    async def flaky_prompt(agent: FakeWorkerAgent, _text: str) -> None:
        if len(agent.prompts_received) == 1:
            raise RuntimeError("boom in worker")

    cb = FakeCallbacks(on_prompt=flaky_prompt)
    session, _ = _make_session(tmp_path, cb)
    try:
        await session.add_members("coordinator", name="flaky", brief="Run flaky task")
        await _wait_until(
            lambda: {m.name: m for m in session.status_records()}["flaky"].state == "waiting"
        )
        board = session.read_board(limit=20)
        assert any(
            m["kind"] == "error" and "boom in worker" in m["text"]
            for m in board["messages"]
        )
        # Worker is still alive and can be woken again.
        await session.post("coordinator", "@flaky try again")
        await _wait_until(
            lambda: len(cb.created_agents["flaky"][0].prompts_received) == 2
        )
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_restart_normalizes_active_members_to_stopped_and_close_locks_swarm(
    tmp_path: Path,
) -> None:
    session, cb = _make_session(tmp_path)
    try:
        await session.add_members("coordinator", name="alpha", brief="Work")
        await _wait_until(
            lambda: {m.name: m for m in session.status_records()}["alpha"].state == "waiting"
        )
        # Simulate abrupt restart: reload SwarmSession from disk without stop_all.
        reloaded = SwarmSession(
            swarm_id="swarm-test-1",
            base_dir=tmp_path,
            store=SwarmStore(tmp_path / "swarm_data"),
            board=BoardStore(tmp_path / "swarm_data" / "board.jsonl"),
            workspace_manager=SwarmWorkspaceManager(),
            callbacks=cb,
        )
        assert reloaded.status_records()[0].state == "stopped"
        await reloaded.close()
        assert reloaded.snapshot().status == "closed"
        with pytest.raises(RuntimeError, match="closed"):
            await reloaded.add_members("coordinator", name="beta", brief="Too late")
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_worker_receives_mention_posted_before_its_own_post_during_turn(
    tmp_path: Path,
) -> None:
    """Critical #1 regression: @worker posted mid-turn before worker's own post must not be skipped."""
    in_turn = asyncio.Event()
    proceed = asyncio.Event()
    session_holder: list[SwarmSession] = []

    async def worker_prompt(agent: FakeWorkerAgent, _text: str) -> None:
        if len(agent.prompts_received) == 1:
            in_turn.set()
            await proceed.wait()
            # Worker posts its own status (seq=3) AFTER coordinator posted @worker (seq=2).
            await session_holder[0].post("worker", "Finished step 1")

    cb = FakeCallbacks(on_prompt=worker_prompt)
    session, _ = _make_session(tmp_path, cb)
    session_holder.append(session)
    try:
        await session.add_members("coordinator", name="worker", brief="Start step 1")
        await in_turn.wait()

        # Coordinator posts @worker at seq=2 while worker is still running turn 1.
        missed = await session.post("coordinator", "@worker also handle edge case X")
        assert missed.seq == 2

        proceed.set()
        # Worker finishes turn 1 (posting seq=3) and MUST immediately wake for seq=2.
        await _wait_until(
            lambda: len(cb.created_agents["worker"][0].prompts_received) >= 2
            and {m.name: m for m in session.status_records()}["worker"].state == "waiting"
        )
        second_prompt = cb.created_agents["worker"][0].prompts_received[1]
        assert "also handle edge case X" in second_prompt
    finally:
        proceed.set()
        await session.shutdown()


@pytest.mark.asyncio
async def test_worker_self_model_switch_rebuilds_agent_instead_of_mutating_model_attr(
    tmp_path: Path,
) -> None:
    """Critical #2 regression: self-switching model must rebuild agent via create_worker_agent."""
    session_holder: list[SwarmSession] = []

    async def self_switching_prompt(agent: FakeWorkerAgent, _text: str) -> None:
        if agent.model == "openai/gpt-5":
            await session_holder[0].switch_model(
                "solo", name=None, model="anthropic/claude-sonnet-4"
            )
            # Original agent's .model attribute must NOT be mutated in-place.
            assert agent.model == "openai/gpt-5"

    cb = FakeCallbacks(on_prompt=self_switching_prompt)
    session, _ = _make_session(tmp_path, cb)
    session_holder.append(session)
    try:
        await session.add_members("coordinator", name="solo", brief="Work then upgrade")
        await _wait_until(
            lambda: len(cb.created_agents.get("solo", [])) == 2
            and {m.name: m for m in session.status_records()}["solo"].state == "waiting"
        )
        first_agent, second_agent = cb.created_agents["solo"]
        assert first_agent.model == "openai/gpt-5"
        assert second_agent.model == "anthropic/claude-sonnet-4"
        assert len(second_agent.messages) >= 4
        assert any("switched" in p.lower() for p in second_agent.prompts_received)
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_kill_member_stops_worker_before_deleting_worktree(
    tmp_path: Path,
) -> None:
    """Important #3 regression: kill_member stops worker task before calling workspace cleanup."""
    order: list[str] = []
    started = asyncio.Event()
    gate = asyncio.Event()

    class TrackingWorkspaceManager(SwarmWorkspaceManager):
        async def cleanup(self, lease: Any, *, force: bool = False) -> str:
            order.append(f"cleanup:force={force}")
            return "cleaned"

    async def slow_prompt(agent: FakeWorkerAgent, _text: str) -> None:
        started.set()
        try:
            await gate.wait()
        except asyncio.CancelledError:
            order.append("worker_cancelled")
            raise

    cb = FakeCallbacks(on_prompt=slow_prompt)
    root = tmp_path / "swarm_data"
    store = SwarmStore(root)
    board = BoardStore(store.board_path)
    session = SwarmSession(
        swarm_id="swarm-kill-order",
        base_dir=tmp_path,
        store=store,
        board=board,
        workspace_manager=TrackingWorkspaceManager(),
        callbacks=cb,
    )
    try:
        await session.add_members("coordinator", name="runner", brief="Run forever")
        await started.wait()
        await session.kill_member("coordinator", name="runner", force=True)
        assert order[0] == "worker_cancelled"
        assert order[1] == "cleanup:force=True"
    finally:
        gate.set()
        await session.shutdown()


@pytest.mark.asyncio
async def test_wait_for_board_single_turn_abort_does_not_poison_member_cancel_event(
    tmp_path: Path,
) -> None:
    """Minor #4 regression: aborting one swarm_wait must not poison subsequent waits."""
    session, _ = _make_session(tmp_path)
    try:
        await session.add_members("coordinator", name="w", brief="Init")
        await _wait_until(
            lambda: {m.name: m for m in session.status_records()}["w"].state == "waiting"
        )
        head = session.board.head_seq()

        # Abort one wait_for_board call.
        token = AbortToken()
        wait_task = asyncio.create_task(
            session.wait_for_board("w", since=head, mentions_only=True, abort=token)
        )
        await asyncio.sleep(0.03)
        token.abort()
        res1 = await asyncio.wait_for(wait_task, timeout=0.5)
        assert res1 == []

        # A subsequent wait_for_board without abort must still block and wake on @w.
        wait_task2 = asyncio.create_task(
            session.wait_for_board("w", since=head, mentions_only=True)
        )
        await asyncio.sleep(0.03)
        assert not wait_task2.done()
        posted = await session.post("coordinator", "@w still alive")
        res2 = await asyncio.wait_for(wait_task2, timeout=0.5)
        assert any(m.seq == posted.seq for m in res2)
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_worker_provider_error_stop_reason_posts_error_and_wakes_coordinator(
    tmp_path: Path,
) -> None:
    """When Agent.prompt ends with AssistantMessage(stop_reason='error'), post error & wake owner."""

    def on_prompt(agent: FakeWorkerAgent, _text: str) -> None:
        agent._messages.append(
            AssistantMessage(
                content=[],
                provider="deepseek",
                model=agent.model,
                usage=Usage(),
                stop_reason="error",
                timestamp=1,
                error_message="402 Payment Required: Insufficient Balance",
            )
        )

    session, cb = _make_session(tmp_path, FakeCallbacks(on_prompt=on_prompt))
    try:
        await session.add_members("coordinator", name="rev", brief="Review code")
        await _wait_until(
            lambda: any(m.kind == "error" and m.author == "rev" for m in session.board.read(limit=20))
        )
        err_posts = [m for m in session.board.read(limit=20) if m.kind == "error"]
        assert len(err_posts) == 1
        assert "402 Payment Required" in err_posts[0].text
        assert "coordinator" in err_posts[0].mentions
        assert any(
            m.seq == err_posts[0].seq
            for batch in cb.coordinator_wakes
            for m in batch
        )
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_worker_final_text_auto_posts_done_when_post_message_skipped(
    tmp_path: Path,
) -> None:
    """If a worker finishes with text output without calling post_message, auto-post @owner [done]."""

    def on_prompt(agent: FakeWorkerAgent, _text: str) -> None:
        agent._messages.append(
            AssistantMessage(
                content=[TextContent(text="All 3 modules audited; zero critical findings.")],
                provider="test",
                model=agent.model,
                usage=Usage(),
                stop_reason="stop",
                timestamp=1,
            )
        )

    session, cb = _make_session(tmp_path, FakeCallbacks(on_prompt=on_prompt))
    try:
        await session.add_members("coordinator", name="auditor", brief="Audit modules")
        await _wait_until(
            lambda: any(
                m.author == "auditor" and "[done]" in m.text
                for m in session.board.read(limit=20)
            )
        )
        done_posts = [m for m in session.board.read(limit=20) if m.author == "auditor"]
        assert len(done_posts) == 1
        assert "All 3 modules audited" in done_posts[0].text
        assert "coordinator" in done_posts[0].mentions
        assert any(
            m.seq == done_posts[0].seq
            for batch in cb.coordinator_wakes
            for m in batch
        )
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_brief_mentions_only_target_member_even_if_body_contains_at_all(
    tmp_path: Path,
) -> None:
    """A brief mentioning `@all` in prose must NOT wake unrelated workers."""
    seen_prompts: dict[str, list[str]] = {"a": [], "b": []}

    def on_prompt(agent: FakeWorkerAgent, text: str) -> None:
        if agent.member_name in seen_prompts:
            seen_prompts[agent.member_name].append(text)

    session, _ = _make_session(tmp_path, FakeCallbacks(on_prompt=on_prompt))
    try:
        await session.add_members("coordinator", name="a", brief="Do task A")
        await _wait_until(
            lambda: {m.name: m for m in session.status_records()}["a"].state == "waiting"
        )
        await session.add_members(
            "coordinator",
            name="b",
            brief="Audit how @all and @coordinator wakeups work in runtime.py",
        )
        await _wait_until(
            lambda: {m.name: m for m in session.status_records()}["b"].state == "waiting"
        )
        await asyncio.sleep(0.05)
        brief_b = [m for m in session.board.read(limit=20) if m.kind == "brief"][-1]
        assert brief_b.mentions == ("b",)
        # Worker `a` must NOT have been woken by worker `b`'s brief.
        assert len(seen_prompts["a"]) == 1
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_resume_members_revives_stopped_workers_and_strips_trailing_error_turn(
    tmp_path: Path,
) -> None:
    """`swarm(action='resume')` revives stopped workers with cleaned history."""
    call_count = 0
    seen_histories: list[list[Any]] = []

    def on_prompt(agent: FakeWorkerAgent, _text: str) -> None:
        nonlocal call_count
        call_count += 1
        seen_histories.append(list(agent.messages))
        if call_count == 1:
            agent._messages.append(
                AssistantMessage(
                    content=[],
                    provider="deepseek",
                    model=agent.model,
                    usage=Usage(),
                    stop_reason="error",
                    timestamp=1,
                    error_message="402 Payment Required",
                )
            )
        else:
            agent._messages.append(
                AssistantMessage(
                    content=[TextContent(text="Resumed and completed report.")],
                    provider="test",
                    model=agent.model,
                    usage=Usage(),
                    stop_reason="stop",
                    timestamp=2,
                )
            )

    session, _ = _make_session(tmp_path, FakeCallbacks(on_prompt=on_prompt))
    try:
        await session.add_members("coordinator", name="w1", brief="Write report")
        await _wait_until(
            lambda: any(m.kind == "error" for m in session.board.read(limit=20))
        )
        await session.stop_all()
        assert session.state.members["w1"].state == "stopped"

        tools = {t.name: t for t in build_swarm_tools(session, caller="coordinator")}
        res = await tools["swarm"].execute(
            "c-resume", {"action": "resume"}, None, lambda _r: None
        )
        assert not res.is_error
        assert json.loads(res.content[0].text)["resumed"] == ["w1"]

        await _wait_until(
            lambda: any(
                m.author == "w1" and "[done]" in m.text
                for m in session.board.read(limit=20)
            )
        )
        # Trailing empty error AssistantMessage must have been stripped before resuming.
        resumed_initial_history = seen_histories[-1]
        assert not any(
            isinstance(m, AssistantMessage) and m.stop_reason == "error" and not m.content
            for m in resumed_initial_history[:-1]
        )
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_stall_monitor_nudges_coordinator_and_respects_alert_cap(
    tmp_path: Path,
) -> None:
    """Zero-token deterministic stall monitor nudges @coordinator and caps alerts."""
    store = SwarmStore(tmp_path / "swarm")
    board = BoardStore(tmp_path / "swarm" / "board.jsonl")
    cb = FakeCallbacks()
    session = SwarmSession(
        swarm_id="swarm-stall-1",
        base_dir=tmp_path,
        store=store,
        board=board,
        workspace_manager=SwarmWorkspaceManager(),
        callbacks=cb,
        stall_check_interval_s=0.04,
        stall_max_alerts=2,
    )
    try:
        await session.add_members("coordinator", name="w1", brief="Do quick step")
        await _wait_until(
            lambda: sum(
                1 for m in session.board.read(limit=50) if "[stall]" in m.text
            )
            >= 2,
            timeout=1.5,
        )
        # Wait extra intervals to confirm alert cap (max 2) is respected.
        await asyncio.sleep(0.15)
        stalls = [m for m in session.board.read(limit=50) if "[stall]" in m.text]
        assert len(stalls) == 2
        assert all(m.kind == "system" and "coordinator" in m.mentions for m in stalls)
        assert any(
            m.seq == stalls[0].seq
            for batch in cb.coordinator_wakes
            for m in batch
        )
    finally:
        await session.shutdown()


@pytest.mark.asyncio
async def test_stall_monitor_stays_silent_after_coordinator_done(
    tmp_path: Path,
) -> None:
    """Once coordinator posts [done], stall monitor goes quiet without alerting."""
    store = SwarmStore(tmp_path / "swarm")
    board = BoardStore(tmp_path / "swarm" / "board.jsonl")
    cb = FakeCallbacks()
    session = SwarmSession(
        swarm_id="swarm-stall-done",
        base_dir=tmp_path,
        store=store,
        board=board,
        workspace_manager=SwarmWorkspaceManager(),
        callbacks=cb,
        stall_check_interval_s=0.04,
        stall_max_alerts=3,
    )
    try:
        await session.add_members("coordinator", name="w1", brief="Finish work")
        await _wait_until(
            lambda: {m.name: m for m in session.status_records()}["w1"].state == "waiting"
        )
        await session.post("coordinator", "[done] All deliverables verified.")
        await asyncio.sleep(0.16)
        stalls = [m for m in session.board.read(limit=50) if "[stall]" in m.text]
        assert stalls == []
    finally:
        await session.shutdown()
