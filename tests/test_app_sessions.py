"""SessionManager: listing, forking, trash deletion, scoping and legacy adoption."""

from pathlib import Path
from types import SimpleNamespace

import pytest

import zenagent.agent.session as session_module
from zenagent import project
from zenagent.agent.session import (
    Session,
    read_session_titles,
    session_title,
    set_session_title,
)
from zenagent.app.sessions.manager import SessionManager, adopt_legacy_session
from zenagent.types import AssistantMessage, TextContent, Usage, UserMessage


async def test_fork_copies_messages_and_switches(session_runtime):
    runtime = session_runtime
    manager = SessionManager(runtime)
    original = manager.current()
    await runtime.agent.prompt("hello")

    forked = await manager.fork()

    assert forked != original and forked.is_file()
    assert manager.current() == forked
    assert len(runtime.agent.messages) == 2  # user + assistant copied over


async def test_fork_of_another_saved_session_lands_beside_it_and_keeps_the_slot(
    session_runtime,
):
    runtime = session_runtime
    manager = SessionManager(runtime)
    await runtime.agent.prompt("hello")
    current = manager.current()
    original = current.read_text(encoding="utf-8")
    # A neighbour nobody holds: the sidebar lists it, the slot does not.
    neighbour = current.with_name("20260101-000000.jsonl")
    neighbour.write_text(original, encoding="utf-8")

    forked = await manager.fork(neighbour)

    assert manager.current() == current  # the open conversation never moves
    assert forked.parent == neighbour.parent and forked.is_file()
    entries = {entry.path: entry for entry in manager.entries()}
    assert entries[forked].derived_from == neighbour.stem
    assert neighbour.read_text(encoding="utf-8") == original


async def test_fork_of_a_missing_session_is_a_value_error(session_runtime):
    manager = SessionManager(session_runtime)

    with pytest.raises(ValueError):
        await manager.fork(manager.current().with_name("absent.jsonl"))


async def test_delete_moves_to_trash_instead_of_unlink(session_runtime):
    runtime = session_runtime
    manager = SessionManager(runtime)
    await runtime.agent.prompt("hello")
    path = manager.current()

    trashed = manager.delete(path)

    assert not path.exists()
    assert trashed.exists() and trashed.parent.name == ".trash"


async def test_deleting_an_unsaved_session_starts_a_new_one(session_runtime):
    manager = SessionManager(session_runtime)
    path = manager.current()
    assert not path.exists()

    manager.delete(path)

    assert manager.current() != path


async def test_rename_updates_the_listed_title(session_runtime):
    runtime = session_runtime
    manager = SessionManager(runtime)
    await runtime.agent.prompt("hello there")
    path = manager.current()

    stored = manager.rename(path, "  Renamed   chat ")

    assert stored == "Renamed chat"
    entry = next(entry for entry in manager.entries() if entry.path == path)
    assert entry.title == "Renamed chat"


async def test_rename_rejects_a_missing_session_path(session_runtime, tmp_path):
    manager = SessionManager(session_runtime)

    with pytest.raises(ValueError):
        manager.rename(tmp_path / "does-not-exist.jsonl", "name")


async def test_rename_rejects_a_blank_title(session_runtime):
    manager = SessionManager(session_runtime)
    path = manager.current()

    with pytest.raises(ValueError):
        manager.rename(path, "   ")


async def test_fork_gets_a_derived_title_not_the_old_name(session_runtime):
    runtime = session_runtime
    manager = SessionManager(runtime)
    await runtime.agent.prompt("hello")
    original = manager.current()
    manager.rename(original, "Custom name")

    forked = await manager.fork()

    entry = next(entry for entry in manager.entries() if entry.path == forked)
    assert entry.title == "hello"  # derived from the copied first user message


# ---------------------------------------------------------------------------
# Project scoping: entries(scope=...) and legacy adoption
# ---------------------------------------------------------------------------


def _enter_project(base: Path, monkeypatch, name: str) -> Path:
    """Turn ``base/name`` into a git repo and make it the current project."""
    root = base / name
    (root / ".git").mkdir(parents=True)
    monkeypatch.chdir(root)
    project.write_project_meta()
    return root


def _rebind_sessions_to_projects(monkeypatch) -> None:
    """Undo the app_env fixture's flat sessions dir: use per-project storage."""
    monkeypatch.setattr(
        session_module,
        "sessions_dir",
        lambda *, root=None: project.project_sessions_dir(root=root),
    )


def _write_session(directory: Path, name: str, texts: list[str]) -> Path:
    path = directory / name
    session = Session(path)
    for index, text in enumerate(texts):
        session._append_sync(UserMessage(content=text, timestamp=index))
    return path


def _legacy_session(
    base: Path, name: str = "old.jsonl", text: str = "legacy chat"
) -> Path:
    legacy = project.legacy_sessions_dir()
    legacy.mkdir(parents=True, exist_ok=True)
    return _write_session(legacy, name, [text])


def _manager_without_runtime() -> SessionManager:
    """``adopt`` never touches the Runtime; the CLI uses it with no API key."""
    return SessionManager(SimpleNamespace(root=None))


def test_adopt_legacy_session_moves_file_and_title(tmp_path, monkeypatch):
    source = _legacy_session(tmp_path)
    set_session_title(source, "Old saved name")
    _enter_project(tmp_path, monkeypatch, "alpha")
    target_dir = project.project_sessions_dir()

    adopted = adopt_legacy_session(source)

    assert adopted == target_dir / "old.jsonl"
    assert adopted.is_file()
    assert not source.exists()
    assert session_title(adopted) == "Old saved name"
    assert read_session_titles(target_dir) == {"old.jsonl": "Old saved name"}
    # Legacy data is read-only: adoption moves the title but not the old sidecar.
    assert read_session_titles(project.legacy_sessions_dir()) == {
        "old.jsonl": "Old saved name"
    }
    assert [
        message.content
        for message in Session(adopted).load()
        if isinstance(message, UserMessage)
    ] == ["legacy chat"]


def test_session_manager_adopt_uses_the_same_move(tmp_path, monkeypatch):
    source = _legacy_session(tmp_path)
    _enter_project(tmp_path, monkeypatch, "alpha")

    adopted = _manager_without_runtime().adopt(source)

    assert adopted == project.project_sessions_dir() / "old.jsonl"
    assert adopted.is_file() and not source.exists()


def test_adopt_legacy_session_resolves_an_explicit_cwd(tmp_path):
    source = _legacy_session(tmp_path)
    repo = tmp_path / "gamma"
    (repo / ".git").mkdir(parents=True)

    adopted = adopt_legacy_session(source, cwd=repo)

    assert adopted.parent == project.project_sessions_dir(cwd=repo)
    assert adopted.is_file() and not source.exists()


def test_adopt_never_overwrites_an_existing_project_session(tmp_path, monkeypatch):
    _enter_project(tmp_path, monkeypatch, "alpha")
    target_dir = project.project_sessions_dir()
    existing = _write_session(target_dir, "chat.jsonl", ["project chat"])
    set_session_title(existing, "Project name")
    source = _legacy_session(tmp_path, "chat.jsonl", "legacy chat")
    set_session_title(source, "Legacy name")

    adopted = adopt_legacy_session(source)

    assert adopted.name == "chat-1.jsonl"
    assert [
        message.content
        for message in Session(existing).load()
        if isinstance(message, UserMessage)
    ] == ["project chat"]
    assert session_title(existing) == "Project name"
    assert session_title(adopted) == "Legacy name"


def test_adopt_rejects_repeats_and_non_legacy_paths(tmp_path, monkeypatch):
    source = _legacy_session(tmp_path)
    _enter_project(tmp_path, monkeypatch, "alpha")
    adopted = adopt_legacy_session(source)

    with pytest.raises(ValueError):
        adopt_legacy_session(source)  # the legacy file is gone
    with pytest.raises(ValueError):
        adopt_legacy_session(adopted)  # already inside the current project
    stray = tmp_path / "stray.jsonl"
    stray.write_text("", encoding="utf-8")
    with pytest.raises(ValueError):
        adopt_legacy_session(stray)


async def test_a_new_session_has_no_file_until_the_first_message(session_runtime):
    manager = SessionManager(session_runtime)
    path = await manager.new()

    assert not path.exists()
    assert manager.current() == path

    await session_runtime.agent.prompt("hello")

    assert path.is_file()


async def test_entries_show_the_unsaved_current_session(session_runtime):
    # A new conversation has no file yet, but it is the one on screen: the
    # list must let a frontend show (and re-select) it.
    manager = SessionManager(session_runtime)
    current = await manager.new()

    entries = manager.entries()

    assert [entry.path for entry in entries] == [current]
    assert entries[0].current is True
    assert entries[0].messages == 0
    assert entries[0].title  # localized placeholder, never blank

    await session_runtime.agent.prompt("hello")

    listed = [entry for entry in manager.entries() if entry.path == current]
    assert len(listed) == 1  # the real row replaces the placeholder


async def test_renaming_an_unsaved_session_materializes_it(session_runtime):
    manager = SessionManager(session_runtime)
    path = manager.current()
    assert not path.exists()

    stored = manager.rename(path, "Named before typing")

    assert stored == "Named before typing"
    assert path.is_file()
    assert manager.entries()[0].title == "Named before typing"


async def test_entries_list_every_saved_session(
    runtime_factory, tmp_path, monkeypatch
):
    # The sidebar pages a project ten rows at a time, so a global cap it never
    # asked for only lost the tail: a session one row below the cut vanished
    # from the list the moment the person switched away from it.
    alpha = _enter_project(tmp_path, monkeypatch, "alpha")
    _rebind_sessions_to_projects(monkeypatch)
    session_runtime = await runtime_factory(root=alpha)
    manager = SessionManager(session_runtime)
    directory = project.project_sessions_dir(root=alpha)
    directory.mkdir(parents=True, exist_ok=True)
    saved = [
        _write_session(directory, f"saved-{index:03}.jsonl", [f"chat {index}"])
        for index in range(120)
    ]

    entries = manager.entries()

    listed = {entry.path for entry in entries}
    assert set(saved) <= listed
    assert len(entries) == len(saved) + 1  # plus the unsaved current session


async def test_entries_include_a_live_session_without_a_transcript(
    runtime_factory, tmp_path, monkeypatch
):
    # A run streaming in a sibling slot has no file yet (the transcript lands
    # at the turn's end): a listing that only reads files drops it the moment
    # the person switches away, and the sidebar cannot find the conversation.
    alpha = _enter_project(tmp_path, monkeypatch, "alpha")
    _rebind_sessions_to_projects(monkeypatch)
    session_runtime = await runtime_factory(root=alpha)
    manager = SessionManager(session_runtime)
    live = project.project_sessions_dir(root=alpha) / "20260101-000000.jsonl"
    assert not live.exists()

    entries = manager.entries(scope="all", live=[live])

    row = next(entry for entry in entries if entry.path == live)
    assert row.current is False
    assert row.project == "alpha"
    assert row.project_path == str(alpha.resolve())
    assert row.title  # localized placeholder, never blank
    paths = [entry.path for entry in entries]
    assert paths.index(live) > paths.index(manager.current())  # current stays first
    assert not live.exists()  # a listing never writes a transcript


async def test_entries_do_not_repeat_a_live_session(
    runtime_factory, tmp_path, monkeypatch
):
    alpha = _enter_project(tmp_path, monkeypatch, "alpha")
    _rebind_sessions_to_projects(monkeypatch)
    session_runtime = await runtime_factory(root=alpha)
    manager = SessionManager(session_runtime)
    saved = _write_session(
        project.project_sessions_dir(root=alpha), "saved.jsonl", ["chat"]
    )

    entries = manager.entries(scope="all", live=[saved, manager.current()])

    assert [entry.path for entry in entries].count(saved) == 1
    assert [entry.path for entry in entries].count(manager.current()) == 1


async def test_entries_defaults_to_the_current_project(
    runtime_factory, tmp_path, monkeypatch
):
    alpha = _enter_project(tmp_path, monkeypatch, "alpha")
    _rebind_sessions_to_projects(monkeypatch)
    session_runtime = await runtime_factory(root=alpha)
    manager = SessionManager(session_runtime)
    await manager.new()
    await session_runtime.agent.prompt("alpha chat")

    other = tmp_path / "beta"
    (other / ".git").mkdir(parents=True)
    project.write_project_meta(root=other)
    other_session = _write_session(
        project.project_sessions_dir(root=other), "other.jsonl", ["other chat"]
    )
    legacy_session = _legacy_session(tmp_path)

    entries = manager.entries()

    assert [entry.path for entry in entries] == [manager.current()]
    assert entries[0].current is True
    assert entries[0].project == "alpha"
    assert other_session.is_file() and legacy_session.is_file()  # merely not listed


async def test_entries_all_view_labels_each_project(
    runtime_factory, tmp_path, monkeypatch
):
    alpha = _enter_project(tmp_path, monkeypatch, "alpha")
    _rebind_sessions_to_projects(monkeypatch)
    session_runtime = await runtime_factory(root=alpha)
    manager = SessionManager(session_runtime)
    current = await manager.new()
    await session_runtime.agent.prompt("alpha chat")

    other = tmp_path / "beta"
    (other / ".git").mkdir(parents=True)
    project.write_project_meta(root=other)
    other_session = _write_session(
        project.project_sessions_dir(root=other), "other.jsonl", ["other chat"]
    )
    legacy_session = _legacy_session(tmp_path)

    entries = manager.entries(scope="all")
    labels = {entry.path.name: entry.project for entry in entries}
    roots = {entry.path.name: entry.project_path for entry in entries}

    assert labels[other_session.name] == "beta"
    assert labels[legacy_session.name] == ""
    assert labels[current.name] == "alpha"
    assert roots[other_session.name] == str(other.resolve())
    assert roots[current.name] == str((tmp_path / "alpha").resolve())
    assert roots[legacy_session.name] == ""


async def test_pinned_sessions_sort_first(session_runtime):
    runtime = session_runtime
    manager = SessionManager(runtime)
    first = manager.current()
    await runtime.agent.prompt("first")
    await manager.new()
    second = manager.current()
    await runtime.agent.prompt("second")
    assert first != second

    manager.toggle_pin(first)
    entries = manager.entries()
    assert entries[0].path == first and entries[0].pinned is True
    assert entries[1].pinned is False


async def test_fork_carries_subagent_transcripts(session_runtime):
    from zenagent.subagent.store import SubagentStore, subagent_dir

    runtime = session_runtime
    manager = SessionManager(runtime)
    original = manager.current()
    store = SubagentStore(original)
    store.begin("c1", "research", "m")
    store.finish("c1", status="ok", duration_ms=1, cost=0.0, tokens=0)

    forked = await manager.fork()

    assert (subagent_dir(forked) / "c1.jsonl").is_file()
    assert store.load("c1") is not None


async def test_undo_carries_subagent_transcripts(session_runtime):
    from zenagent.subagent.store import SubagentStore, subagent_dir

    runtime = session_runtime
    manager = SessionManager(runtime)
    store = SubagentStore(manager.current())
    store.begin("c1", "research", "m")
    store.finish("c1", status="ok", duration_ms=1, cost=0.0, tokens=0)
    await runtime.agent.prompt("hello")

    result = manager.undo()

    assert result is not None
    _dropped, new_path = result
    assert (subagent_dir(new_path) / "c1.jsonl").is_file()


async def test_delete_trashes_subagent_transcripts(session_runtime):
    from zenagent.subagent.store import SubagentStore, subagent_dir

    runtime = session_runtime
    manager = SessionManager(runtime)
    await runtime.agent.prompt("hello")
    path = manager.current()
    store = SubagentStore(path)
    store.begin("c1", "research", "m")
    store.finish("c1", status="ok", duration_ms=1, cost=0.0, tokens=0)

    manager.delete(path)

    assert not subagent_dir(path).exists()
    assert (path.parent / ".trash" / f"{path.stem}.subagents").is_dir()


async def test_fork_carries_tool_end_records_for_copied_calls(session_runtime):
    from zenagent.agent.session import Session
    from zenagent.types import (
        AssistantMessage,
        TextContent,
        ToolCall,
        ToolResultMessage,
        Usage,
        UserMessage,
    )

    runtime = session_runtime
    manager = SessionManager(runtime)
    await runtime.session.append(UserMessage(content="go", timestamp=1))
    await runtime.session.append(
        AssistantMessage(
            content=[ToolCall(id="c1", name="read_file", arguments={})],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="tool_use",
            timestamp=2,
        )
    )
    await runtime.session.append(
        ToolResultMessage(
            tool_call_id="c1",
            tool_name="read_file",
            content=[TextContent(text="ok")],
            is_error=False,
            timestamp=3,
        )
    )
    runtime.session.append_meta(
        {"type": "tool_end", "call_id": "c1", "duration_ms": 9}
    )

    await manager.fork()

    reloaded = Session(manager.current())
    reloaded.load()
    assert [record["type"] for record in reloaded.records] == [
        "session",
        "tool_end",
    ]


async def test_entries_expose_creation_update_model_and_lineage(session_runtime):
    runtime = session_runtime
    manager = SessionManager(runtime)
    await runtime.session.append(UserMessage(content="hello", timestamp=1))
    await runtime.session.append(
        AssistantMessage(
            content=[TextContent(text="hi")],
            provider="p",
            model="deepseek-chat",
            usage=Usage(),
            stop_reason="stop",
            timestamp=2,
        )
    )
    entry = next(item for item in manager.entries() if item.path == manager.current())

    assert entry.created_at > 0
    assert entry.updated_at == entry.path.stat().st_mtime
    assert entry.model == "deepseek-chat"
    assert entry.derived_from == ""

    forked = await manager.fork()
    forked_entry = next(item for item in manager.entries() if item.path == forked)
    assert forked_entry.derived_from == entry.path.stem


async def test_an_old_zen_session_lists_as_a_normal_coding_session(session_runtime):
    import json

    runtime = session_runtime
    manager = SessionManager(runtime)
    await runtime.agent.prompt("hello")
    path = manager.current()
    (path.parent / ".zen.json").write_text(
        json.dumps(
            {
                path.stem: {
                    "role": "router",
                    "focus": "",
                    "set_at": "2026-01-01T00:00:00.000Z",
                }
            }
        ),
        encoding="utf-8",
    )

    entry = next(entry for entry in manager.entries() if entry.path == path)
    assert not hasattr(entry, "workspace")
    assert entry.messages == 2


async def test_entries_exclude_archived_and_set_archived_roundtrips(session_runtime):
    runtime = session_runtime
    manager = SessionManager(runtime)
    first = manager.current()
    await runtime.agent.prompt("first")
    await manager.new()
    second = manager.current()
    await runtime.agent.prompt("second")

    # Archive the *non-current* session: archiving the on-screen one is the
    # client's two-step (switch to new first), the listing alone cannot.
    stamp = manager.set_archived(first, True)
    assert stamp > 0

    names = [entry.path.name for entry in manager.entries()]
    assert first.name not in names
    assert second.name in names

    only = manager.entries(archived="only")
    assert [entry.path.name for entry in only] == [first.name]
    assert only[0].archived is True and only[0].archived_at == stamp
    wire = only[0].as_wire()
    assert wire["archived"] is True and wire["archived_at"] == stamp

    manager.set_archived(first, False)
    assert manager.set_archived(first, True) > 0  # re-archive is idempotent state
    assert first.name not in [entry.path.name for entry in manager.entries()]


async def test_archived_pinned_session_stays_hidden_until_restored(session_runtime):
    runtime = session_runtime
    manager = SessionManager(runtime)
    first = manager.current()
    await runtime.agent.prompt("first")
    manager.toggle_pin(first)
    await manager.new()

    manager.set_archived(first, True)
    assert first.name not in [entry.path.name for entry in manager.entries()]

    manager.set_archived(first, False)
    restored = next(entry for entry in manager.entries() if entry.path == first)
    assert restored.pinned is True


async def test_set_archived_refuses_an_unsaved_session(session_runtime):
    manager = SessionManager(session_runtime)
    lazy = manager.current()
    assert not lazy.exists()
    with pytest.raises(ValueError):
        manager.set_archived(lazy, True)
