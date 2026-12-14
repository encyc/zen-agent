"""Tests for zenagent.subagent.store and zenagent.subagent.config."""

from __future__ import annotations

from pathlib import Path

from zenagent.subagent.config import SubagentLimits, SubagentRuntimeConfig
from zenagent.subagent.store import (
    SUBAGENTS_DIRNAME,
    SubagentStore,
    carry_subagent_dir,
    subagent_dir,
    trash_subagent_dir,
)
from zenagent.types import AssistantMessage, TextContent, Usage, UserMessage


def _assistant(text: str, ts: int) -> AssistantMessage:
    return AssistantMessage(
        content=[TextContent(text=text)],
        provider="openai",
        model="mock-model",
        usage=Usage(),
        stop_reason="stop",
        timestamp=ts,
    )


def test_store_compaction_resets_cursor_and_replays_from_latest_boundary(tmp_path: Path):
    session = tmp_path / "sess.jsonl"
    store = SubagentStore(session)
    call_id = "sub_1"
    store.begin(call_id, "worker", "mock-model", delegation_depth=1, profile="reviewer")

    m1 = UserMessage(content="turn 1", timestamp=1)
    m2 = _assistant("reply 1", 2)
    m3 = UserMessage(content="turn 2", timestamp=3)
    store.append(call_id, [m1, m2, m3])

    compacted_summary = UserMessage(content="[compacted summary]", timestamp=4)
    compacted_tail = _assistant("tail", 5)
    compacted = [compacted_summary, compacted_tail]
    store.record_compaction(call_id, compacted, dropped=2, before=3, after=2)

    m4 = UserMessage(content="turn 3 after compaction", timestamp=6)
    store.append(call_id, [*compacted, m4])
    store.finish(call_id, status="ok", duration_ms=120, cost=0.01, tokens=42)

    loaded = store.load(call_id)
    assert loaded is not None
    assert len(loaded) == 3
    assert loaded[0].content == "[compacted summary]"
    assert loaded[2].content == "turn 3 after compaction"


def test_store_finish_persists_worktree_metadata(tmp_path: Path):
    session = tmp_path / "sess.jsonl"
    store = SubagentStore(session)
    call_id = "sub_2"
    store.begin(call_id, "coder", "mock-model", resumed_from="sub_0", profile="coder")
    store.finish(
        call_id,
        status="ok",
        duration_ms=250,
        cost=0.05,
        tokens=100,
        worktree_used=True,
        worktree_path="/tmp/wt-123",
        worktree_branch="zenagent/subagent/coder-123",
        worktree_base_sha="deadbeef",
    )

    meta = store.meta(call_id)
    assert meta is not None
    assert meta.call_id == call_id
    assert meta.resumed_from == "sub_0"
    assert meta.profile == "coder"
    assert meta.worktree_used is True
    assert meta.worktree_path == "/tmp/wt-123"
    assert meta.worktree_branch == "zenagent/subagent/coder-123"
    assert meta.worktree_base_sha == "deadbeef"
    assert len(store.list()) == 1


def test_memory_only_store_retains_and_loads_messages():
    store = SubagentStore(None)
    call_id = "sub_mem"
    store.begin(call_id, "explorer", "mock-model")

    m1 = UserMessage(content="hello", timestamp=1)
    m2 = _assistant("world", 2)
    store.append(call_id, [m1, m2])

    loaded = store.load(call_id)
    assert loaded is not None
    assert len(loaded) == 2
    assert loaded[0].content == "hello"

    compacted = [UserMessage(content="summary", timestamp=3)]
    store.record_compaction(call_id, compacted, dropped=1, before=2, after=1)
    loaded_after = store.load(call_id)
    assert loaded_after is not None
    assert len(loaded_after) == 1
    assert loaded_after[0].content == "summary"

    store.finish(
        call_id,
        status="ok",
        duration_ms=50,
        cost=0.0,
        tokens=10,
        worktree_used=True,
        worktree_path="/tmp/mem-wt",
        worktree_branch="zenagent/subagent/mem",
        worktree_base_sha="abc123",
    )
    meta = store.meta(call_id)
    assert meta is not None
    assert meta.worktree_used is True
    assert meta.worktree_path == "/tmp/mem-wt"
    assert store.path_for(call_id) == ""


def test_subagent_dir_carry_and_trash(tmp_path: Path):
    old_sess = tmp_path / "s1.jsonl"
    new_sess = tmp_path / "s2.jsonl"
    assert subagent_dir(old_sess) == tmp_path / SUBAGENTS_DIRNAME / "s1"

    store = SubagentStore(old_sess)
    store.begin("sub_keep", "a", "m")
    store.begin("sub_skip", "b", "m")
    carry_subagent_dir(old_sess, new_sess, skip={"sub_skip"})

    assert (subagent_dir(new_sess) / "sub_keep.jsonl").is_file()
    assert not (subagent_dir(new_sess) / "sub_skip.jsonl").exists()

    trash = tmp_path / "trash"
    moved = trash_subagent_dir(old_sess, trash)
    assert moved is not None
    assert moved.is_dir()
    assert not subagent_dir(old_sess).exists()


def test_runtime_config_defaults():
    cfg = SubagentRuntimeConfig()
    assert isinstance(cfg.limits, SubagentLimits)
    assert cfg.idle_timeout_s >= 0
    assert cfg.wind_down_grace_s >= 0
