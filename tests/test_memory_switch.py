"""The memory switch: flag > pref > project config > default off."""


import pytest

from zenagent import settings
from zenagent.app.runtime import memory_switch
from zenagent.project import project_key


@pytest.fixture(autouse=True)
def _isolated_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    settings.clear_cache()


def test_default_is_off(tmp_path):
    assert memory_switch.resolve(flag=None, config_value=None, root=tmp_path) == (
        False,
        "default",
    )


def test_project_config_turns_it_on(tmp_path):
    assert memory_switch.resolve(flag=None, config_value=True, root=tmp_path) == (
        True,
        "project",
    )


def test_pref_beats_project_config(tmp_path):
    memory_switch.set_project_enabled(tmp_path, False)
    assert memory_switch.resolve(flag=None, config_value=True, root=tmp_path) == (
        False,
        "pref",
    )


def test_flag_beats_everything(tmp_path):
    memory_switch.set_project_enabled(tmp_path, False)
    assert memory_switch.resolve(flag=True, config_value=False, root=tmp_path) == (
        True,
        "flag",
    )
    assert memory_switch.resolve(flag=False, config_value=True, root=tmp_path) == (
        False,
        "flag",
    )


def test_clearing_the_pref_falls_back_to_config(tmp_path):
    memory_switch.set_project_enabled(tmp_path, True)
    memory_switch.set_project_enabled(tmp_path, None)
    assert memory_switch.project_pref(tmp_path) is None
    assert memory_switch.resolve(flag=None, config_value=True, root=tmp_path) == (
        True,
        "project",
    )


def test_prefs_are_keyed_per_project(tmp_path):
    first = tmp_path / "a"
    second = tmp_path / "b"
    first.mkdir()
    second.mkdir()
    memory_switch.set_project_enabled(first, True)
    assert memory_switch.resolve(flag=None, config_value=None, root=first)[0] is True
    assert memory_switch.resolve(flag=None, config_value=None, root=second)[0] is False


@pytest.mark.parametrize("junk", [["a"], "yes", 7, None])
def test_dirty_pref_value_reads_as_empty(tmp_path, junk):
    settings.set_pref(memory_switch.MEMORY_PREF, junk)
    settings.clear_cache()
    assert memory_switch.pref_map() == {}
    assert memory_switch.resolve(flag=None, config_value=True, root=tmp_path) == (
        True,
        "project",
    )


def test_non_bool_entries_are_dropped(tmp_path):
    settings.set_pref(memory_switch.MEMORY_PREF, {"x-1111": "on", "y-2222": True})
    settings.clear_cache()
    assert memory_switch.pref_map() == {"y-2222": True}


def test_describe_counts_entries_while_off(tmp_path):
    """A closed project still shows how much memory it holds."""
    from zenagent.agent.memory_store import MemoryStore

    store = MemoryStore(tmp_path)
    store.write_entry(title="旧条目", body="正文", source="test")

    described = memory_switch.describe(tmp_path)
    assert described == {"enabled": False, "source": "default", "entries": 1}


def test_describe_reports_the_layer_that_decided(tmp_path):
    """``source`` is resolved, never taken from the caller: one truth."""
    memory_switch.set_project_enabled(tmp_path, True)
    assert memory_switch.describe(tmp_path) == {
        "enabled": True,
        "source": "pref",
        "entries": 0,
    }


def test_describe_uses_the_key_the_switch_resolves_with(tmp_path):
    """One key shape: the pref a UI writes is the pref the runtime reads."""
    memory_switch.set_project_enabled(tmp_path, True)
    states = memory_switch.pref_map()
    assert list(states) == [project_key(tmp_path)]
