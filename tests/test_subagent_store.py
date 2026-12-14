"""Tests for zenagent.subagent.store and zenagent.subagent.config."""

from __future__ import annotations

import json
import time
from pathlib import Path

from zenagent.subagent.config import (
    DEFAULT_SUBAGENT_KEEP_TRANSCRIPTS,
    DEFAULT_SUBAGENT_MAX_TRANSCRIPT_FILE_BYTES,
    SubagentLimits,
    SubagentRuntimeConfig,
)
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


def test_store_large_transcript_over_4kb_not_marked_truncated(tmp_path: Path):
    session = tmp_path / "sess.jsonl"
    store = SubagentStore(session)

    # Normal >4KB transcript: must have truncated=False in meta() and list()
    ok_id = "sub_large_ok"
    store.begin(ok_id, "worker", "mock-model")
    messages = [
        UserMessage(content=f"msg {i} " + ("x" * 600), timestamp=i + 1)
        for i in range(12)
    ]
    store.append(ok_id, messages)
    store.finish(ok_id, status="ok", duration_ms=100, cost=0.01, tokens=50)

    path = Path(store.path_for(ok_id))
    assert path.stat().st_size > 4096

    ok_meta = store.meta(ok_id)
    assert ok_meta is not None
    assert ok_meta.truncated is False
    assert ok_meta.status == "ok"

    listed = {m.call_id: m for m in store.list()}
    assert listed[ok_id].truncated is False

    # Genuinely truncated tail (>4KB): must still report truncated=True
    bad_id = "sub_large_torn"
    store.begin(bad_id, "worker", "mock-model")
    store.append(bad_id, messages)
    bad_path = Path(store.path_for(bad_id))
    with bad_path.open("a", encoding="utf-8") as handle:
        handle.write('{"role": "user", "content": "torn')
    assert bad_path.stat().st_size > 4096

    bad_meta = store.meta(bad_id)
    assert bad_meta is not None
    assert bad_meta.truncated is True


def _session_file(tmp_path: Path, name: str = "20260101-120000.jsonl") -> Path:
    return tmp_path / "sessions" / name


def _sample_messages():
    return [
        UserMessage(content="research this", timestamp=1),
        _assistant("done", 2),
    ]


def test_round_trip_writes_meta_messages_and_end(tmp_path: Path):
    path = _session_file(tmp_path)
    store = SubagentStore(path)

    store.begin("c1", "research", "deepseek-flash")
    store.append("c1", _sample_messages())
    store.finish("c1", status="ok", duration_ms=18400, cost=0.0031, tokens=812)

    [meta] = store.list()
    assert (meta.call_id, meta.name, meta.model) == ("c1", "research", "deepseek-flash")
    assert (meta.status, meta.duration_ms, meta.cost) == ("ok", 18400, 0.0031)
    loaded = store.load("c1")
    assert loaded is not None
    assert [m.to_json() for m in loaded] == [m.to_json() for m in _sample_messages()]

    lines = (subagent_dir(path) / "c1.jsonl").read_text().splitlines()
    assert json.loads(lines[0])["type"] == "meta"
    assert json.loads(lines[-1])["type"] == "end"


def test_append_only_writes_new_messages(tmp_path: Path):
    path = _session_file(tmp_path)
    store = SubagentStore(path)
    first = _sample_messages()

    store.begin("c1", "research", "m")
    store.append("c1", first)
    store.append("c1", first)
    store.append("c1", first + [UserMessage(content="more", timestamp=3)])

    loaded = store.load("c1")
    assert loaded is not None
    assert [m.to_json()["role"] for m in loaded] == ["user", "assistant", "user"]


def test_missing_end_is_reported_as_interrupted(tmp_path: Path):
    path = _session_file(tmp_path)
    store = SubagentStore(path)
    store.begin("c1", "research", "m")
    store.append("c1", _sample_messages())

    [meta] = store.list()
    assert meta.status == "interrupted"
    assert store.load("c1") is not None


def test_corrupt_lines_are_skipped_and_flagged(tmp_path: Path):
    path = _session_file(tmp_path)
    store = SubagentStore(path)
    store.begin("c1", "research", "m")
    store.append("c1", _sample_messages())
    store.finish("c1", status="ok", duration_ms=1, cost=0.0, tokens=0)

    target = subagent_dir(path) / "c1.jsonl"
    target.write_text(target.read_text() + "{not json\n")

    [meta] = store.list()
    assert meta.truncated is True
    assert store.load("c1") is not None


def test_per_file_cap_stops_appending_and_marks_truncated(tmp_path: Path):
    path = _session_file(tmp_path)
    store = SubagentStore(path)
    store.begin("c1", "research", "m")

    big = [
        _assistant("x" * (DEFAULT_SUBAGENT_MAX_TRANSCRIPT_FILE_BYTES // 2), index)
        for index in range(6)
    ]
    store.append("c1", big)

    [meta] = store.list()
    assert meta.truncated is True
    lines = (subagent_dir(path) / "c1.jsonl").read_text().splitlines()
    assert any(json.loads(line).get("type") == "truncated" for line in lines)


def test_prune_keeps_the_newest_files(tmp_path: Path):
    path = _session_file(tmp_path)
    store = SubagentStore(path)

    for index in range(DEFAULT_SUBAGENT_KEEP_TRANSCRIPTS + 3):
        store.begin(f"c{index}", f"sub{index}", "m")
        store.append(f"c{index}", _sample_messages())
        store.finish(f"c{index}", status="ok", duration_ms=1, cost=0.0, tokens=0)
        time.sleep(0.005)

    names = {meta.call_id for meta in store.list()}
    assert len(names) == DEFAULT_SUBAGENT_KEEP_TRANSCRIPTS
    assert "c0" not in names
    assert f"c{DEFAULT_SUBAGENT_KEEP_TRANSCRIPTS + 2}" in names


def test_final_status_survives_a_body_stopped_by_the_size_cap(tmp_path: Path):
    path = _session_file(tmp_path)
    store = SubagentStore(path)
    store.begin("c1", "research", "m")
    big = [
        _assistant("x" * (DEFAULT_SUBAGENT_MAX_TRANSCRIPT_FILE_BYTES // 2), index)
        for index in range(6)
    ]
    store.append("c1", big)
    store.finish("c1", status="ok", duration_ms=5, cost=0.1, tokens=7)

    [meta] = store.list()
    assert meta.truncated is True
    assert (meta.status, meta.duration_ms, meta.cost, meta.tokens) == ("ok", 5, 0.1, 7)


def test_limits_override_the_retention_caps(tmp_path: Path):
    path = _session_file(tmp_path)
    store = SubagentStore(path, SubagentLimits(keep_transcripts=2))

    for index in range(4):
        store.begin(f"c{index}", f"sub{index}", "m")
        store.finish(f"c{index}", status="ok", duration_ms=1, cost=0.0, tokens=0)
        time.sleep(0.005)

    assert {meta.call_id for meta in store.list()} == {"c2", "c3"}


def test_limits_override_the_per_file_cap(tmp_path: Path):
    path = _session_file(tmp_path)
    store = SubagentStore(path, SubagentLimits(max_file_bytes=300))

    store.begin("c1", "research", "m")
    store.append("c1", _sample_messages())
    [meta] = store.list()
    assert meta.truncated is True

    store.finish("c1", status="ok", duration_ms=1, cost=0.0, tokens=0)
    [meta] = store.list()
    assert meta.status == "ok"


def test_limits_from_user_config_maps_the_subagent_fields():
    from zenagent.config import UserConfig

    limits = SubagentLimits.from_user_config(
        UserConfig(
            subagent_keep_transcripts=3,
            subagent_max_transcript_bytes=400,
            subagent_max_transcript_file_bytes=200,
        )
    )

    assert (limits.keep_transcripts, limits.max_total_bytes, limits.max_file_bytes) == (3, 400, 200)


def test_prune_never_drops_the_newest_transcript(tmp_path: Path):
    path = _session_file(tmp_path)
    store = SubagentStore(path, SubagentLimits(max_total_bytes=50, max_file_bytes=4096))

    store.begin("c1", "research", "m")
    store.append("c1", _sample_messages())
    store.finish("c1", status="ok", duration_ms=1, cost=0.0, tokens=0)

    assert [meta.call_id for meta in store.list()] == ["c1"]
    assert store.load("c1") is not None


def test_prune_over_the_total_budget_keeps_the_newest(tmp_path: Path):
    path = _session_file(tmp_path)
    store = SubagentStore(path, SubagentLimits(max_total_bytes=1, max_file_bytes=4096))
    for index in range(2):
        store.begin(f"c{index}", f"sub{index}", "m")
        store.append(f"c{index}", _sample_messages())
        store.finish(f"c{index}", status="ok", duration_ms=1, cost=0.0, tokens=0)
        time.sleep(0.005)

    assert [meta.call_id for meta in store.list()] == ["c1"]

