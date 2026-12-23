"""Tests for the memory scope seam."""

from pathlib import Path

from zenagent.agent.memory_scope import MemoryScope
from zenagent.agent.memory_store import MemoryStore


def test_project_scope_matches_todays_layout(tmp_path):
    assert (
        MemoryScope("project", tmp_path).memory_dir()
        == MemoryStore(tmp_path).memory_dir
    )


def test_profile_scope_lives_under_the_agent_home(tmp_path, monkeypatch):
    from zenagent import project

    monkeypatch.setattr(project, "zenagent_home", lambda: tmp_path / "home")
    scope = MemoryScope("profile")
    assert scope.memory_dir() == tmp_path / "home" / "memory"
    store = MemoryStore(Path("/nonexistent"), scope=scope)
    entry = store.write_entry(title="偏好", body="用中文回答", source="ui")
    assert (
        MemoryStore(Path("/nonexistent"), scope=scope).read_entry(entry.id) is not None
    )


def test_profile_scope_is_not_the_project_library(tmp_path):
    """The profile scope never lands in the project's own dot-directory."""
    store = MemoryStore(tmp_path, scope=MemoryScope("profile"))
    assert store.memory_dir != MemoryStore(tmp_path).memory_dir
    assert ".zenagent" not in str(store.memory_dir)
