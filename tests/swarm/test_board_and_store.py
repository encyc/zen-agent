"""Tests for zenagent.swarm types, BoardStore, and SwarmStore."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from zenagent.swarm import (
    SWARMS_DIRNAME,
    BoardMessage,
    BoardStore,
    MemberRecord,
    SwarmState,
    SwarmStore,
    parse_mentions,
    swarm_dir,
    trash_swarm_dir,
    validate_member_name,
)
from zenagent.types import (
    AssistantMessage,
    TextContent,
    Usage,
    UserMessage,
)


def test_validate_member_name_rules() -> None:
    # Valid names
    for valid in ("backend", "worker-1", "a_2", "0", "a" * 24, "shard-12_ok"):
        assert validate_member_name(valid) == valid

    # Invalid names
    invalid_cases = [
        "",
        "Backend",
        "ALL",
        "a" * 25,
        "all",
        "coordinator",
        "coordinator-1",
        "coordinator-helper",
        "user",
        "-worker",
        "_worker",
        "worker.1",
        "worker 1",
        "worker/1",
        "worker\n",
    ]
    for bad in invalid_cases:
        with pytest.raises(ValueError):
            validate_member_name(bad)


def test_parse_mentions_ignores_code_blocks() -> None:
    text = (
        "Hey @backend and @all, please check with @backend again.\n"
        "Inline code `@tests` and ``@qa`` should be ignored.\n"
        "Email foo@bar.com should also be ignored.\n"
        "```py\n"
        "@pytest.fixture\n"
        "@reviewer\n"
        "def helper():\n"
        "    return '@inside_fence'\n"
        "```\n"
        "~~~bash\n"
        "echo @tilde_ignored\n"
        "~~~\n"
        "And finally @frontend-1请看这里。"
    )
    assert parse_mentions(text) == ("backend", "all", "frontend-1")


async def test_board_append_read_since_and_seqs(tmp_path: Path) -> None:
    board_path = tmp_path / "board.jsonl"
    board = BoardStore(board_path)
    assert board.head_seq() == 0
    assert board.read() == []

    # Concurrent appends must assign strictly increasing seq 1..N
    results = await asyncio.gather(
        board.append("coordinator", "msg 1 @alice"),
        board.append("alice", "msg 2 @bob"),
        board.append("bob", "msg 3"),
        board.append("alice", "msg 4 @all"),
        board.append("coordinator", "msg 5"),
    )
    seqs = sorted(m.seq for m in results)
    assert seqs == [1, 2, 3, 4, 5]
    assert board.head_seq() == 5
    assert board_path.is_file()
    assert len(board_path.read_text(encoding="utf-8").splitlines()) == 5

    # since=2, limit=2 returns seqs [3, 4]
    since_msgs = board.read(since=2, limit=2)
    assert [m.seq for m in since_msgs] == [3, 4]

    # seqs=[4, 1, 99] returns existing seqs in requested order
    by_seqs = board.read(seqs=[4, 1, 99])
    assert [m.seq for m in by_seqs] == [4, 1]

    # No since returns latest `limit` messages
    latest = board.read(limit=2)
    assert [m.seq for m in latest] == [4, 5]

    # Reload from disk preserves all messages and head_seq
    reloaded = BoardStore(board_path)
    assert reloaded.head_seq() == 5
    assert [m.seq for m in reloaded.read(limit=10)] == [1, 2, 3, 4, 5]


async def test_board_wait_wakes_on_mention_and_cancel(tmp_path: Path) -> None:
    board = BoardStore(tmp_path / "board.jsonl")
    await board.append("coordinator", "initial brief")

    # 1. wait_for("alice", since=1, mentions_only=True) ignores @bob, wakes on @alice
    wait_task = asyncio.create_task(
        board.wait_for("alice", since=1, mentions_only=True)
    )
    await asyncio.sleep(0.02)
    assert not wait_task.done()

    await board.append("coordinator", "ping @bob only")
    await asyncio.sleep(0.02)
    assert not wait_task.done()

    await board.append("bob", "now ping @alice")
    msgs = await asyncio.wait_for(wait_task, timeout=1.0)
    # Returns all messages with seq > 1 (including the non-mention context msg)
    assert [m.seq for m in msgs] == [2, 3]

    # 2. Also wakes on @all
    wait_all = asyncio.create_task(
        board.wait_for("alice", since=3, mentions_only=True)
    )
    await asyncio.sleep(0.02)
    assert not wait_all.done()

    await board.append("coordinator", "broadcast @all")
    all_msgs = await asyncio.wait_for(wait_all, timeout=1.0)
    assert [m.seq for m in all_msgs] == [4]

    # 3. Immediate return when a matching message already exists (no missed-message race)
    immediate = await asyncio.wait_for(
        board.wait_for("alice", since=3, mentions_only=True), timeout=1.0
    )
    assert [m.seq for m in immediate] == [4]

    # 4. cancel_event.set() exits immediately with empty list
    cancel = asyncio.Event()
    wait_cancel = asyncio.create_task(
        board.wait_for("alice", since=4, mentions_only=True, cancel_event=cancel)
    )
    await asyncio.sleep(0.02)
    assert not wait_cancel.done()

    cancel.set()
    cancelled_msgs = await asyncio.wait_for(wait_cancel, timeout=1.0)
    assert cancelled_msgs == []


def test_swarm_store_atomic_state_and_trash(tmp_path: Path) -> None:
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()
    session_path = sessions_dir / "sess-001.jsonl"
    session_path.write_text("", encoding="utf-8")

    root = swarm_dir(session_path)
    assert root == sessions_dir / SWARMS_DIRNAME / "sess-001"

    store = SwarmStore(root)
    assert store.load_state() is None

    state = SwarmState(
        swarm_id="swm_1234",
        title="Refactor auth",
        status="active",
        created_at=1000.0,
        updated_at=1001.0,
        coordinator_model="anthropic/claude-sonnet-4-5",
        members={
            "backend": MemberRecord(
                name="backend",
                owner="coordinator",
                model="anthropic/claude-sonnet-4-5",
                workspace="share",
                state="waiting",
                worktree_path="/tmp/wt-backend",
                branch="swarm/swm_1234/backend",
                base_sha="abc123",
                depth=1,
                parked_since=3,
                mentions_only=True,
                last_post_seq=2,
                created_at=1000.5,
                updated_at=1001.0,
            )
        },
    )
    store.save_state(state)

    loaded = store.load_state()
    assert loaded is not None
    assert loaded == state

    # Member transcripts save / load / fork round-trip
    msgs = [
        UserMessage(content="Implement auth", timestamp=1000),
        AssistantMessage(
            content=[TextContent(text="On it.")],
            provider="anthropic",
            model="claude-sonnet-4-5",
            usage=Usage(input=10, output=5),
            stop_reason="stop",
            timestamp=1001,
        ),
    ]
    store.save_member_messages("backend", msgs)
    assert store.member_transcript_path("backend").is_file()
    assert store.load_member_messages("backend") == msgs

    store.fork_member_messages(msgs, "reviewer")
    assert store.load_member_messages("reviewer") == msgs

    # Write a board file so archive_current moves both state.json and board.jsonl
    (root / "board.jsonl").write_text(
        '{"seq":1,"ts":1.0,"author":"user","text":"hi","mentions":[],"kind":"message"}\n',
        encoding="utf-8",
    )

    archived = store.archive_current()
    assert archived is not None
    assert archived.parent == root / "archives"
    assert (archived / "state.json").is_file()
    assert (archived / "board.jsonl").is_file()
    assert not (root / "state.json").exists()
    assert not (root / "board.jsonl").exists()
    assert store.load_state() is None

    # trash_swarm_dir moves <sessions_dir>/swarms/<stem> into trash_dir
    trash_dir = tmp_path / "trash"
    trashed = trash_swarm_dir(session_path, trash_dir)
    assert trashed is not None
    assert trashed.is_dir()
    assert trashed.parent == trash_dir
    assert not root.exists()

    # Calling trash_swarm_dir again when already gone returns None
    assert trash_swarm_dir(session_path, trash_dir) is None
    assert isinstance(BoardMessage(seq=1, ts=1.0, author="a", text="b"), BoardMessage)
