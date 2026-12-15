"""Milestone 1B tests: semantic loop guard, mid-run compaction, goal hard budgets,
and isolated Git worktree subagent execution."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from zenagent.agent.agent import Agent
from zenagent.agent.guard import RunawayDetector
from zenagent.agent.loop import AgentConfig, AgentState, agent_loop
from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.agent.session import Session
from zenagent.app.commands.compact import _render_transcript, compact_in_run
from zenagent.app.goal.state import (
    GoalController,
    GoalLimits,
    GoalTurnContext,
    GoalVerdict,
)
from zenagent.events import AssistantEvent
from zenagent.providers.catalog import CompatFlags, Cost, Model
from zenagent.subagent.config import SubagentRuntimeConfig
from zenagent.subagent.tools import build_subagent_tools
from zenagent.subagent.worktree import (
    create_isolated_worktree,
    finalize_isolated_worktree,
)
from zenagent.tools import base_tools
from zenagent.types import (
    AssistantMessage,
    TextContent,
    ToolCall,
    ToolResultMessage,
    Usage,
    UserMessage,
)


def _dummy_model(window: int = 1000) -> Model:
    return Model(
        id="test-model",
        provider="test",
        api="openai-completions",
        base_url="http://localhost",
        context_window=window,
        max_tokens=256,
        reasoning=False,
        cost=Cost(),
        compat=CompatFlags(),
    )


def _assistant(
    content: list,
    *,
    stop_reason: str = "stop",
    usage: Usage | None = None,
) -> AssistantMessage:
    return AssistantMessage(
        content=content,
        provider="test",
        model="test-model",
        usage=usage or Usage(),
        stop_reason=stop_reason,  # type: ignore[arg-type]
        timestamp=1,
    )


def _stream_sequence(replies: list[AssistantMessage]):
    it = iter(replies)

    async def stream_fn(model, messages, tools, options):
        msg = next(it)
        yield AssistantEvent(type="start", partial=msg)
        yield AssistantEvent(type="done", partial=msg)

    return stream_fn


# -- 1B-1: Semantic loop guard ------------------------------------------------


def test_runaway_detector_catches_period2_oscillation():
    det = RunawayDetector(threshold=4)
    a = [ToolCall(id="1", name="edit_file", arguments={"path": "a.py", "old": "x", "new": "y"})]
    b = [ToolCall(id="2", name="bash", arguments={"command": "pytest"})]

    reason = None
    for i in range(10):
        reason = det.observe(a if i % 2 == 0 else b)
        if reason is not None:
            break
    assert reason is not None
    assert "oscillating loop" in reason


def test_runaway_detector_catches_repeated_normalized_tool_errors():
    det = RunawayDetector(threshold=3)

    @dataclass
    class _Outcome:
        call: ToolCall
        result: ToolResultAgent

    reason = None
    for attempt in range(1, 5):
        call = ToolCall(
            id=str(attempt),
            name="bash",
            arguments={"command": f"pytest -k case_{attempt}"},
        )
        # Different line numbers/timings each attempt, same underlying error.
        res = ToolResultAgent(
            content=[
                TextContent(
                    text=f"exit code: 1\nAssertionError at line {attempt * 10} in 0.{attempt}s"
                )
            ],
            details={"exit_code": 1},
            is_error=False,
        )
        reason = det.observe([call], outcomes=[_Outcome(call=call, result=res)])
        if reason is not None:
            break
    assert reason is not None
    assert "repeated error in bash" in reason


# -- 1B-2: Mid-run compaction & toolResult preservation -----------------------


def test_render_transcript_preserves_clipped_tool_errors_and_results():
    msgs = [
        UserMessage(content="fix tests", timestamp=1),
        ToolResultMessage(
            tool_call_id="c1",
            tool_name="bash",
            content=[TextContent(text="AssertionError: expected 42 got 0")],
            is_error=True,
            timestamp=2,
        ),
        ToolResultMessage(
            tool_call_id="c2",
            tool_name="read_file",
            content=[TextContent(text="def answer(): return 0")],
            is_error=False,
            timestamp=3,
        ),
    ]
    rendered = _render_transcript(msgs)
    assert "## tool_error (bash)" in rendered
    assert "AssertionError: expected 42 got 0" in rendered
    assert "## tool_result (read_file)" in rendered
    assert "def answer(): return 0" in rendered


async def test_agent_loop_invokes_mid_run_compaction_between_turns():
    seen_lengths: list[int] = []

    async def echo_exec(call_id, args, abort, on_update=None):
        return ToolResultAgent(content=[TextContent(text="ok")])

    echo_tool = AgentTool(
        name="echo",
        description="echo",
        parameters={"type": "object", "properties": {}},
        execute=echo_exec,
    )

    replies = [
        _assistant(
            [ToolCall(id="t1", name="echo", arguments={})],
            stop_reason="tool_use",
            usage=Usage(input=900, output=10),
        ),
        _assistant(
            [TextContent(text="all done")],
            stop_reason="stop",
            usage=Usage(input=120, output=10),
        ),
    ]
    it = iter(replies)

    async def stream_fn(model, messages, tools, options):
        seen_lengths.append(len(messages))
        msg = next(it)
        yield AssistantEvent(type="start", partial=msg)
        yield AssistantEvent(type="done", partial=msg)

    compacted_called = 0

    async def fake_compact(messages, usage):
        nonlocal compacted_called
        compacted_called += 1
        return [UserMessage(content="[compacted summary]", timestamp=99)]

    state = AgentState()
    config = AgentConfig(
        model=_dummy_model(1000),
        system_prompt="sys",
        tools=[echo_tool],
        stream_fn=stream_fn,
        compact_context=fake_compact,
    )
    async for _ in agent_loop("start", state, config):
        pass

    assert compacted_called == 1
    # Turn 1 saw [system, user]; Turn 2 saw [system, compacted_summary]
    assert seen_lengths == [2, 2]
    assert state.messages[0].content == "[compacted summary]"


async def test_compact_in_run_persists_compaction_boundary(tmp_path):
    session = Session(tmp_path / "s.jsonl")
    model = _dummy_model(1000)
    summary_reply = _assistant([TextContent(text="Summary: fixed bug in foo.py")])
    agent = Agent(
        model=model,
        system_prompt="sys",
        stream_fn=_stream_sequence([summary_reply]),
    )
    messages = [
        UserMessage(content="turn 1 " + "x" * 200, timestamp=1),
        _assistant([TextContent(text="reply 1 " + "y" * 200)]),
        UserMessage(content="turn 2", timestamp=2),
    ]
    compacted = await compact_in_run(
        messages,
        Usage(input=900, output=20),
        agent=agent,
        session=session,
        threshold=0.85,
        keep_recent_tokens=10,
    )
    assert compacted is not None
    assert "Summary: fixed bug in foo.py" in str(compacted[0].content)
    assert '"auto_mid_run"' in session.path.read_text(encoding="utf-8")


# -- 1B-3: Goal hard budget ceilings ------------------------------------------


class _AlwaysNotMet:
    async def verify(self, goal, ctx):
        return GoalVerdict("not_met", "still failing", tokens=50)


async def test_goal_controller_enforces_hard_budgets_when_configured(tmp_path):
    session = Session(tmp_path / "goal.jsonl")
    controller = GoalController(
        limits=GoalLimits(max_turns=2),
        verifier=_AlwaysNotMet(),
    )
    controller.bind_session(session)
    controller.set("ship feature")

    ctx = GoalTurnContext(
        messages=[],
        auto=True,
        tool_calls=1,
        termination="stop",
        tokens_delta=100,
        subagent_tokens_delta=0,
        elapsed_s=1.0,
        user_queued=False,
    )
    d1 = await controller.after_turn(ctx)
    assert d1.action == "continue"

    d2 = await controller.after_turn(ctx)
    assert d2.action == "stop"
    assert d2.status == "budget_limited"
    assert "turn budget reached" in d2.reason


def test_goal_limits_reads_env_ceilings(monkeypatch):
    monkeypatch.setenv("ZENAGENT_GOAL_MAX_TURNS", "7")
    monkeypatch.setenv("ZENAGENT_GOAL_MAX_TOKENS", "50000")
    monkeypatch.setenv("ZENAGENT_GOAL_MAX_WALL_S", "120.5")
    limits = GoalLimits.from_limits(
        SimpleNamespace(goal_check_timeout_s=300, goal_verifier_max_tokens=512)  # type: ignore[arg-type]
    )
    assert limits.max_turns == 7
    assert limits.max_tokens == 50000
    assert limits.max_wall_seconds == 120.5


# -- 1B-4: Subagent isolated Git worktree -------------------------------------


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True, env=env)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(repo), check=True, capture_output=True, env=env)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True, env=env)
    return repo


def _remove_worktree(repo: Path, wt_path: Path) -> None:
    subprocess.run(
        ["git", "worktree", "remove", "--force", str(wt_path)],
        cwd=str(repo),
        check=False,
        capture_output=True,
    )


async def test_isolated_worktree_cleans_up_when_clean_and_preserves_branch_when_dirty(
    tmp_path,
):
    repo = _init_repo(tmp_path)

    # Clean run -> automatically removed.
    clean_lease = await create_isolated_worktree(repo, label="inspect")
    assert clean_lease.path.is_dir()
    settled_clean = await finalize_isolated_worktree(clean_lease)
    assert settled_clean.kept is False
    assert not clean_lease.path.exists()

    # Dirty run -> promoted to named branch and preserved; parent repo untouched.
    dirty_lease = await create_isolated_worktree(repo, label="refactor")
    (dirty_lease.path / "app.py").write_text("x = 2\n", encoding="utf-8")
    settled_dirty = await finalize_isolated_worktree(dirty_lease)
    try:
        assert settled_dirty.kept is True
        assert settled_dirty.branch is not None
        assert settled_dirty.branch.startswith("zenagent/subagent/refactor-")
        assert "app.py" in settled_dirty.changed_files
        assert (repo / "app.py").read_text(encoding="utf-8") == "x = 1\n"
    finally:
        _remove_worktree(repo, dirty_lease.path)


async def test_task_tool_worktree_isolates_child_edits_from_parent_repo(tmp_path):
    repo = _init_repo(tmp_path)
    ask_stub = AgentTool(
        name="ask",
        description="ask",
        parameters={"type": "object", "properties": {}},
        execute=lambda *a, **kw: None,  # type: ignore[arg-type,return-value]
    )
    replies = [
        _assistant(
            [
                ToolCall(
                    id="w1",
                    name="write_file",
                    arguments={"path": "new_feature.py", "content": "ok = True\n"},
                )
            ],
            stop_reason="tool_use",
        ),
        _assistant([TextContent(text="wrote new_feature.py")]),
    ]
    subagent_tool = build_subagent_tools(
        model=_dummy_model(),
        base_tools=base_tools(ask_stub, cwd=repo),
        stream_fn=_stream_sequence(replies),
        get_config=lambda: SubagentRuntimeConfig(),
        mode="auto",
        cwd=repo,
        rebind_tools=lambda active, wt_cwd: base_tools(ask_stub, cwd=wt_cwd),
    ).subagent
    res = await subagent_tool.execute(
        "call_wt",
        {"prompt": "add feature", "name": "FeatChild", "worktree": True},
        None,
    )
    assert not res.is_error
    assert not (repo / "new_feature.py").exists()
    wt_path = Path(str(res.details["worktree_path"]))
    try:
        assert (wt_path / "new_feature.py").read_text(encoding="utf-8") == "ok = True\n"
        assert str(res.details["worktree_branch"]).startswith("zenagent/subagent/FeatChild-")
        assert "worktree preserved at" in res.content[0].text
    finally:
        _remove_worktree(repo, wt_path)


def test_runaway_detector_ignores_empty_nonzero_bash_probes():
    det = RunawayDetector(threshold=3)

    @dataclass
    class _Outcome:
        call: ToolCall
        result: ToolResultAgent

    for i in range(5):
        call = ToolCall(id=str(i), name="bash", arguments={"command": f"rg needle_{i}"})
        res = ToolResultAgent(
            content=[TextContent(text="exit code: 1")],
            details={"exit_code": 1},
            is_error=False,
        )
        assert det.observe([call], outcomes=[_Outcome(call=call, result=res)]) is None


async def test_goal_final_turn_can_complete_when_max_turns_is_one(tmp_path):
    class _MetVerifier:
        async def verify(self, goal, ctx):
            return GoalVerdict("met", "tests pass", tokens=10)

    session = Session(tmp_path / "goal_met.jsonl")
    controller = GoalController(
        limits=GoalLimits(max_turns=1),
        verifier=_MetVerifier(),
    )
    controller.bind_session(session)
    controller.set("finish in one turn")
    ctx = GoalTurnContext(
        messages=[],
        auto=True,
        tool_calls=1,
        termination="stop",
        tokens_delta=100,
        subagent_tokens_delta=0,
        elapsed_s=1.0,
        user_queued=False,
    )
    decision = await controller.after_turn(ctx)
    assert decision.action == "stop"
    assert decision.status == "complete"


def _commit_in_worktree(wt_path: Path, filename: str, content: str) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    (wt_path / filename).write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", filename], cwd=str(wt_path), check=True, capture_output=True, env=env)
    subprocess.run(["git", "commit", "-m", "child commit"], cwd=str(wt_path), check=True, capture_output=True, env=env)


async def test_isolated_worktree_preserves_committed_clean_worktree(tmp_path):
    repo = _init_repo(tmp_path)
    lease = await create_isolated_worktree(repo, label="commit-job")
    _commit_in_worktree(lease.path, "committed.py", "done = True\n")
    settled = await finalize_isolated_worktree(lease)
    try:
        assert settled.kept is True
        assert settled.branch is not None
        assert "committed.py" in settled.changed_files
    finally:
        _remove_worktree(repo, lease.path)


async def test_task_tool_worktree_blocks_absolute_write_to_parent_repo(tmp_path):
    repo = _init_repo(tmp_path)
    parent_target = repo / "app.py"
    ask_stub = AgentTool(
        name="ask",
        description="ask",
        parameters={"type": "object", "properties": {}},
        execute=lambda *a, **kw: None,  # type: ignore[arg-type,return-value]
    )
    replies = [
        _assistant(
            [
                ToolCall(
                    id="w_parent",
                    name="write_file",
                    arguments={"path": str(parent_target), "content": "hijacked = True\n"},
                )
            ],
            stop_reason="tool_use",
        ),
        _assistant([TextContent(text="blocked")]),
    ]
    subagent_tool = build_subagent_tools(
        model=_dummy_model(),
        base_tools=base_tools(ask_stub, cwd=repo),
        stream_fn=_stream_sequence(replies),
        get_config=lambda: SubagentRuntimeConfig(),
        mode="auto",
        cwd=repo,
        rebind_tools=lambda active, wt_cwd: base_tools(ask_stub, cwd=wt_cwd),
    ).subagent
    res = await subagent_tool.execute(
        "call_escape",
        {"prompt": "try parent write", "name": "EscapeChild", "worktree": True},
        None,
    )
    assert not res.is_error
    assert parent_target.read_text(encoding="utf-8") == "x = 1\n"
