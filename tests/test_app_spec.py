import pytest

from zenagent.app.runtime.agent_profile import AgentProfile
from zenagent.app.runtime.app_spec import ZenAppSpec, load_app_spec, resolve_app_spec


def test_app_spec_validates_invariants():
    spec = ZenAppSpec(
        id="lingqi",
        name="Lingqi AI",
        home_dir_name=".lingqi",
        subagent_profiles=(AgentProfile(id="outliner", description="Plan outline"),),
        rpc_host_handlers={"lingqi.auth": {"status": lambda ctx, p: {}}},
        rpc_slot_handlers={"lingqi.doc": {"tree": lambda ctx, p: {}}},
    )
    assert spec.effective_project_dir_name == ".lingqi"
    assert "outliner" in spec.subagent_profile_map

    with pytest.raises(ValueError, match="both host and slot"):
        ZenAppSpec(
            id="dup",
            name="Dup",
            rpc_host_handlers={"ns": {"op": lambda ctx, p: {}}},
            rpc_slot_handlers={"ns": {"op": lambda ctx, p: {}}},
        )

    with pytest.raises(ValueError):
        ZenAppSpec(id="bad", name="Bad", home_dir_name="no-dot")
    with pytest.raises(ValueError):
        ZenAppSpec(id="bad2", name="Bad2", home_dir_name="../escape")

    with pytest.raises(ValueError):
        ZenAppSpec(
            id="dup-sub",
            name="DupSub",
            subagent_profiles=(AgentProfile(id="a"), AgentProfile(id="a")),
        )


def test_resolve_app_spec_never_hijacks_without_explicit_selector(monkeypatch):
    called = []

    def _boom_eps(**kwargs):
        called.append(kwargs)
        return []

    monkeypatch.setattr("zenagent.app.runtime.app_spec.entry_points", _boom_eps)
    assert resolve_app_spec(explicit=None, cli_app=None, env={}) is None
    assert called == []


def test_resolve_app_spec_precedence_and_entry_point_factory(monkeypatch):
    explicit_spec = ZenAppSpec(id="direct", name="Direct")
    ep_spec = ZenAppSpec(id="lingqi", name="Lingqi", home_dir_name=".lingqi")

    class _FakeEP:
        name = "lingqi"

        def load(self):
            return lambda: ep_spec

    monkeypatch.setattr(
        "zenagent.app.runtime.app_spec.entry_points", lambda *, group: [_FakeEP()]
    )
    assert (
        resolve_app_spec(
            explicit=explicit_spec, cli_app="lingqi", env={"ZENAGENT_APP": "lingqi"}
        )
        is explicit_spec
    )
    assert resolve_app_spec(cli_app="lingqi", env={}) is ep_spec
    assert resolve_app_spec(env={"ZENAGENT_APP": "lingqi"}) is ep_spec
    with pytest.raises(LookupError, match="missing-app"):
        load_app_spec("missing-app")


def test_empty_app_selector_is_refused_before_any_entry_point_scan(monkeypatch):
    """``--app=`` (an unset shell variable, typically) must not mean "no app".

    Resolving it to None boots plain ``zen`` with no warning: the silent
    fallback the spec rules out.
    """
    called = []
    monkeypatch.setattr(
        "zenagent.app.runtime.app_spec.entry_points", lambda **kw: called.append(kw) or []
    )
    for empty in ("", "   "):
        with pytest.raises(LookupError, match="non-empty"):
            resolve_app_spec(cli_app=empty)
    assert called == []  # refused before any entry-point scan

    # A spec handed in code outranks the flag, an empty one included.
    explicit_spec = ZenAppSpec(id="direct", name="Direct")
    assert resolve_app_spec(explicit=explicit_spec, cli_app="") is explicit_spec


def test_zen_and_zen_rpc_exit_2_on_an_empty_app_flag(monkeypatch, capsys):
    """Both entry points refuse ``--app=`` before booting anything."""
    from zenagent.cli import main as cli_main
    from zenagent.cli.rpc import cli as rpc_cli

    monkeypatch.setattr(cli_main, "_install_crash_hook", lambda: None)
    assert cli_main.main(["--app="]) == 2
    assert rpc_cli.main(["--app="]) == 2
    assert capsys.readouterr().err.count("--app needs a non-empty app id") == 2
