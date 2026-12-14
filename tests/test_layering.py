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
    """zenagent.app/__init__ must not import its own submodules eagerly.

    The eager re-exports made six submodules re-enter the package mid-init —
    the anchor of the 15-node app cycle (audit P0-2).
    """
    source = (APP_DIR / "__init__.py").read_text()
    eager = [m for m in _imported_modules(source) if m.startswith("zenagent.app.")]
    assert eager == []


def test_from_app_import_still_works():
    """The lazy re-exports keep the public surface importable."""
    from zenagent import app

    for name in app.__all__:
        obj = getattr(app, name)
        assert obj is not None
    # Submodule imports bypass __getattr__ entirely and must keep working:
    # six modules do `from zenagent.app import plugin_wiring` (audit P0-2).
    for sub in ("plugin_wiring", "records", "subagent_runs", "clipboard"):
        importlib.import_module(f"zenagent.app.{sub}")


def test_runtime_does_not_import_zen():
    """The kernel must not name the zen orchestrator (audit P0-3).

    runtime -> zen.identity/zen.prompts/zen.tools -> zen.fleet -> bootstrap
    -> runtime was the one cross-layer cycle; the router surface now arrives
    via Runtime.tool_providers / prompt_note_providers.
    """
    source = (APP_DIR / "runtime.py").read_text()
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
        assert not any(m.startswith("zenagent.cli") for m in mods), (
            f"{name} imports the cli layer"
        )


def test_plugins_never_import_upward():
    for name, src in _py_sources(APP_DIR.parent / "plugins").items():
        mods = _imported_modules(src)
        bad = [m for m in mods if m.startswith(("zenagent.app", "zenagent.cli", "zenagent.agent"))]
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
                ("zenagent.app", "zenagent.cli", "zenagent.agent", "zenagent.types")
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
            if m.startswith(("zenagent.app", "zenagent.cli", "zenagent.browser"))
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
                ("zenagent.app", "zenagent.cli", "zenagent.mcp", "zenagent.agent")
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
        bad = sorted(m for m in mods if m.startswith(("zenagent.app", "zenagent.cli")))
        assert not bad, (
            f"{path.relative_to(REPO)} violates tools-only-downward invariant: {bad}"
        )


def test_app_never_imports_cli():
    for path in sorted(APP_DIR.rglob("*.py")):
        mods = _imported_modules(path.read_text())
        bad = sorted(m for m in mods if m.startswith("zenagent.cli"))
        assert not bad, f"{path.relative_to(REPO)} imports cli layer: {bad}"


def test_subagent_never_imports_app_or_cli():
    subagent_dir = APP_DIR.parent / "subagent"
    assert subagent_dir.is_dir(), "zenagent/subagent package must exist"
    for path in sorted(subagent_dir.rglob("*.py")):
        mods = _imported_modules(path.read_text())
        bad = sorted(m for m in mods if m.startswith(("zenagent.app", "zenagent.cli")))
        assert not bad, (
            f"{path.relative_to(REPO)} violates subagent-only-downward invariant: {bad}"
        )
