"""import_graph's --runtime mode: only import-time edges, no deferred imports."""

import ast
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "import_graph.py"
_spec = importlib.util.spec_from_file_location("import_graph", SCRIPT)
import_graph = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(import_graph)

SRC = """
import a.b
from zenagent.x import y
if TYPE_CHECKING:
    from zenagent.types import T
def f():
    from zenagent.app import chat
class C:
    import os
"""


def _modules(runtime: bool) -> set[str]:
    out: set[str] = set()
    for node in import_graph.iter_import_nodes(ast.parse(SRC), runtime=runtime):
        if isinstance(node, ast.ImportFrom):
            out.add(node.module)
        else:
            out.update(alias.name for alias in node.names)
    return out


def test_runtime_skips_type_checking_and_function_bodies():
    assert _modules(runtime=True) == {"a.b", "zenagent.x"}


def test_default_keeps_every_import():
    got = _modules(runtime=False)
    assert {"a.b", "zenagent.x", "zenagent.types", "zenagent.app", "os"} <= got
