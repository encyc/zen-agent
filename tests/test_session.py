"""Session persistence tests: round trip, torn tail, latest-session ordering."""


import json
from pathlib import Path

import pytest

import zenagent.agent.session as session_module
from zenagent import project
from zenagent.agent.session import (
    Session,
    all_session_dirs,
    brief,
    latest_session,
    list_sessions,
    read_session_titles,
    session_path,
    session_title,
    set_session_pin,
    set_session_title,
    unique_session_path,
)
from zenagent.app.sessions import records
from zenagent.types import (
    AssistantMessage,
    TextContent,
    ToolCall,
    Usage,
    UserMessage,
    message_from_json,
)


def user(text: str, timestamp: int = 1) -> UserMessage:
    return UserMessage(content=text, timestamp=timestamp)


def assistant(text: str, timestamp: int = 2) -> AssistantMessage:
    return AssistantMessage(
        content=[TextContent(text=text)],
        provider="test",
        model="m",
        usage=Usage(),
        stop_reason="stop",
        timestamp=timestamp,
    )


@pytest.fixture
def isolated_sessions(tmp_path, monkeypatch):
    sessions_root = tmp_path / "sessions"
    monkeypatch.setattr(
        session_module, "sessions_dir", lambda *, root=None: sessions_root
    )
    return sessions_root


async def test_append_then_load_round_trips( tmp_path ):
    path = tmp_path / "s.jsonl"
    session = Session(path)
    original = [user("hello"), assistant("hi"), user("again")]
    for message in original:
        await session.append(message)

    loaded = Session(path).load()
    assert loaded == original
    # one header record + three message lines
    assert path.read_text().count("\n") == 4


async def test_torn_tail_is_skipped_with_a_warning(tmp_path):
    path = tmp_path / "s.jsonl"
    session = Session(path)
    for message in [user("a"), assistant("b"), user("c")]:
        await session.append(message)
    # simulate a process killed mid-write
    with path.open("a") as handle:
        handle.write('{"role": "assistant", "content": [{"type": "te')

    reloaded = Session(path)
    messages = reloaded.load()
    assert len(messages) == 3
    assert reloaded.warnings, "a skipped line must be reported"
    assert "skipped unreadable line" in reloaded.warnings[0]


async def test_missing_file_loads_empty(tmp_path):
    session = Session(tmp_path / "absent.jsonl")
    assert session.load() == []
    assert session.warnings == []


async def test_append_keeps_the_cached_view_in_sync(tmp_path):
    session = Session(tmp_path / "s.jsonl")
    assert session.messages == []
    await session.append(user("one"))
    await session.append(assistant("two"))
    assert [type(m) for m in session.messages] == [UserMessage, AssistantMessage]
    assert len(Session(session.path).load()) == 2


def test_session_path_is_timestamped_and_prefixed(isolated_sessions):
    path = session_path("compact")
    assert path.parent == isolated_sessions
    assert path.name.endswith("-compact.jsonl")
    assert len(path.stem.split("-")) >= 2


def test_latest_session_picks_the_newest_name(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    for name in ("20260101-000000-a.jsonl", "20260102-000000-b.jsonl", "20251231-000000-c.jsonl"):
        (isolated_sessions / name).write_text("")
    assert latest_session().name == "20260102-000000-b.jsonl"


def test_latest_session_none_when_empty(isolated_sessions):
    assert latest_session() is None


# ---------------------------------------------------------------------------
# S1-T8: listing, fork, rewrite
# ---------------------------------------------------------------------------


def _write_session(directory, name: str, texts: list[str], mtime: float | None = None):
    path = directory / name
    session = Session(path)
    for index, text in enumerate(texts):
        session._append_sync(user(text, timestamp=index))
        session._append_sync(assistant(f"re: {text}", timestamp=index))
    if mtime is not None:
        import os

        os.utime(path, (mtime, mtime))
    return path


def test_list_sessions_is_newest_first_and_skips_broken(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    _write_session(isolated_sessions, "old.jsonl", ["one"], mtime=1_000)
    _write_session(isolated_sessions, "new.jsonl", ["two", "three"], mtime=2_000)
    (isolated_sessions / "broken.jsonl").write_text("{not json\n")

    from zenagent.agent.session import list_sessions

    infos = list_sessions()
    assert [info.path.name for info in infos] == ["new.jsonl", "old.jsonl"]
    assert infos[0].messages == 4
    assert infos[0].title == "two"
    assert infos[1].title == "one"


def test_list_sessions_honours_the_limit(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    for index in range(5):
        _write_session(isolated_sessions, f"s{index}.jsonl", [f"t{index}"], mtime=index + 1)

    from zenagent.agent.session import list_sessions

    assert len(list_sessions(limit=2)) == 2


async def test_a_lazy_session_writes_nothing_until_the_first_message(tmp_path):
    path = tmp_path / "lazy.jsonl"
    session = Session(path, lazy=True)

    session.append_meta({"type": "mode", "mode": "ask"})
    assert not path.exists()

    await session.append(user("hello"))

    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [line["type"] for line in lines[:2]] == ["session", "mode"]
    assert lines[2]["role"] == "user" and lines[2]["content"] == "hello"


async def test_a_lazy_session_loads_empty_without_materializing(tmp_path):
    path = tmp_path / "lazy.jsonl"
    session = Session(path, lazy=True)
    session.append_meta({"type": "mode", "mode": "ask"})

    assert session.load() == []
    assert not path.exists()

    await session.append(user("after load"))
    assert path.is_file()


async def test_materialize_gives_a_lazy_session_its_file_without_a_message(tmp_path):
    # Explicit naming/pinning makes an empty conversation real (pi learnings ⑦):
    # the file appears, but playback still never writes a message line.
    path = tmp_path / "lazy.jsonl"
    session = Session(path, lazy=True)
    session.append_meta({"type": "mode", "mode": "ask"})

    session.materialize()

    assert path.is_file()
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [line.get("type") for line in lines] == ["session", "mode"]
    assert all("role" not in line for line in lines)


def test_listing_hides_header_only_sessions(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    _write_session(isolated_sessions, "real.jsonl", ["chat"], mtime=2)
    junk = isolated_sessions / "junk.jsonl"
    junk.write_text(
        json.dumps({"type": "session", "version": 1, "createdAt": 1}) + "\n",
        encoding="utf-8",
    )

    assert [info.path.name for info in list_sessions()] == ["real.jsonl"]


def test_listing_keeps_a_session_whose_run_is_still_in_progress(isolated_sessions):
    # Messages are written at ``agent_end``; a session mid-turn only has
    # activity records, and the sidebar must still show the conversation.
    isolated_sessions.mkdir(parents=True)
    running = isolated_sessions / "running.jsonl"
    running.write_text(
        "\n".join(
            json.dumps(record)
            for record in (
                {"type": "session", "version": 1, "createdAt": 1},
                {"type": "mode", "mode": "auto", "timestamp": 1},
                {"type": "run_start", "timestamp": 2},
                {"type": "tool_end", "tool_name": "bash", "timestamp": 3},
            )
        )
        + "\n",
        encoding="utf-8",
    )

    infos = list_sessions()

    assert [info.path.name for info in infos] == ["running.jsonl"]
    assert infos[0].messages == 0
    assert infos[0].started is True


def test_listing_titles_a_running_goal_from_its_record(isolated_sessions):
    # A goal is set before the turn that carries it writes any message, so
    # the record itself names the session in the meantime.
    isolated_sessions.mkdir(parents=True)
    goal = isolated_sessions / "goal.jsonl"
    goal.write_text(
        "\n".join(
            json.dumps(record)
            for record in (
                {"type": "session", "version": 1, "createdAt": 1},
                {"type": "mode", "mode": "auto", "timestamp": 1},
                {
                    "type": "goal",
                    "timestamp": 2,
                    "goal": {"goal_id": "g1", "objective": "ship the goal loop"},
                },
            )
        )
        + "\n",
        encoding="utf-8",
    )

    info = list_sessions()[0]

    assert info.path.name == "goal.jsonl"
    assert info.title == "ship the goal loop"


def test_listing_keeps_intentional_empty_sessions(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    for name in ("named.jsonl", "pinned.jsonl"):
        (isolated_sessions / name).write_text(
            json.dumps({"type": "session", "version": 1, "createdAt": 1}) + "\n",
            encoding="utf-8",
        )
    set_session_title(isolated_sessions / "named.jsonl", "Kept by name")
    set_session_pin(isolated_sessions / "pinned.jsonl", True)

    names = {info.path.name for info in list_sessions()}
    assert names == {"named.jsonl", "pinned.jsonl"}


async def test_fork_at_copies_the_prefix_without_touching_the_source(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    original = isolated_sessions / "orig.jsonl"
    session = Session(original)
    messages = [user("first"), assistant("a1"), user("second"), assistant("a2")]
    for message in messages:
        await session.append(message)
    before = original.read_bytes()

    forked_path = session.fork_at(2, keep=records.keep_for_rewrite())  # include the 2nd user message

    assert original.read_bytes() == before  # immutable source
    forked = Session(forked_path).load()
    assert [type(m).__name__ for m in forked] == ["UserMessage", "AssistantMessage", "UserMessage"]
    assert forked[2].content == "second"
    assert forked_path.name.endswith("-fork2.jsonl")


async def test_fork_at_rejects_an_out_of_range_index(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    session = Session(isolated_sessions / "s.jsonl")
    await session.append(user("only"))
    for bad in (0, -1, 2):
        try:
            session.fork_at(bad, keep=records.keep_for_rewrite())
        except ValueError as exc:
            assert "out of range" in str(exc)
        else:  # pragma: no cover
            raise AssertionError(f"expected ValueError for {bad}")


async def test_rewrite_writes_a_new_file(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    session = Session(isolated_sessions / "s.jsonl")
    for message in [user("keep"), assistant("kept")]:
        await session.append(message)

    new_path = session.rewrite([user("only")], keep=records.keep_for_rewrite())
    assert new_path != session.path
    assert Session(new_path).load()[0].content == "only"
    assert len(session.load()) == 2  # source untouched


# ---------------------------------------------------------------------------
# S1-T9: undo
# ---------------------------------------------------------------------------


def test_truncate_last_turn_drops_the_final_exchange():
    from zenagent.agent.session import truncate_last_turn

    messages = [user("q1"), assistant("a1"), user("q2"), assistant("a2")]
    truncated = truncate_last_turn(messages)
    assert [type(m).__name__ for m in truncated] == ["UserMessage", "AssistantMessage"]
    assert truncated[0].content == "q1"


def test_truncate_last_turn_drops_tool_results_with_their_turn():
    from zenagent.agent.session import truncate_last_turn
    from zenagent.types import (
        AssistantMessage,
        TextContent,
        ToolCall,
        ToolResultMessage,
        Usage,
    )

    messages = [
        user("q1"),
        assistant("a1"),
        user("run it"),
        AssistantMessage(
            content=[ToolCall(id="c1", name="bash", arguments={})],
            provider="p", model="m", usage=Usage(), stop_reason="tool_use", timestamp=3,
        ),
        ToolResultMessage(
            tool_call_id="c1",
            tool_name="bash",
            content=[TextContent(text="out")],
            is_error=False,
            timestamp=4,
        ),
    ]
    truncated = truncate_last_turn(messages)
    assert [m.content for m in truncated if isinstance(m, UserMessage)] == ["q1"]
    assert len(truncated) == 2


def test_truncate_last_turn_with_nothing_to_drop():
    from zenagent.agent.session import truncate_last_turn

    assert truncate_last_turn([]) == []
    only_assistant = [assistant("hi")]
    assert truncate_last_turn(only_assistant) == only_assistant


# ---------------------------------------------------------------------------
# Session naming: derived brief + titles sidecar
# ---------------------------------------------------------------------------


def test_brief_takes_the_first_meaningful_line():
    assert brief("first line\nsecond line") == "first line"
    assert brief("\n\n  ##   Fix   the bug\nthen more") == "Fix the bug"


def test_brief_strips_markdown_prefixes():
    assert brief("# Heading") == "Heading"
    assert brief("> quoted question") == "quoted question"
    assert brief("- bullet item") == "bullet item"
    assert brief("* starred item") == "starred item"
    assert brief("```python") == "python"
    assert brief("  >  > nested quote") == "nested quote"


def test_brief_collapses_whitespace():
    assert brief("  hello\t\tworld   ") == "hello world"


def test_brief_truncates_long_text_with_an_ellipsis():
    shortened = brief("abcdefghijklmnopqrstuvwxyz", limit=10)
    assert shortened == "abcdefghi…"
    assert len(shortened) == 10


def test_brief_uses_a_placeholder_for_empty_text():
    assert brief("") == "(empty)"
    assert brief("   \n\t ") == "(empty)"
    assert brief("\n#\n>") == "(empty)"


def test_read_session_titles_tolerates_missing_and_broken_files(isolated_sessions):
    assert read_session_titles() == {}  # sessions dir does not exist yet
    isolated_sessions.mkdir(parents=True)
    assert read_session_titles() == {}  # sidecar does not exist yet

    sidecar = isolated_sessions / ".titles.json"
    sidecar.write_text("{oops", encoding="utf-8")
    assert read_session_titles() == {}
    sidecar.write_text('["not", "a", "dict"]', encoding="utf-8")
    assert read_session_titles() == {}


def test_read_session_titles_ignores_non_string_entries(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    (isolated_sessions / ".titles.json").write_text(
        '{"a.jsonl": "ok", "b.jsonl": 42, "c.jsonl": ""}', encoding="utf-8"
    )

    assert read_session_titles() == {"a.jsonl": "ok"}


def test_session_title_derives_a_brief_from_the_first_user_message(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    path = _write_session(
        isolated_sessions, "chat.jsonl", ["first question", "second question"]
    )

    assert session_title(path) == "first question"


def test_stored_title_overrides_the_derived_brief(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    path = _write_session(isolated_sessions, "chat.jsonl", ["hello there"])

    stored = set_session_title(path, "  Renamed   chat ")

    assert stored == "Renamed chat"
    assert read_session_titles() == {"chat.jsonl": "Renamed chat"}
    assert session_title(path) == "Renamed chat"
    assert Session(path).read_info().title == "Renamed chat"

    from zenagent.agent.session import list_sessions

    assert list_sessions()[0].title == "Renamed chat"


def test_set_session_title_caps_long_titles(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    path = _write_session(isolated_sessions, "chat.jsonl", ["hello"])

    stored = set_session_title(path, "x" * 200)

    assert stored == "x" * 80
    assert len(stored) == 80
    assert set_session_title(path, "line one\nline two") == "line one line two"


def test_set_session_title_rejects_blank_titles(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    path = _write_session(isolated_sessions, "chat.jsonl", ["hello"])

    for blank in ("", "   ", "\n\t "):
        with pytest.raises(ValueError):
            set_session_title(path, blank)
    assert read_session_titles() == {}


def test_corrupt_sidecar_falls_back_to_the_derived_title(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    path = _write_session(isolated_sessions, "chat.jsonl", ["derived name"])
    (isolated_sessions / ".titles.json").write_text(
        "{ this is not json", encoding="utf-8"
    )

    assert session_title(path) == "derived name"
    assert Session(path).read_info().title == "derived name"


def test_empty_session_gets_a_readable_placeholder_title(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    path = isolated_sessions / "empty.jsonl"
    path.write_text("", encoding="utf-8")

    assert session_title(path) == "(empty)"
    assert Session(path).read_info().title == "(empty)"


def test_titles_live_in_a_sidecar_not_in_the_jsonl(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    path = _write_session(isolated_sessions, "chat.jsonl", ["hello"])
    before = path.read_bytes()

    set_session_title(path, "Renamed")

    assert path.read_bytes() == before  # append-only JSONL is untouched
    assert [type(m) for m in Session(path).load()] == [UserMessage, AssistantMessage]
    assert (isolated_sessions / ".titles.json").is_file()


def test_fork_at_does_not_inherit_the_source_title(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    source = _write_session(isolated_sessions, "chat.jsonl", ["hello"])
    set_session_title(source, "Source name")

    forked = Session(source).fork_at(1, keep=records.keep_for_rewrite())

    assert forked.name != source.name
    assert session_title(forked) == "hello"


def test_rewrite_does_not_inherit_the_source_title(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    source = _write_session(isolated_sessions, "chat.jsonl", ["hello"])
    set_session_title(source, "Source name")

    rewritten = Session(source).rewrite([user("fresh start")], keep=records.keep_for_rewrite())

    assert session_title(rewritten) == "fresh start"


def test_unique_session_path_never_reuses_an_existing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(session_module, "sessions_dir", lambda *, root=None: tmp_path)
    first = session_module.unique_session_path()
    first.touch()
    second = session_module.unique_session_path()
    assert second != first
    assert not second.exists()


# ---------------------------------------------------------------------------
# Project scoping: default view, explicit all view, per-directory sidecars
# ---------------------------------------------------------------------------


def _enter_project(base: Path, monkeypatch, name: str) -> Path:
    """Turn ``base/name`` into a git repo and make it the current project."""
    root = base / name
    (root / ".git").mkdir(parents=True)
    monkeypatch.chdir(root)
    project.write_project_meta()
    return root


def test_list_sessions_defaults_to_the_current_project(tmp_path, monkeypatch):
    legacy = project.legacy_sessions_dir()
    legacy.mkdir(parents=True)
    _write_session(legacy, "legacy.jsonl", ["legacy chat"], mtime=500)

    alpha = _enter_project(tmp_path, monkeypatch, "alpha")
    _write_session(project.project_sessions_dir(), "alpha.jsonl", ["alpha chat"], mtime=1_000)
    beta = _enter_project(tmp_path, monkeypatch, "beta")
    _write_session(project.project_sessions_dir(), "beta.jsonl", ["beta chat"], mtime=2_000)

    monkeypatch.chdir(alpha)
    infos = list_sessions()
    assert [info.path.name for info in infos] == ["alpha.jsonl"]
    assert infos[0].project == "alpha"

    monkeypatch.chdir(beta)
    infos = list_sessions()
    assert [info.path.name for info in infos] == ["beta.jsonl"]
    assert infos[0].project == "beta"


def test_all_scope_merges_projects_and_legacy_with_labels(tmp_path, monkeypatch):
    legacy = project.legacy_sessions_dir()
    legacy.mkdir(parents=True)
    _write_session(legacy, "legacy.jsonl", ["legacy chat"], mtime=900)

    alpha = _enter_project(tmp_path, monkeypatch, "alpha")
    _write_session(project.project_sessions_dir(), "alpha.jsonl", ["alpha chat"], mtime=1_000)
    _enter_project(tmp_path, monkeypatch, "beta")
    _write_session(project.project_sessions_dir(), "beta.jsonl", ["beta chat"], mtime=3_000)

    monkeypatch.chdir(alpha)
    infos = list_sessions(scope="all")

    assert [info.path.name for info in infos] == [
        "beta.jsonl",
        "alpha.jsonl",
        "legacy.jsonl",
    ]
    labels = {info.path.name: info.project for info in infos}
    assert labels["alpha.jsonl"] == "alpha"
    assert labels["beta.jsonl"] == "beta"
    assert labels["legacy.jsonl"] == ""


def test_all_session_dirs_lists_legacy_and_known_projects(tmp_path, monkeypatch):
    _enter_project(tmp_path, monkeypatch, "alpha")
    alpha_dir = project.project_sessions_dir()
    alpha_dir.mkdir(parents=True)
    _enter_project(tmp_path, monkeypatch, "beta")
    beta_dir = project.project_sessions_dir()
    beta_dir.mkdir(parents=True)

    directories = all_session_dirs()

    assert directories == [project.legacy_sessions_dir(), *sorted([alpha_dir, beta_dir])]


def test_same_named_sessions_in_two_projects_do_not_collide(tmp_path, monkeypatch):
    alpha = _enter_project(tmp_path, monkeypatch, "alpha")
    alpha_dir = project.project_sessions_dir()
    _write_session(alpha_dir, "chat.jsonl", ["alpha topic"], mtime=1_000)

    beta = _enter_project(tmp_path, monkeypatch, "beta")
    beta_dir = project.project_sessions_dir()
    _write_session(beta_dir, "chat.jsonl", ["beta topic"], mtime=2_000)

    assert alpha_dir != beta_dir
    monkeypatch.chdir(alpha)
    assert [info.title for info in list_sessions()] == ["alpha topic"]
    monkeypatch.chdir(beta)
    assert [info.title for info in list_sessions()] == ["beta topic"]


def test_session_titles_are_scoped_to_the_session_directory(tmp_path, monkeypatch):
    _enter_project(tmp_path, monkeypatch, "alpha")
    alpha_dir = project.project_sessions_dir()
    alpha_session = _write_session(alpha_dir, "chat.jsonl", ["alpha chat"])

    _enter_project(tmp_path, monkeypatch, "beta")
    beta_dir = project.project_sessions_dir()
    beta_session = _write_session(beta_dir, "chat.jsonl", ["beta chat"])

    set_session_title(alpha_session, "Alpha name")
    set_session_title(beta_session, "Beta name")

    # The default sidecar is the current project's (beta); alpha's stays its own.
    assert read_session_titles() == {"chat.jsonl": "Beta name"}
    assert read_session_titles(alpha_dir) == {"chat.jsonl": "Alpha name"}
    assert session_title(alpha_session) == "Alpha name"
    assert session_title(beta_session) == "Beta name"
    assert Session(beta_session).read_info().title == "Beta name"


def test_latest_session_respects_scope(tmp_path, monkeypatch):
    alpha = _enter_project(tmp_path, monkeypatch, "alpha")
    _write_session(
        project.project_sessions_dir(),
        "20260101-000000-alpha.jsonl",
        ["alpha"],
        mtime=1_000,
    )

    legacy = project.legacy_sessions_dir()
    legacy.mkdir(parents=True)
    _write_session(legacy, "19990101-000000-old.jsonl", ["legacy"], mtime=9_000)

    beta = _enter_project(tmp_path, monkeypatch, "beta")
    _write_session(
        project.project_sessions_dir(),
        "20260102-000000-beta.jsonl",
        ["beta"],
        mtime=5_000,
    )

    monkeypatch.chdir(alpha)
    assert latest_session().name == "20260101-000000-alpha.jsonl"
    assert latest_session(scope="all").name == "19990101-000000-old.jsonl"

    monkeypatch.chdir(beta)
    assert latest_session().name == "20260102-000000-beta.jsonl"


def test_legacy_titles_stay_readable(tmp_path, monkeypatch):
    legacy = project.legacy_sessions_dir()
    legacy.mkdir(parents=True)
    legacy_session = _write_session(legacy, "old.jsonl", ["old legacy chat"])
    set_session_title(legacy_session, "Old saved name")

    _enter_project(tmp_path, monkeypatch, "alpha")
    _write_session(project.project_sessions_dir(), "new.jsonl", ["new chat"])

    assert session_title(legacy_session) == "Old saved name"

    infos = {info.path.name: info for info in list_sessions(scope="all")}
    assert infos["old.jsonl"].title == "Old saved name"
    assert infos["old.jsonl"].project == ""
    assert infos["new.jsonl"].title == "new chat"
    assert [info.path.name for info in list_sessions()] == ["new.jsonl"]


def test_corrupt_sidecar_is_tolerated_in_each_directory(tmp_path, monkeypatch):
    alpha = _enter_project(tmp_path, monkeypatch, "alpha")
    alpha_dir = project.project_sessions_dir()
    alpha_session = _write_session(alpha_dir, "chat.jsonl", ["alpha derived"])
    set_session_title(alpha_session, "Alpha stored")

    beta = _enter_project(tmp_path, monkeypatch, "beta")
    beta_dir = project.project_sessions_dir()
    _write_session(beta_dir, "chat.jsonl", ["beta derived"])
    (beta_dir / ".titles.json").write_text("{ this is not json", encoding="utf-8")

    monkeypatch.chdir(beta)
    assert list_sessions()[0].title == "beta derived"
    assert session_title(beta_dir / "chat.jsonl") == "beta derived"

    monkeypatch.chdir(alpha)
    assert list_sessions()[0].title == "Alpha stored"


def test_listing_rejects_an_unknown_scope(tmp_path, monkeypatch):
    _enter_project(tmp_path, monkeypatch, "alpha")

    with pytest.raises(ValueError):
        list_sessions(scope="everywhere")
    with pytest.raises(ValueError):
        latest_session(scope="everywhere")


def test_pins_sidecar_roundtrip_and_corruption(tmp_path):
    from zenagent.agent.session import read_session_pins, set_session_pin

    session = tmp_path / "s.jsonl"
    session.touch()
    assert read_session_pins(tmp_path) == set()

    assert set_session_pin(session, True) is True
    assert read_session_pins(tmp_path) == {"s.jsonl"}
    assert set_session_pin(session, False) is False
    assert read_session_pins(tmp_path) == set()

    (tmp_path / ".pins.json").write_text("{broken", encoding="utf-8")
    assert read_session_pins(tmp_path) == set()


def test_set_session_pin_rejects_missing_file(tmp_path):
    from zenagent.agent.session import set_session_pin

    with pytest.raises(ValueError):
        set_session_pin(tmp_path / "nope.jsonl", True)


def test_archive_sidecar_roundtrip_and_corruption(tmp_path):
    from zenagent.agent.session import read_session_archived, set_session_archived

    session = tmp_path / "s.jsonl"
    session.touch()
    assert read_session_archived(tmp_path) == {}

    stamp = set_session_archived(session, True)
    assert stamp > 0
    assert read_session_archived(tmp_path) == {"s.jsonl": stamp}
    assert set_session_archived(session, False) == 0.0
    assert read_session_archived(tmp_path) == {}

    (tmp_path / ".archive.json").write_text("{broken", encoding="utf-8")
    assert read_session_archived(tmp_path) == {}
    (tmp_path / ".archive.json").write_text('{"s.jsonl": 1}', encoding="utf-8")
    assert read_session_archived(tmp_path) == {"s.jsonl": 1.0}


def test_set_session_archived_rejects_missing_or_non_jsonl(tmp_path):
    from zenagent.agent.session import set_session_archived

    with pytest.raises(ValueError):
        set_session_archived(tmp_path / "nope.jsonl", True)
    (tmp_path / "notes.txt").touch()
    with pytest.raises(ValueError):
        set_session_archived(tmp_path / "notes.txt", True)


def test_listing_filters_archived_by_mode(isolated_sessions):
    from zenagent.agent.session import list_sessions, set_session_archived

    isolated_sessions.mkdir(parents=True)
    _write_session(isolated_sessions, "keep.jsonl", ["one"])
    gone = _write_session(isolated_sessions, "gone.jsonl", ["two"])
    set_session_archived(gone, True)

    def names(mode):
        return [info.path.name for info in list_sessions(archived=mode)]

    assert "gone.jsonl" not in names("exclude")
    assert set(names("include")) == {"keep.jsonl", "gone.jsonl"}
    assert names("only") == ["gone.jsonl"]
    only = list_sessions(archived="only")[0]
    assert only.archived is True and only.archived_at > 0
    with pytest.raises(ValueError):
        list_sessions(archived="sometimes")


def test_listing_hides_header_only_files_that_are_archived(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    # An archived session stops being "intentional": it is put away on
    # purpose, so the pins/name keep-alives must not resurrect it in exclude.
    from zenagent.agent.session import (
        list_sessions,
        set_session_archived,
        set_session_pin,
        set_session_title,
    )

    for name in ("named.jsonl", "pinned.jsonl"):
        (isolated_sessions / name).write_text(
            json.dumps({"type": "session", "version": 1, "createdAt": 1}) + "\n",
            encoding="utf-8",
        )
        set_session_archived(isolated_sessions / name, True)
    set_session_title(isolated_sessions / "named.jsonl", "Named")
    set_session_pin(isolated_sessions / "pinned.jsonl", True)

    names = {info.path.name for info in list_sessions()}
    assert names == set()


def test_latest_session_skips_archived(isolated_sessions):
    isolated_sessions.mkdir(parents=True)
    from zenagent.agent.session import latest_session, set_session_archived

    old = isolated_sessions / "20260101-000000.jsonl"
    new = isolated_sessions / "20260102-000000.jsonl"
    for path in (old, new):
        path.write_text(
            json.dumps({"type": "session", "version": 1, "createdAt": 1}) + "\n",
            encoding="utf-8",
        )
    set_session_archived(new, True)
    assert latest_session() == old


# ---------------------------------------------------------------------------
# Side-channel records: session header, append_meta, tolerant loading
# ---------------------------------------------------------------------------


async def test_first_append_writes_session_header(tmp_path):
    path = tmp_path / "s.jsonl"
    session = Session(path)
    await session.append(user("hello"))
    await session.append(assistant("hi"))

    first_line = json.loads(path.read_text().splitlines()[0])
    assert first_line["type"] == "session"
    assert first_line["id"] == "s"
    assert isinstance(first_line["createdAt"], int)
    assert first_line["app"] == "zenagent"
    assert first_line["appVersion"]
    assert first_line["cwd"]

    reloaded = Session(path)
    messages = reloaded.load()
    assert [m.content for m in messages if isinstance(m, UserMessage)] == ["hello"]
    assert reloaded.warnings == [], "side-channel records must never warn"
    assert reloaded.header is not None
    assert reloaded.header["type"] == "session"


async def test_header_written_once_and_never_on_resume(tmp_path):
    path = tmp_path / "s.jsonl"
    await Session(path).append(user("one"))
    await Session(path).append(user("two"))
    lines = path.read_text().splitlines()
    assert sum(1 for line in lines if json.loads(line).get("type") == "session") == 1

    # A legacy file with messages but no header keeps working unchanged.
    legacy = tmp_path / "legacy.jsonl"
    legacy.write_text(json.dumps(user("old").to_json()) + "\n")
    await Session(legacy).append(user("new"))
    legacy_lines = legacy.read_text().splitlines()
    assert len(legacy_lines) == 2
    assert all(json.loads(line).get("role") for line in legacy_lines)
    assert Session(legacy).load()[0].content == "old"


async def test_append_meta_records_are_collected_not_messages(tmp_path):
    path = tmp_path / "s.jsonl"
    session = Session(path)
    await session.append(user("hello"))
    session.append_meta({"type": "run_end", "termination": "stop", "turns": 3})

    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert [record.get("type") for record in lines] == ["session", None, "run_end"]
    assert lines[2]["termination"] == "stop"
    assert isinstance(lines[2]["timestamp"], int)

    reloaded = Session(path)
    messages = reloaded.load()
    assert len(messages) == 1
    assert reloaded.warnings == []
    assert [record["type"] for record in reloaded.records] == ["session", "run_end"]
    assert reloaded.header["type"] == "session"


async def test_append_meta_is_timestamped_and_header_leads(tmp_path):
    path = tmp_path / "s.jsonl"
    session = Session(path)
    session.append_meta({"type": "mode", "mode": "plan"})
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert [record["type"] for record in lines] == ["session", "mode"]
    assert isinstance(lines[1]["timestamp"], int)


async def test_append_meta_swallows_os_errors(tmp_path):
    directory = tmp_path / "s.jsonl"
    directory.mkdir()  # a directory where the file should be
    session = Session(directory)
    session.append_meta({"type": "run_end", "termination": "stop"})  # no raise
    with pytest.raises(OSError):
        await session.append(user("boom"))  # message append still fails loudly


async def test_derived_from_records_provenance(tmp_path):
    path = tmp_path / "s.jsonl"
    session = Session(path)
    await session.append(user("one"))
    await session.append(user("two"))

    rewritten = Session(session.rewrite([user("one")], keep=records.keep_for_rewrite()))
    rewritten.load()
    assert rewritten.header["derivedFrom"] == "s"

    forked_path = session.fork_at(1, keep=records.keep_for_rewrite())
    forked = Session(forked_path)
    forked.load()
    assert forked.header["derivedFrom"] == "s"
    assert forked.header["id"] == forked_path.stem

    fresh = Session(tmp_path / "fresh.jsonl")
    await fresh.append(user("x"))
    fresh.load()
    assert "derivedFrom" not in fresh.header


async def test_side_channel_line_without_type_warns_like_before(tmp_path):
    path = tmp_path / "s.jsonl"
    path.write_text('{"role": "assistant"}\n')
    reloaded = Session(path)
    reloaded.load()
    assert reloaded.warnings, "role-bearing garbage still warns"


def test_plain_user_message_json_has_no_steering_key():
    assert user("hello").to_json() == {
        "role": "user",
        "content": "hello",
        "timestamp": 1,
    }


def test_steering_round_trips_and_only_true_serializes():
    message = UserMessage(content="nudge", timestamp=1, steering=True)
    assert message.to_json()["steering"] is True
    assert message_from_json(message.to_json()) == message

    stored = message_from_json(
        {"role": "user", "content": "x", "timestamp": 1, "steering": "yes"}
    )
    assert stored.steering is False


def assistant_call(call_id: str = "c1") -> AssistantMessage:
    return AssistantMessage(
        content=[ToolCall(id=call_id, name="read_file", arguments={})],
        provider="test",
        model="m",
        usage=Usage(),
        stop_reason="tool_use",
        timestamp=2,
    )


async def test_records_survive_load(isolated_sessions):
    session = Session(isolated_sessions / "s.jsonl")
    await session.append(user("hi"))
    session.append_meta({"type": "tool_end", "call_id": "c1", "duration_ms": 5})
    session.append_meta({"type": "compaction", "tokensBefore": 10})

    loaded = Session(session.path)
    loaded.load()

    assert [record["type"] for record in loaded.records] == [
        "session",
        "tool_end",
        "compaction",
    ]


async def test_boundary_cut_replays_the_latest_segment(isolated_sessions):
    """A compaction boundary cuts replay: only the summary segment survives."""
    path = isolated_sessions / "s.jsonl"
    session = Session(path, boundary=records.is_compaction)
    for message in [user("old"), assistant("done")]:
        await session.append(message)
    session.append_meta({"type": "compaction", "tokensBefore": 10})
    await session.append(user("summary"))

    cut = Session(path, boundary=records.is_compaction)
    messages = cut.load()
    assert [m.content for m in messages if isinstance(m, UserMessage)] == ["summary"]
    assert cut.segment_start == 2
    # Records stay complete: the whole file remains the audit trail.
    assert [record["type"] for record in cut.records] == ["session", "compaction"]


async def test_stacked_boundaries_keep_only_the_latest_segment(isolated_sessions):
    path = isolated_sessions / "s.jsonl"
    for message in [user("a"), user("b")]:
        await Session(path).append(message)
    session = Session(path)
    session.append_meta({"type": "compaction", "tokensBefore": 10})
    await session.append(user("summary one"))
    session.append_meta({"type": "compaction", "tokensBefore": 20})
    await session.append(user("summary two"))

    cut = Session(path, boundary=records.is_compaction)
    messages = cut.load()
    assert [m.content for m in messages if isinstance(m, UserMessage)] == [
        "summary two"
    ]
    assert cut.segment_start == 3


async def test_boundary_without_following_messages_is_not_yet_effective(isolated_sessions):
    """A torn tail right after the boundary replays the transcript, not ``[]``."""
    path = isolated_sessions / "s.jsonl"
    session = Session(path)
    for message in [user("old"), assistant("done")]:
        await session.append(message)
    session.append_meta({"type": "compaction", "tokensBefore": 10})
    with path.open("a") as handle:  # torn summary line
        handle.write('{"role": "user", "content": [{"type": "te')

    cut = Session(path, boundary=records.is_compaction)
    messages = cut.load()
    assert [m.content for m in messages if isinstance(m, UserMessage)] == ["old"]
    assert cut.segment_start is None


async def test_trailing_carried_boundary_replays_everything(isolated_sessions):
    """Rewrite/fork files carry compaction records at the tail; they replay fully."""
    source = Session(isolated_sessions / "s.jsonl", boundary=records.is_compaction)
    for message in [user("one"), user("two")]:
        await source.append(message)
    source.append_meta({"type": "compaction", "tokensBefore": 10})
    await source.append(user("summary"))
    live = list(source.messages)
    assert [m.content for m in live if isinstance(m, UserMessage)] == ["summary"]

    rewritten = Session(
        source.rewrite(live, keep=records.keep_for_rewrite()),
        boundary=records.is_compaction,
    )
    messages = rewritten.load()
    assert messages == live
    assert rewritten.segment_start is None


async def test_without_boundary_or_matches_replay_is_complete(isolated_sessions):
    path = isolated_sessions / "s.jsonl"
    session = Session(path, boundary=lambda record: False)
    for message in [user("a"), assistant("b")]:
        await session.append(message)
    session.append_meta({"type": "compaction", "tokensBefore": 10})
    await session.append(user("summary"))

    messages = session.load()
    assert len(messages) == 3
    assert session.segment_start is None


async def test_append_after_cut_extends_the_replayed_segment(isolated_sessions):
    path = isolated_sessions / "s.jsonl"
    session = Session(path, boundary=records.is_compaction)
    await session.append(user("old"))
    session.append_meta({"type": "compaction", "tokensBefore": 10})
    await session.append(user("summary"))
    session.load()

    await session.append(user("next"))
    expected = Session(path, boundary=records.is_compaction)
    assert session.messages == expected.load()
    assert [m.content for m in expected.messages if isinstance(m, UserMessage)] == [
        "summary",
        "next",
    ]
    assert expected.segment_start == 1


async def test_carry_records_keeps_live_calls_and_compactions(isolated_sessions):
    source = Session(isolated_sessions / "source.jsonl")
    messages = [user("go"), assistant_call("c1")]
    for message in messages:
        await source.append(message)
    source.append_meta({"type": "tool_end", "call_id": "c1", "duration_ms": 5})
    source.append_meta({"type": "tool_end", "call_id": "gone", "duration_ms": 6})
    source.append_meta({"type": "compaction", "tokensBefore": 10})
    source.append_meta({"type": "run_start"})

    carried = source.carry_records(messages, keep=records.keep_for_rewrite())

    assert [(record["type"], record.get("call_id")) for record in carried] == [
        ("tool_end", "c1"),
        ("compaction", None),
    ]


async def test_carry_records_can_skip_tool_end(isolated_sessions):
    source = Session(isolated_sessions / "source.jsonl")
    messages = [user("go"), assistant_call("c1")]
    for message in messages:
        await source.append(message)
    source.append_meta({"type": "tool_end", "call_id": "c1", "duration_ms": 5})
    source.append_meta({"type": "compaction", "tokensBefore": 10})

    carried = source.carry_records(
        messages, keep=records.keep_for_rewrite(keep_tool_end=False)
    )

    assert [record["type"] for record in carried] == ["compaction"]


async def test_rewrite_carries_records_for_kept_calls(isolated_sessions):
    source = Session(isolated_sessions / "source.jsonl")
    messages = [user("go"), assistant_call("c1")]
    for message in messages:
        await source.append(message)
    source.append_meta({"type": "tool_end", "call_id": "c1", "duration_ms": 5})
    source.append_meta({"type": "compaction", "tokensBefore": 10})

    reloaded = Session(source.rewrite(messages, keep=records.keep_for_rewrite()))
    reloaded.load()

    assert [record["type"] for record in reloaded.records] == [
        "session",
        "tool_end",
        "compaction",
    ]


async def test_read_info_uses_header_creation_model_and_lineage(isolated_sessions):
    session = Session(isolated_sessions / "s.jsonl", derived_from="parent")
    await session.append(user("hi"))
    await session.append(assistant("hello"))

    info = session.read_info(titles={})

    assert info.created_at == session.header["createdAt"]
    assert info.model == "m"
    assert info.derived_from == "parent"
    assert info.mtime == session.path.stat().st_mtime


def test_read_info_falls_back_to_mtime_without_a_header(isolated_sessions):
    path = isolated_sessions / "legacy.jsonl"
    isolated_sessions.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(user("hi").to_json()) + "\n", encoding="utf-8")

    info = Session(path).read_info(titles={})

    assert info.created_at == info.mtime
    assert info.model == ""
    assert info.derived_from == ""


async def test_carry_records_sees_records_appended_after_load(isolated_sessions):
    source = Session(isolated_sessions / "s.jsonl")
    messages = [user("go"), assistant_call("c1")]
    for message in messages:
        await source.append(message)
    source.load()
    source.append_meta({"type": "tool_end", "call_id": "c1", "duration_ms": 5})

    carried = source.carry_records(messages, keep=records.keep_for_rewrite())

    assert [record["type"] for record in carried] == ["tool_end"]


async def test_carry_records_default_carries_structurally(isolated_sessions):
    """Without a predicate the kernel only applies the call-id rule."""
    source = Session(isolated_sessions / "source.jsonl")
    messages = [user("go"), assistant_call("c1")]
    for message in messages:
        await source.append(message)
    source.append_meta({"type": "tool_end", "call_id": "c1"})
    source.append_meta({"type": "tool_end", "call_id": "gone"})
    source.append_meta({"type": "compaction", "tokensBefore": 10})
    source.append_meta({"type": "run_start"})
    source.append_meta({"type": "future-kind"})

    carried = source.carry_records(messages)

    assert [(record["type"], record.get("call_id")) for record in carried] == [
        ("tool_end", "c1"),
        ("compaction", None),
        ("run_start", None),
        ("future-kind", None),
    ]


def test_kernel_does_not_know_record_kinds():
    """The record vocabulary belongs to app/; agent/ must not name a kind."""
    kernel = Path(__file__).resolve().parent.parent / "zenagent" / "agent"
    literals = ("tool_end", "compaction", "run_start", "run_end", "retry", "mode")
    offenders = []
    for source in kernel.rglob("*.py"):
        text = source.read_text()
        for kind in literals:
            if f'"{kind}"' in text:
                offenders.append(f"{source.name}: {kind}")
    assert offenders == []


async def test_side_channel_records_round_trip(isolated_sessions):
    """Every kind this build writes survives a reload; rewrite keeps the two
    kinds that still describe the transcript and drops the run-scoped ones."""
    session = Session(isolated_sessions / "records.jsonl")
    messages = [user("go"), assistant_call("c1")]
    for message in messages:
        await session.append(message)
    for record in (
        records.run_start(),
        records.tool_end("c1", "read_file", 5, False, None),
        records.retry(attempt=1, max_retries=2, delay_ms=100, error="503", model="m"),
        records.mode("plan"),
        records.compaction(10, "auto"),
        records.run_end(termination="stop", turns=1),
        {"type": "future-kind", "payload": 1},
    ):
        session.append_meta(record)

    reloaded = Session(session.path)
    reloaded.load()
    kinds = [record["type"] for record in reloaded.records]
    assert kinds == ["session", *[kind for kind in (
        "run_start", "tool_end", "retry", "mode", "compaction", "run_end", "future-kind"
    )]]

    carried = reloaded.carry_records(messages, keep=records.keep_for_rewrite())
    # P2: unknown kinds are carried verbatim now (see test_app_records).
    assert [record["type"] for record in carried] == [
        "tool_end",
        "compaction",
        "future-kind",
    ]


def test_rewrite_and_fork_at_require_the_keep_predicate():
    """``keep`` is mandatory: the kernel must not silently carry everything."""
    import inspect

    for method in (Session.rewrite, Session.fork_at):
        parameter = inspect.signature(method).parameters["keep"]
        assert parameter.default is inspect.Parameter.empty


async def test_concurrent_append_preserves_order(tmp_path):
    """Session writes leave the loop (to_thread) but order is the contract:
    even gathered appends land in submission order (2026-11-08 review)."""
    import asyncio

    path = tmp_path / "ordered.jsonl"
    session = Session(path)
    messages = [user(f"m-{i:03d}") for i in range(100)]

    await asyncio.gather(*(session.append(message) for message in messages))

    lines = path.read_text(encoding="utf-8").splitlines()
    payloads = [json.loads(line) for line in lines]
    texts = [payload["content"] for payload in payloads if "content" in payload]
    assert texts == [f"m-{i:03d}" for i in range(100)]


async def test_meta_and_message_writes_never_tear(tmp_path):
    """Concurrent message appends (worker threads) and meta writes (loop
    thread) must interleave only at whole-line granularity — one write call
    per line, serialized (2026-11-08 followups #2)."""
    import asyncio
    import threading

    path = tmp_path / "torn.jsonl"
    session = Session(path)
    write_calls: list[int] = []
    real_write = session._write_line

    def counting_write(payload):
        write_calls.append(threading.get_ident())
        real_write(payload)

    session._write_line = counting_write
    await session.append(user("hello"))  # first append also writes the header
    assert len(write_calls) == 2  # header + message, each ONE whole line
    await session.append(user("second"))
    assert len(write_calls) == 3  # this message alone: payload + newline in ONE call

    session._write_line = real_write
    async def hammer():
        tasks = [session.append(user(f"m-{i:03d}")) for i in range(50)]
        for i in range(50):
            session.append_meta({"type": "tool_end", "call_id": f"c{i}"})
            await asyncio.sleep(0)
        await asyncio.gather(*tasks)

    await hammer()
    lines = path.read_text(encoding="utf-8").splitlines()
    payloads = [json.loads(line) for line in lines]  # torn lines raise here
    assert sum(1 for p in payloads if p.get("type") == "tool_end") == 50
    assert sum(1 for p in payloads if str(p.get("content", "")).startswith("m-")) == 50


def test_session_helpers_accept_an_explicit_root(tmp_path):
    from zenagent import project

    root = tmp_path / "project"
    root.mkdir()

    path = unique_session_path(root=root)

    assert path.parent == project.project_sessions_dir(root=root)
    assert latest_session(root=root) is None


def test_a_new_session_header_records_the_explicit_root(tmp_path):
    import json

    root = tmp_path / "project"
    root.mkdir()
    session = Session(unique_session_path(root=root), cwd=root)

    session.materialize()

    header = json.loads(session.path.read_text(encoding="utf-8").splitlines()[0])
    assert header["cwd"] == str(root)


def test_newer_session_file_warns_on_load(tmp_path):
    """P2: RECORD_VERSION was written but never read; a newer file must say so."""
    import json as json_mod

    from zenagent.agent.session import Session

    path = tmp_path / "future.jsonl"
    header = {
        "type": "session",
        "version": 999,
        "id": "future",
        "createdAt": 0,
        "cwd": "/x",
        "app": "zenagent",
        "appVersion": "0",
    }
    message = {
        "role": "user",
        "content": [{"type": "text", "text": "hi"}],
        "timestamp": 0,
    }
    path.write_text(
        json_mod.dumps(header) + "\n" + json_mod.dumps(message) + "\n",
        encoding="utf-8",
    )
    session = Session(path)
    session.load()
    assert any("999" in warning for warning in session.warnings)


def test_window_selector_rescopes_the_replay(tmp_path):
    """A window record may project the current replay buffer (pi learnings ①).

    The kernel never learns what a branch is: it hands the record and the
    messages read so far to the selector and adopts the returned projection;
    later messages append to it. An out-of-range result is ignored — a torn
    or corrupt record must never lose the transcript.
    """
    path = tmp_path / "s.jsonl"

    def window(record, messages):
        if record.get("type") == "branch":
            cut, skip = record["cut"], record["skip"]
            if 0 <= cut and skip >= 1 and cut + skip <= len(messages):
                return messages[:cut] + messages[cut + skip :]
        return None

    session = Session(path, window=window)
    for text in ("a", "b", "c"):
        session._append_sync(UserMessage(content=text, timestamp=1))
    session.append_meta({"type": "branch", "cut": 1, "skip": 2})
    session._append_sync(UserMessage(content="after", timestamp=2))

    loaded = Session(path, window=window).load()
    assert [m.content for m in loaded] == ["a", "after"]

    # an out-of-range record is ignored: the earlier rescope still holds
    session.append_meta({"type": "branch", "cut": 99, "skip": 1})
    assert [m.content for m in Session(path, window=window).load()] == ["a", "after"]


def test_list_sessions_root_pins_the_project_not_the_process_cwd(tmp_path):
    from zenagent import project

    here = tmp_path / "here"
    there = tmp_path / "there"
    for root, text in ((here, "in here"), (there, "in there")):
        root.mkdir()
        target = project.project_sessions_dir(root=root)
        target.mkdir(parents=True)
        (target / "20260101-000000.jsonl").write_text(
            json.dumps({"role": "user", "content": text, "timestamp": 1}) + "\n",
            encoding="utf-8",
        )

    from_here = list_sessions(limit=10, root=here)
    from_there = list_sessions(limit=10, root=there)
    assert [info.title for info in from_here] == ["in here"]
    assert [info.title for info in from_there] == ["in there"]


def test_resume_reference_names_a_path_or_a_bare_session_id(tmp_path, monkeypatch):
    from zenagent import project
    from zenagent.agent import session as session_store

    monkeypatch.setattr(project, "all_session_dirs", lambda: [tmp_path / "sessions"])
    store = tmp_path / "sessions"
    store.mkdir()
    target = store / "20260101-120000.jsonl"
    target.write_text('{"type": "session", "id": "20260101-120000"}\n')

    # A real path wins as given, and a bare id resolves inside the store.
    assert session_store.resolve_session_reference(target) == target
    assert session_store.resolve_session_reference("20260101-120000") == target
    # Anything that is neither an existing path nor a safe id resolves to nothing.
    assert session_store.resolve_session_reference("20260101-999999") is None
    assert session_store.resolve_session_reference("../escape") is None
