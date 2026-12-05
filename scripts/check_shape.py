#!/usr/bin/env python3
"""The architecture shape gate: measure structural disease directly.

Replaces the LOC gate (``check_architecture.py``, deleted): file length was a
proxy for coupling, and the proxy trained the cheapest compliance path to be
editing JSON instead of splitting code. The four rulers below measure the
disease itself; every red light names a method, an attribute, an export or a
cycle edge — and splitting code is the only way to turn it off.

Counting rules (pinned here so they cannot drift; the budget's registered
values are only meaningful against exactly these definitions):

* Branch nodes — ``if`` / ``for`` / ``async for`` / ``while`` / ``ifexp`` /
  ``except handler`` / ``with`` / ``async with`` / ``assert`` / ``BoolOp`` /
  ``comprehension`` / ``try``. Each counts 1; a ``try`` counts 1 plus 1 per
  handler; a ``BoolOp`` counts 1 regardless of operand count; a comprehension
  counts 1 (its ``ifs`` are part of the comprehension node). Function
  complexity (``cx``) and per-class WMC both use this list.
* ``lines`` — ``end_lineno - lineno + 1`` (physical lines, comments included:
  a reader of a too-long function faces physical lines).
* Class surface — per class: ``public`` = methods (class-body
  ``FunctionDef``/``AsyncFunctionDef``) whose name does not start with ``_``;
  ``attrs`` = the union of attribute names written as ``self.X = ...`` or
  declared ``self.X: T`` anywhere in the closure's methods; ``wmc`` = sum of
  branch nodes over all methods, private included.
* **Closure counting** — a class is measured together with every base class
  defined in this package (``bases`` matched by simple name against the
  package class table, recursing; an unknown/external base such as Textual,
  Typer or ABC stops the walk). Methods dedupe by name with the subclass
  override winning (so its WMC is the one counted); ``attrs`` unions by name
  so mixin extraction cannot shrink the object. Moving a public method into a
  new mixin changes nothing — that is the point, and the bypass test in
  ``tests/test_architecture_gate.py`` pins it.
* Nested classes are not measured (top-level classes only, same as the
  measurement this gate was specified from).
* TS module surface — a line matching ``^\\s*export\\s+(default\\s+)?(async\\s+)?
  (function|const|let|class|type|interface|enum)`` counts 1. Re-export forms
  (``export { x }``) are not declarations and do not count. ``*.gen.ts`` files
  are generated wire derivatives, measured at their source (``rpc/types.py``).
* Catalogs — same entry rules the LOC gate used: a file with ≥
  ``CATALOG_MIN_ENTRIES`` ``'key': 'value',`` lines and ≥ ``CATALOG_ENTRY_RATIO``
  entry ratio is a catalog, measured in entries (a navigation budget, not a
  coupling budget). The ratio guard stays even though the line cap is gone: a
  dictionary that gains enough logic to drop below the ratio no longer gets
  the catalog ruler, so it must fail as an escape attempt instead of
  silently leaving every ruler's scope.

Scope: ``zenagent/**.py`` (classes), ``zenagent/`` + ``tests/`` (functions),
``desktop/{src,e2e,tests}`` (exports, catalogs share the TS roots). The
cycle ruler reuses ``scripts/import_graph.py`` (Tarjan SCC) instead of
re-implementing AST import parsing.

Stdlib only. Exit 1 with the offenders listed; ``--report`` prints the
measured values a baseline would register; ``--update`` shrinks existing
entries to measured values (never widens, never adds).
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import import_graph as ig  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
PKG = "zenagent"

PY_CLASS_ROOTS = ["zenagent"]
PY_FUNCTION_ROOTS = ["zenagent", "tests"]
TS_ROOTS = ["desktop/src", "desktop/e2e", "desktop/tests"]

#: The cliffs the class thresholds sit on (spec: measured gaps, not round
#: numbers). `public >= 40` catches the two god facades, `attrs >= 40` guards
#: state objects, `wmc >= 250` catches dispatch monsters like RpcServer.
CLASS_THRESHOLDS = {"public": 40, "attrs": 40, "wmc": 250}

#: A TS file may carry this many exports before it must be registered.
EXPORT_CAP = 25

#: Catalog rules, moved verbatim from the deleted LOC gate.
CATALOG_CAP = 800
CATALOG_MIN_ENTRIES = 50
CATALOG_ENTRY_RATIO = 0.85

#: Registered values may sit at most this far above measured before the entry
#: counts as stale headroom (a shrink is not real payback until re-recorded).
SLACK = 10

BRANCH_NODES = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.IfExp,
    ast.ExceptHandler,
    ast.With,
    ast.AsyncWith,
    ast.Assert,
    ast.BoolOp,
    ast.comprehension,
    ast.Try,
)

FUNC_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)

# One catalog entry on one line: `'key': 'value',` / `"key": "value"` / `key: 'value'`.
_QUOTED = r"""'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"|`(?:[^`\\]|\\.)*`"""
_PY_ENTRY = re.compile(
    rf"""^\s*(?:'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")\s*:\s*(?:{_QUOTED})\s*,?\s*$"""
)
_TS_ENTRY = re.compile(
    rf"""^\s*(?:'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"|[A-Za-z_$][\w$]*)\s*:\s*(?:{_QUOTED})\s*,?\s*$"""
)
_COMMENT_PREFIXES = ("//", "#", "/*", "*", "*/", "--")

EXPORT_RE = re.compile(
    r"^\s*export\s+(default\s+)?(async\s+)?(function|const|let|class|type|interface|enum)\b"
)


class ClassMetric(NamedTuple):
    """A class's surface over its in-package closure."""

    public: int
    attrs: int
    wmc: int


class FunctionMetric(NamedTuple):
    """A function's branch count and physical length."""

    cx: int
    lines: int


def _cx(node: ast.AST) -> int:
    return sum(isinstance(n, BRANCH_NODES) for n in ast.walk(node))


def _parse(rel: Path, base: Path) -> ast.Module:
    return ast.parse((base / rel).read_text(encoding="utf-8"))


def _iter_py(root: Path, pkg_dir: str) -> list[tuple[str, ast.Module]]:
    """(relpath, tree) for every .py under ``root/pkg_dir``, __pycache__ skipped."""
    base = root / pkg_dir
    if not base.is_dir():
        return []
    out = []
    for path in sorted(base.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        out.append((path.relative_to(root).as_posix(), _parse(path.relative_to(root), root)))
    return out


def _module_of(relpath: str) -> str:
    parts = relpath.removesuffix(".py").split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


# ---------------------------------------------------------------- classes ---

def _top_level_classes(trees: list[tuple[str, ast.Module]]) -> dict[str, ast.ClassDef]:
    """Fully qualified class name -> ClassDef (top-level classes only)."""
    out: dict[str, ast.ClassDef] = {}
    for relpath, tree in trees:
        module = _module_of(relpath)
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                out[f"{module}.{node.name}"] = node
    return out


def _simple(name: str) -> str:
    return name.rsplit(".", 1)[-1]


def _closure(
    name: str, classes: dict[str, ast.ClassDef]
) -> list[ast.ClassDef]:
    """The class plus every in-package base, target first, each once.

    Bases are matched by the simple name written in ``bases`` against the
    package class table — good enough because a class table with two `Base`
    classes makes the closure ambiguous, and two same-named classes that both
    inherit in-package is exactly the kind of knot worth a red light.
    """
    family: list[ast.ClassDef] = []
    seen: set[str] = set()
    stack = [name]
    while stack:
        current = stack.pop(0)
        if current in seen or current not in classes:
            continue
        seen.add(current)
        node = classes[current]
        family.append(node)
        for base in node.bases:
            base_name = base.id if isinstance(base, ast.Name) else (
                base.attr if isinstance(base, ast.Attribute) else None
            )
            if base_name is None:
                continue
            matches = [d for d in classes if _simple(d) == base_name]
            if len(matches) == 1:
                stack.append(matches[0])
    return family


def _class_metric(name: str, classes: dict[str, ast.ClassDef]) -> ClassMetric:
    methods: dict[str, ast.AST] = {}
    attrs: set[str] = set()
    for node in _closure(name, classes):
        for item in node.body:
            if isinstance(item, FUNC_NODES):
                # first occurrence wins: the subclass override beats the base
                methods.setdefault(item.name, item)
            elif isinstance(item, ast.AnnAssign) and _is_self_attr(item.target):
                attrs.add(item.target.attr)
        for item in node.body:
            if isinstance(item, FUNC_NODES):
                for n in ast.walk(item):
                    if isinstance(n, ast.Assign):
                        for target in n.targets:
                            if _is_self_attr(target):
                                attrs.add(target.attr)
                    elif isinstance(n, ast.AnnAssign) and _is_self_attr(n.target):
                        attrs.add(n.target.attr)
    public = sum(1 for m in methods if not m.startswith("_"))
    wmc = sum(_cx(m) for m in methods.values())
    return ClassMetric(public=public, attrs=len(attrs), wmc=wmc)


def _is_self_attr(target: ast.AST) -> bool:
    return (
        isinstance(target, ast.Attribute)
        and isinstance(target.value, ast.Name)
        and target.value.id == "self"
    )


def measure_python_classes(root: Path) -> dict[str, ClassMetric]:
    """Closure metrics for every top-level class in the package, keyed by
    fully qualified name (`zenagent.cli.tui.app.ZenAgentApp`)."""
    trees = [t for pkg in PY_CLASS_ROOTS for t in _iter_py(root, pkg)]
    classes = _top_level_classes(trees)
    return {name: _class_metric(name, classes) for name in classes}


# --------------------------------------------------------------- functions ---

def measure_python_functions(root: Path) -> dict[str, FunctionMetric]:
    """cx/lines for every function under `zenagent/` and `tests/`, keyed by
    `relpath::qualname` (`zenagent/cli/repl.py::repl`,
    `zenagent/cli/rpc/ops_session.py::SessionOps._session_op`)."""
    out: dict[str, FunctionMetric] = {}
    for pkg in PY_FUNCTION_ROOTS:
        for relpath, tree in _iter_py(root, pkg):
            prefix = f"{relpath}::"

            def visit(node: ast.AST, qual: str = "") -> None:
                for child in ast.iter_child_nodes(node):
                    if isinstance(child, FUNC_NODES):
                        name = f"{qual}{child.name}"
                        out[f"{prefix}{name}"] = FunctionMetric(
                            cx=_cx(child),
                            lines=child.end_lineno - child.lineno + 1,
                        )
                        visit(child, f"{name}.")
                    elif isinstance(child, ast.ClassDef):
                        visit(child, f"{child.name}.")

            visit(tree)
    return out


# --------------------------------------------------------------- TS exports ---

def _ts_files(root: Path) -> list[Path]:
    out = []
    for ts_root in TS_ROOTS:
        base = root / ts_root
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if (
                path.suffix in (".ts", ".tsx")
                and path.is_file()
                and "__pycache__" not in path.parts
                and "node_modules" not in path.parts
                and not path.name.endswith(".gen.ts")
            ):
                out.append(path)
    return out


def count_ts_exports(root: Path) -> dict[str, int]:
    """Module export surface per TS/TSX file, keyed by repo-relative path."""
    out: dict[str, int] = {}
    for path in _ts_files(root):
        rel = path.relative_to(root).as_posix()
        out[rel] = sum(
            1
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
            if EXPORT_RE.match(line)
        )
    return out


# ---------------------------------------------------------------- catalogs ---

def _measure_catalog_file(path: Path) -> tuple[int, int | None]:
    """(physical lines, entry count when the file qualifies as a catalog).

    Ported verbatim from the deleted LOC gate: ≥ CATALOG_MIN_ENTRIES entries
    and ≥ CATALOG_ENTRY_RATIO of the counted lines as entries.
    """
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    entry_re = _PY_ENTRY if path.suffix == ".py" else _TS_ENTRY
    entries = 0
    code = 0
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith(_COMMENT_PREFIXES):
            continue
        if entry_re.match(line):
            entries += 1
        else:
            code += 1
    counted = entries + code
    if entries < CATALOG_MIN_ENTRIES or not counted:
        return len(lines), None
    if entries / counted < CATALOG_ENTRY_RATIO:
        return len(lines), None
    return len(lines), entries


def measure_catalogs(root: Path) -> dict[str, tuple[int, int | None]]:
    """Catalog classification for python + TS files, keyed by relpath."""
    out: dict[str, tuple[int, int | None]] = {}
    py = {p for pkg in PY_CLASS_ROOTS for p in (root / pkg).rglob("*.py")}
    for path in sorted(py | set(_ts_files(root))):
        if "__pycache__" in path.parts:
            continue
        out[path.relative_to(root).as_posix()] = _measure_catalog_file(path)
    return out


# ------------------------------------------------------------------ cycles ---

def _deps(root: Path) -> tuple[dict[str, Path], dict[str, list[str]]]:
    modules = ig.scan_modules(root)
    deps = {
        mod: ig.parse_file(mod, path, modules=modules)
        for mod, path in modules.items()
    }
    return modules, deps


def module_sccs(root: Path) -> list[set[str]]:
    """Import-cycle SCCs (len > 1) in the package, as member sets."""
    modules, deps = _deps(root)
    sccs = ig.tarjan_scc(
        sorted(modules), {m: set(t) for m, t in deps.items()}
    )
    return [set(c) for c in sccs if len(c) > 1]


def scc_edge_count(scc: set[str], root: Path) -> int:
    """Import edges whose two endpoints are both inside the SCC."""
    _, deps = _deps(root)
    return sum(
        1
        for src, targets in deps.items()
        if src in scc
        for dst in targets
        if dst in scc
    )
