"""Layering invariants the audit (2026-11-14) found worth pinning as tests.

Import-graph discipline is only as strong as the last refactor that forgot
it; these tests make the forgetting red. Scanning is AST-based so comments
and prose never trip a failure, and deferred (function-level) imports count
as real edges.
"""

import ast
import importlib
import subprocess
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "zenagent" / "app"
REPO = Path(__file__).resolve().parents[1]

#: 2026-12-15 app subpackage layout
#: (docs/superpowers/specs/2026-12-15-app-subpackages-design.md).
APP_SUBPACKAGE_MODULES = {
    "commands": {
        "__init__.py",
        "background.py",
        "btw.py",
        "compact.py",
        "desktop.py",
        "dispatch.py",
        "goal.py",
        "mcp.py",
        "policy.py",
        "registry.py",
        "restore.py",
        "rewind.py",
        "ssh.py",
        "router.py",
        "shake.py",
        "skill.py",
        "slash_args.py",
        "subagent.py",
        "swarm.py",
        "types.py",
    },
    "goal": {"__init__.py", "chat.py", "runner.py", "state.py", "verifier.py"},
    "automation": {"__init__.py", "migrate.py", "run.py"},
    "runtime": {
        "__init__.py",
        "agent_profile.py",
        "app_spec.py",
        "assembly.py",
        "bootstrap.py",
        "browser_wiring.py",
        "core.py",
        "embedding.py",
        "limits_apply.py",
        "memory_switch.py",
        "plugin_wiring.py",
        "provider_reload.py",
        "run_wiring.py",
        "skills_recompose.py",
        "slot_registry.py",
        "types.py",
    },
    "sessions": {
        "__init__.py",
        "journal.py",
        "lease.py",
        "manager.py",
        "meta.py",
        "memory_consolidate.py",
        "memory_usage.py",
        "metrics.py",
        "records.py",
        "runs.py",
        "title.py",
        "transcript_tail.py",
    },
}

#: Independent app modules that stay at the package root (28 incl. __init__.py).
APP_ROOT_MODULES = {
    "__init__.py",
    "appearance.py",
    "approval_router.py",
    "attachments_state.py",
    "chat.py",
    "clipboard.py",
    "compaction_chat.py",
    "context.py",
    "diff_preview.py",
    "error_notice.py",
    "git.py",
    "git_review.py",
    "links.py",
    "models.py",
    "modes.py",
    "pending.py",
    "permissions.py",
    "power.py",
    "probes.py",
    "projects.py",
    "retry.py",
    "safety.py",
    "shell_parse.py",
    "subagent_runs.py",
    "subagent_tracker.py",
    "support.py",
    "swarm_wiring.py",
    "views.py",
    "workspace.py",
}


def _imported_modules(source: str) -> set[str]:
    """Every module any Import/ImportFrom names, at any depth."""
    tree = ast.parse(source)
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


def _py_sources(directory: Path) -> dict[str, str]:
    return {p.name: p.read_text() for p in sorted(directory.glob("*.py"))}


def test_app_pkg_has_no_eager_reexport():
    """No app __init__ (root or subpackage) may import app submodules eagerly.

    The eager re-exports made six submodules re-enter the package mid-init —
    the anchor of the 15-node app cycle (audit P0-2).
    """
    for init in sorted(APP_DIR.rglob("__init__.py")):
        eager = [m for m in _imported_modules(init.read_text()) if m.startswith("zenagent.app.")]
        assert eager == [], f"{init.relative_to(APP_DIR)} re-exports eagerly: {eager}"


def test_app_subpackage_layout_is_exact():
    """The five focused subpackages plus a tidy 28-file root are the contract."""
    actual = {p.relative_to(APP_DIR).as_posix() for p in APP_DIR.rglob("*.py")}
    expected = set(APP_ROOT_MODULES)
    for pkg, modules in APP_SUBPACKAGE_MODULES.items():
        expected |= {f"{pkg}/{name}" for name in modules}
    assert actual == expected


def test_app_subpackage_inits_are_docstring_only():
    """Subpackage __init__.py files are namespace markers: docstring only.

    Any import inside would pull a leaf (or another subpackage) into the
    parent package's initialization and can recreate the import cycle.
    """
    for pkg in APP_SUBPACKAGE_MODULES:
        init = APP_DIR / pkg / "__init__.py"
        assert init.is_file(), init
        tree = ast.parse(init.read_text())
        assert ast.get_docstring(tree), f"{init}: missing docstring"
        assert len(tree.body) == 1, f"{init}: subpackage __init__ must be docstring-only"


def test_from_app_import_still_works():
    """The lazy re-exports keep the public surface importable."""
    from zenagent import app

    for name in app.__all__:
        obj = getattr(app, name)
        assert obj is not None
    # Submodule imports bypass __getattr__ entirely and must keep working:
    # callers import the new leaf modules directly (audit P0-2).
    for sub in ("runtime.plugin_wiring", "sessions.records", "subagent_runs", "clipboard"):
        importlib.import_module(f"zenagent.app.{sub}")


def test_app_facade_exposes_app_sdk_entry_points():
    """The top-level lazy facade is the stable downstream App SDK surface."""
    from zenagent import app
    from zenagent.app.commands.types import CommandResult
    from zenagent.app.runtime.agent_profile import AgentProfile
    from zenagent.app.runtime.app_spec import AppCommandSpec, ExtRpcError, ZenAppSpec
    from zenagent.app.runtime.bootstrap import prepare

    expected = {
        "AgentProfile",
        "AppCommandSpec",
        "ChatController",
        "CommandRegistry",
        "CommandResult",
        "DividerView",
        "ExtRpcError",
        "MessageView",
        "ModelManager",
        "PermissionBroker",
        "RunStatus",
        "Runtime",
        "RuntimeOptions",
        "SessionManager",
        "ToolCallView",
        "TranscriptView",
        "ZenAppSpec",
        "messages_to_views",
        "prepare",
        "usage_total",
    }
    assert set(app.__all__) == expected
    assert app.AgentProfile is AgentProfile
    assert app.AppCommandSpec is AppCommandSpec
    assert app.ExtRpcError is ExtRpcError
    assert app.ZenAppSpec is ZenAppSpec
    assert app.CommandResult is CommandResult
    assert app.prepare is prepare


def test_runtime_does_not_import_zen():
    """The kernel must not name the zen orchestrator (audit P0-3).

    runtime -> zen.identity/zen.prompts/zen.tools -> zen.fleet -> bootstrap
    -> runtime was the one cross-layer cycle; the router surface now arrives
    via Runtime.tool_providers / prompt_note_providers.
    """
    source = (APP_DIR / "runtime" / "core.py").read_text()
    zen_imports = sorted(
        m for m in _imported_modules(source) if m.startswith("zenagent.app.zen")
    )
    assert zen_imports == []


def test_agent_never_imports_app_or_cli():
    for name, src in _py_sources(APP_DIR.parent / "agent").items():
        mods = _imported_modules(src)
        assert not any(m.startswith("zenagent.app") for m in mods), (
            f"{name} imports the app layer"
        )
        assert not any(m.startswith("zenagent.bot") for m in mods), (
            f"{name} imports the bot layer"
        )
        assert not any(m.startswith("zenagent.cli") for m in mods), (
            f"{name} imports the cli layer"
        )


def test_plugins_never_import_upward():
    for name, src in _py_sources(APP_DIR.parent / "plugins").items():
        mods = _imported_modules(src)
        bad = [
            m
            for m in mods
            if m.startswith(
                ("zenagent.app", "zenagent.bot", "zenagent.cli", "zenagent.agent")
            )
        ]
        assert not bad, f"{name} violates the plugins-only-downward invariant: {bad}"


def test_acp_core_is_standalone():
    """The ACP transport must stay a stdlib-only edge of the package."""
    acp = APP_DIR.parent / "acp"
    for path in acp.glob("*.py"):
        mods = _imported_modules(path.read_text())
        bad = sorted(
            m
            for m in mods
            if m.startswith(
                (
                    "zenagent.app",
                    "zenagent.bot",
                    "zenagent.cli",
                    "zenagent.agent",
                    "zenagent.types",
                )
            )
        )
        assert not bad, f"{path.name} imports runtime layers: {bad}"


def test_tool_protocol_is_never_imported_from_loop():
    """agent/protocol.py is the extension surface's only import target."""
    for path in APP_DIR.parent.rglob("*.py"):
        if path.name == "loop.py" and path.parent.name == "agent":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module == "zenagent.agent.loop":
                bad = {a.name for a in node.names} & {
                    "AgentTool",
                    "ToolContext",
                    "ToolResultAgent",
                }
                assert not bad, f"{path} imports {bad} from agent.loop"


def test_mcp_never_imports_upward():
    """MCP may see the tool protocol, never the agent runtime or the frontends."""
    for name, src in _py_sources(APP_DIR.parent / "mcp").items():
        mods = _imported_modules(src)
        bad = sorted(
            m
            for m in mods
            if m.startswith(
                ("zenagent.app", "zenagent.bot", "zenagent.cli", "zenagent.browser")
            )
            or (m.startswith("zenagent.agent") and m != "zenagent.agent.protocol")
        )
        assert not bad, f"{name} imports {bad}"


def test_browser_is_leaf():
    """The built-in browser package stays a stdlib leaf with zero upward imports."""
    for name, src in _py_sources(APP_DIR.parent / "browser").items():
        mods = _imported_modules(src)
        bad = sorted(
            m
            for m in mods
            if m.startswith(
                (
                    "zenagent.app",
                    "zenagent.bot",
                    "zenagent.cli",
                    "zenagent.mcp",
                    "zenagent.agent",
                )
            )
        )
        assert not bad, f"{name} imports {bad}"


def _import_probe(code: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )


def test_tui_leaf_import_does_not_pull_the_app():
    result = _import_probe(
        "import sys, zenagent.cli.tui.palette;"
        "assert 'zenagent.cli.tui.app' not in sys.modules, 'app pulled in'"
    )
    assert result.returncode == 0, result.stderr


def test_rpc_protocol_import_does_not_pull_the_server():
    result = _import_probe(
        "import sys, zenagent.cli.rpc.protocol;"
        "assert 'zenagent.cli.rpc.server' not in sys.modules, 'server pulled in'"
    )
    assert result.returncode == 0, result.stderr


def test_tools_never_import_app_or_cli():
    tools_dir = APP_DIR.parent / "tools"
    for path in sorted(tools_dir.rglob("*.py")):
        mods = _imported_modules(path.read_text())
        bad = sorted(
            m
            for m in mods
            if m.startswith(("zenagent.app", "zenagent.bot", "zenagent.cli"))
        )
        assert not bad, (
            f"{path.relative_to(REPO)} violates tools-only-downward invariant: {bad}"
        )


def test_app_never_imports_cli():
    for path in sorted(APP_DIR.rglob("*.py")):
        mods = _imported_modules(path.read_text())
        bad = sorted(m for m in mods if m.startswith("zenagent.cli"))
        assert not bad, f"{path.relative_to(REPO)} imports cli layer: {bad}"


def test_app_never_imports_bot():
    """Layering invariant: cli/ -> bot/ -> app/ -> tools/ -> agent/ -> providers/ -> types/events.

    ``zenagent/app/`` and every lower kernel layer must never import ``zenagent.bot``.
    """
    pkg_root = APP_DIR.parent
    targets = [
        *(p for layer in ("app", "tools", "agent", "providers") for p in sorted((pkg_root / layer).rglob("*.py"))),
        *(pkg_root / name for name in ("types.py", "events.py") if (pkg_root / name).is_file()),
    ]
    for path in targets:
        mods = _imported_modules(path.read_text())
        bad = sorted(
            m for m in mods if m == "zenagent.bot" or m.startswith("zenagent.bot.")
        )
        assert not bad, f"{path.relative_to(REPO)} imports bot layer: {bad}"


def test_bot_never_imports_cli():
    """``zenagent/bot/`` sits below ``cli/`` and must not import ``zenagent.cli``."""
    bot_dir = APP_DIR.parent / "bot"
    if not bot_dir.is_dir():
        return
    for path in sorted(bot_dir.rglob("*.py")):
        mods = _imported_modules(path.read_text())
        bad = sorted(
            m for m in mods if m == "zenagent.cli" or m.startswith("zenagent.cli.")
        )
        assert not bad, f"{path.relative_to(REPO)} imports cli layer: {bad}"


def test_subagent_never_imports_app_or_cli():
    subagent_dir = APP_DIR.parent / "subagent"
    assert subagent_dir.is_dir(), "zenagent/subagent package must exist"
    for path in sorted(subagent_dir.rglob("*.py")):
        mods = _imported_modules(path.read_text())
        bad = sorted(
            m
            for m in mods
            if m.startswith(("zenagent.app", "zenagent.bot", "zenagent.cli"))
        )
        assert not bad, (
            f"{path.relative_to(REPO)} violates subagent-only-downward invariant: {bad}"
        )


def test_swarm_never_imports_app_or_cli():
    swarm_dir = APP_DIR.parent / "swarm"
    assert swarm_dir.is_dir(), "zenagent/swarm package must exist"
    for path in sorted(swarm_dir.rglob("*.py")):
        mods = _imported_modules(path.read_text())
        bad = sorted(
            m
            for m in mods
            if m.startswith(("zenagent.app", "zenagent.bot", "zenagent.cli"))
        )
        assert not bad, (
            f"{path.relative_to(REPO)} violates swarm-only-downward invariant: {bad}"
        )
