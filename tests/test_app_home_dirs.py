import importlib
from pathlib import Path

import pytest

from zenagent import config as user_config
from zenagent import context_files, project, settings, skills, templates
from zenagent.agent.memory_store import MemoryStore
from zenagent.app import safety
from zenagent.mcp import config as mcp_config
from zenagent.plugins import discovery as plugin_discovery


def test_configure_app_dirs_redirects_all_state_and_project_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("ZENAGENT_SETTINGS_PATH", raising=False)
    # Reload modules whose path helpers are monkeypatched by autouse fixtures in conftest.
    importlib.reload(project)
    importlib.reload(settings)
    importlib.reload(plugin_discovery)
    try:
        project.configure_app_dirs(".lingqi")
        assert project.app_dir_name() == ".lingqi"
        assert project.project_dotdir_name() == ".lingqi"
        assert project.zenagent_home() == tmp_path / ".lingqi"
        assert settings.settings_path() == tmp_path / ".lingqi" / "settings.json"
        assert settings.config_path() == tmp_path / ".lingqi" / "config.toml"
        assert user_config.config_path() == tmp_path / ".lingqi" / "config.toml"
        (tmp_path / ".zenagent").mkdir(parents=True, exist_ok=True)
        (tmp_path / ".zenagent" / "config.toml").write_text(
            'default_model = "anthropic/claude-sonnet-4-6"\n', encoding="utf-8"
        )
        (tmp_path / ".lingqi").mkdir(parents=True, exist_ok=True)
        (tmp_path / ".lingqi" / "config.toml").write_text(
            'default_model = "lingqi/pro"\n', encoding="utf-8"
        )
        assert user_config.load_user_config().default_model == "lingqi/pro"
        assert mcp_config.config_path() == tmp_path / ".lingqi" / "mcp.json"
        assert (
            plugin_discovery.installed_root()
            == tmp_path / ".lingqi" / "plugins" / "installed"
        )
        repo = tmp_path / "book"
        (repo / ".git").mkdir(parents=True)
        assert project.project_config_path(repo) == repo / ".lingqi" / "config.toml"
        assert project.project_mcp_path(repo) == repo / ".lingqi" / "mcp.json"
        assert MemoryStore(repo).memory_dir == repo / ".lingqi" / "memory"
        roots_no_shared = skills.default_skill_roots(repo, include_shared=False)
        assert roots_no_shared == [
            repo / ".lingqi" / "skills",
            tmp_path / ".lingqi" / "skills",
        ]
        assert templates.default_template_roots(repo) == [
            repo / ".lingqi" / "commands",
            tmp_path / ".lingqi" / "commands",
        ]
        (repo / ".lingqi").mkdir(parents=True, exist_ok=True)
        (repo / ".lingqi" / "AGENTS.md").write_text("novel rules", encoding="utf-8")
        assert context_files.discover_context_files(repo) == [
            repo / ".lingqi" / "AGENTS.md"
        ]
    finally:
        project.reset_app_dirs()


def test_configure_app_dirs_rejects_conflicting_reconfigure():
    try:
        project.configure_app_dirs(".lingqi")
        project.configure_app_dirs(".lingqi")  # idempotent
        with pytest.raises(RuntimeError):
            project.configure_app_dirs(".other")
    finally:
        project.reset_app_dirs()


def test_app_home_dir_is_protected_by_safety_and_readable_for_skills(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    try:
        project.configure_app_dirs(".lingqi")
        repo = tmp_path / "book"
        repo.mkdir()
        policy = safety.GuardPolicy(workspace=repo)
        secret = tmp_path / ".lingqi" / "settings.json"
        skill_doc = tmp_path / ".lingqi" / "skills" / "plot" / "SKILL.md"
        assert safety.classify_write_path(secret, policy)[0] == "protected"
        assert safety.classify_read_path(secret, policy)[0] == "protected"
        assert safety.classify_read_path(skill_doc, policy)[0] == "outside"
    finally:
        project.reset_app_dirs()


def _restore_dynamic_home(monkeypatch):
    """Point ``zenagent_home()`` back at the real formula.

    conftest pins it for isolation; these tests need the app's directory name
    to be what decides where machine state goes.
    """
    monkeypatch.setattr(
        project, "zenagent_home", lambda: Path.home() / project.app_dir_name()
    )


def test_crash_log_follows_the_app_home_when_the_hook_was_installed_earlier(
    tmp_path, monkeypatch
):
    """A crash log must land in the active app's home, not the default one.

    The excepthook is installed at startup; a downstream app activates its own
    state directory afterwards. The hook therefore resolves its directory when
    a crash happens, not when it is installed.
    """
    import sys

    from zenagent import crash

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    _restore_dynamic_home(monkeypatch)
    monkeypatch.setattr(crash, "_installed", False)
    monkeypatch.setattr(crash, "_log_dir", None)
    original = sys.excepthook
    try:
        crash.install_excepthook()  # installed while the default home is active
        project.configure_app_dirs(".lingqi")  # the app activates afterwards
        try:
            raise RuntimeError("boom")
        except RuntimeError:
            sys.excepthook(*sys.exc_info())
        app_logs = list((tmp_path / ".lingqi" / "logs").glob("crash-*.log"))
        assert len(app_logs) == 1
        assert "boom" in app_logs[0].read_text(encoding="utf-8")
        assert not (tmp_path / ".zenagent").exists()
    finally:
        sys.excepthook = original
        crash._installed = False
        crash._log_dir = None
        project.reset_app_dirs()


def test_repl_history_follows_the_app_home(tmp_path, monkeypatch):
    """The prompt history is app state too: two products must not share it."""
    import prompt_toolkit

    from zenagent.cli import interaction

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    _restore_dynamic_home(monkeypatch)
    histories = []
    monkeypatch.setattr(
        prompt_toolkit, "PromptSession", lambda **kw: histories.append(kw["history"])
    )
    try:
        project.configure_app_dirs(".lingqi")
        interaction._make_default_reader(completion=False, extra_commands={})
        assert [Path(h.filename) for h in histories] == [
            tmp_path / ".lingqi" / "history"
        ]
    finally:
        project.reset_app_dirs()
