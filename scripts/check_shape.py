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
  ``comprehension`` / ``try`` (``try`` and ``try/except*`` alike) /
  ``match case``. Each counts 1; a ``try`` counts 1 plus 1 per handler; a
  ``BoolOp`` counts 1 regardless of operand count; a comprehension counts 1
  (its ``ifs`` are part of the comprehension node). Function complexity
  (``cx``) and per-class WMC both use this list.
* ``lines`` — ``end_lineno - lineno + 1`` (physical lines, comments included:
  a reader of a too-long function faces physical lines).
* Function scope — every function under ``zenagent/`` and ``tests/``,
  including defs nested under compound statements; classes contribute their
  body methods (``Class.method``), nested defs get dotted qualnames.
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
import json
import re
import sys
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import import_graph as ig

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

#: A Python function over this cyclomatic complexity must be registered.
FUNCTION_CX_THRESHOLD = 30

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
    ast.TryStar,
    ast.match_case,
)

#: Compound statements whose bodies the function walker descends into, so a
#: def tucked under a module-level ``if``/``try`` stays measured. Classes are
#: deliberately NOT collected this way: a class under ``if TYPE_CHECKING:``
#: is a type-only stub that must not join the closure table.
COMPOUND_STMTS = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.With,
    ast.AsyncWith,
    ast.Try,
    ast.TryStar,
    ast.Match,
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
) -> tuple[list[ast.ClassDef], dict[str, list[str]]]:
    """The class plus every in-package base, target first, each once.

    Bases are matched by the simple name written in ``bases`` against the
    package class table. A simple name matching more than one class makes the
    closure undefined — the walk stops there and the ambiguity is returned so
    the gate can name it instead of quietly measuring a truncated closure
    (which the stale-headroom advice would then ratify as payable debt).
    """
    family: list[ast.ClassDef] = []
    seen: set[str] = set()
    ambiguous: dict[str, list[str]] = {}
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
            matches = sorted(d for d in classes if _simple(d) == base_name)
            if len(matches) == 1:
                stack.append(matches[0])
            elif len(matches) > 1:
                ambiguous.setdefault(base_name, matches)
    return family, ambiguous


def _metric_from_family(family: list[ast.ClassDef]) -> ClassMetric:
    methods: dict[str, ast.AST] = {}
    attrs: set[str] = set()
    for node in family:
        for item in node.body:
            if isinstance(item, FUNC_NODES):
                # first occurrence wins: the subclass override beats the base
                methods.setdefault(item.name, item)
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
    return {
        name: metrics for name, (metrics, _ambiguous) in _class_metrics_detail(root).items()
    }


def _class_metrics_detail(
    root: Path,
) -> dict[str, tuple[ClassMetric, dict[str, list[str]]]]:
    """Closure metrics plus any ambiguous-base map per class (gate internal)."""
    trees = [t for pkg in PY_CLASS_ROOTS for t in _iter_py(root, pkg)]
    classes = _top_level_classes(trees)
    out: dict[str, tuple[ClassMetric, dict[str, list[str]]]] = {}
    for name in classes:
        family, ambiguous = _closure(name, classes)
        out[name] = (_metric_from_family(family), ambiguous)
    return out


# --------------------------------------------------------------- functions ---

def measure_python_functions(root: Path) -> dict[str, FunctionMetric]:
    """cx/lines for every function under `zenagent/` and `tests/`, keyed by
    `relpath::qualname` (`zenagent/cli/repl.py::repl`,
    `zenagent/cli/rpc/ops_session.py::SessionOps._session_op`)."""
    out: dict[str, FunctionMetric] = {}
    for pkg in PY_FUNCTION_ROOTS:
        for relpath, tree in _iter_py(root, pkg):
            prefix = f"{relpath}::"

            def visit(node: ast.AST, qual: str, prefix: str = prefix) -> None:
                for child in ast.iter_child_nodes(node):
                    if isinstance(child, FUNC_NODES):
                        name = f"{qual}{child.name}"
                        out[f"{prefix}{name}"] = FunctionMetric(
                            cx=_cx(child),
                            lines=child.end_lineno - child.lineno + 1,
                        )
                        visit(child, f"{name}.", prefix)
                    elif isinstance(child, ast.ClassDef):
                        visit(child, f"{child.name}.", prefix)
                    elif isinstance(child, COMPOUND_STMTS):
                        # a def under if/try/with is still a def worth seeing
                        visit(child, qual, prefix)

            visit(tree, "")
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

def measure_catalogs(root: Path) -> dict[str, tuple[int, int | None]]:
    """Catalog classification for python + TS files, keyed by relpath."""
    return {
        rel: (lines, entries if is_catalog else None)
        for rel, (lines, entries, _code, is_catalog) in _catalog_stats(root).items()
    }


def _catalog_stats(root: Path) -> dict[str, tuple[int, int, int, bool]]:
    """relpath -> (lines, raw entries, code lines, qualifies as catalog).

    ``entries`` stays visible even for non-catalogs: the escape guard needs
    the raw count to catch a dictionary that gained enough logic to drop out
    of catalog territory.
    """
    out: dict[str, tuple[int, int, int, bool]] = {}
    py = {p for pkg in PY_CLASS_ROOTS for p in (root / pkg).rglob("*.py")}
    for path in sorted(py | set(_ts_files(root))):
        if "__pycache__" in path.parts:
            continue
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
        is_catalog = (
            counted > 0
            and entries >= CATALOG_MIN_ENTRIES
            and entries / counted >= CATALOG_ENTRY_RATIO
        )
        out[path.relative_to(root).as_posix()] = (
            len(lines),
            entries,
            code,
            is_catalog,
        )
    return out


# ------------------------------------------------------------------ cycles ---

def _deps(root: Path) -> tuple[dict[str, Path], dict[str, list[str]]]:
    """Module map + import edges. Parsing all of ``zenagent`` is the gate's
    priciest step, so callers parse once and thread the result through
    ``module_sccs(root, deps)`` / ``scc_edge_count(scc, root, deps)`` instead
    of letting each ruler re-parse. No hidden caching: the same root may be
    re-checked after edits within one process (the tests do exactly that)."""
    modules = ig.scan_modules(root)
    deps = {
        mod: ig.parse_file(mod, path, modules=modules)
        for mod, path in modules.items()
    }
    return modules, deps


def module_sccs(root: Path, deps: dict[str, list[str]] | None = None) -> list[set[str]]:
    """Import-cycle SCCs (len > 1) in the package, as member sets."""
    if deps is None:
        _, deps = _deps(root)
    sccs = ig.tarjan_scc(
        sorted(deps), {m: set(t) for m, t in deps.items()}
    )
    return [set(c) for c in sccs if len(c) > 1]


def scc_edge_count(
    scc: set[str], root: Path, deps: dict[str, list[str]] | None = None
) -> int:
    """Import edges whose two endpoints are both inside the SCC."""
    if deps is None:
        _, deps = _deps(root)
    return sum(
        1
        for src, targets in deps.items()
        if src in scc
        for dst in targets
        if dst in scc
    )


# -------------------------------------------------------------- budget gate ---

#: Top-level budget keys the gate actually reads, plus the note block. A bare
#: key is dead config — the gate never sees it, which is worse than a
#: violation (a cap nobody enforces reads like a cap that is holding).
BUDGET_SECTIONS = ("classes", "functions", "exports", "cycles", "catalogs", "_notes")

BUDGET_PATH = Path("docs") / "architecture" / "budget.json"

_CLASS_THRESHOLD_KEYS = ("public", "attrs", "wmc")
_FUNCTION_METRIC_KEYS = ("cx", "lines")


def _budget_file(root: Path) -> Path:
    return root / BUDGET_PATH


def load_budget(root: Path) -> dict:
    """The budget document; a missing file is an empty budget."""
    path = _budget_file(root)
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def _dump_budget(root: Path, budget: dict) -> None:
    path = _budget_file(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(budget, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def _stray_keys(budget: dict) -> list[str]:
    return [
        f"{BUDGET_PATH.as_posix()}: stray top-level key \"{key}\": {value} "
        f"(move it under one of {', '.join(BUDGET_SECTIONS)})"
        for key, value in budget.items()
        if key not in BUDGET_SECTIONS
    ]


def _registered_metrics(entry) -> dict[str, int] | None:
    """A classes entry must be a {public, attrs, wmc} dict of ints."""
    if not isinstance(entry, dict):
        return None
    return {
        key: entry[key]
        for key in _CLASS_THRESHOLD_KEYS
        if isinstance(entry.get(key), int)
    }


def _check_classes(
    budget: dict,
    measured: dict[str, tuple[ClassMetric, dict[str, list[str]]]],
) -> list[str]:
    out: list[str] = []
    entries = budget.get("classes", {})
    if not isinstance(entries, dict):
        return [f"classes: budget section must be an object, got {type(entries).__name__}"]
    for name, entry in sorted(entries.items()):
        detail = measured.get(name)
        registered = _registered_metrics(entry)
        if detail is None or registered is None or len(registered) != 3:
            out.append(
                f"classes {name}: allowlisted but the class or its "
                "public/attrs/wmc entry is gone: drop the entry"
            )
            continue
        metrics, ambiguous = detail
        if ambiguous:
            # A truncated closure reads as payable debt; the only honest
            # signal is the ambiguity itself (emitted below for every
            # measured class), so no dead-entry or re-record advice here.
            continue
        if all(
            getattr(metrics, key) < CLASS_THRESHOLDS[key]
            for key in _CLASS_THRESHOLD_KEYS
        ):
            out.append(
                f"classes {name}: allowlisted but under every threshold: "
                "drop the entry"
            )
            continue
        for key in _CLASS_THRESHOLD_KEYS:
            cap = registered[key]
            have = getattr(metrics, key)
            if have > cap:
                out.append(f"classes {name}: {key} {have} > {cap}")
            elif cap - have > SLACK:
                out.append(
                    f"classes {name}: {key} recorded at {cap} but is {have}: "
                    "re-record with --update"
                )
    for name, (_metrics, ambiguous) in sorted(measured.items()):
        for base_name, candidates in sorted(ambiguous.items()):
            out.append(
                f"classes {name}: ambiguous base \"{base_name}\" matches "
                f"multiple in-package classes ({', '.join(candidates)}): "
                "rename or qualify before this closure is measured again"
            )
    for name, (metrics, ambiguous) in sorted(measured.items()):
        over = [
            f"{key} {getattr(metrics, key)}"
            for key in _CLASS_THRESHOLD_KEYS
            if getattr(metrics, key) >= CLASS_THRESHOLDS[key]
            and name not in entries
        ]
        if over and not ambiguous:
            out.append(
                f"classes {name}: {', '.join(over)} over the registration "
                "threshold and not registered (add it to budget.json "
                "classes with a reason in _notes)"
            )
    return out


def _check_functions(budget: dict, measured: dict[str, FunctionMetric]) -> list[str]:
    out: list[str] = []
    entries = budget.get("functions", {})
    for name, entry in sorted(entries.items()):
        metrics = measured.get(name)
        if metrics is None or not isinstance(entry, dict) or not all(
            isinstance(entry.get(key), int) for key in _FUNCTION_METRIC_KEYS
        ):
            out.append(
                f"functions {name}: allowlisted but the function or its "
                "cx/lines entry is gone: drop the entry"
            )
            continue
        for key in _FUNCTION_METRIC_KEYS:
            cap, have = entry[key], getattr(metrics, key)
            if have > cap:
                out.append(f"functions {name}: {key} {have} > {cap}")
            elif cap - have > SLACK:
                out.append(
                    f"functions {name}: {key} recorded at {cap} but is {have}: "
                    "re-record with --update"
                )
    for name, metrics in sorted(measured.items()):
        if metrics.cx > FUNCTION_CX_THRESHOLD and name not in entries:
            out.append(
                f"functions {name}: cx {metrics.cx} over the registration "
                f"threshold and not registered (add it to budget.json "
                "functions with a reason in _notes)"
            )
    return out


def _check_exports(budget: dict, measured: dict[str, int]) -> list[str]:
    out: list[str] = []
    entries = budget.get("exports", {})
    if not isinstance(entries, dict):
        return [f"exports: budget section must be an object, got {type(entries).__name__}"]
    for rel, cap in sorted(entries.items()):
        if not isinstance(cap, int):
            out.append(f"exports {rel}: cap must be an integer, got {cap!r}")
            continue
        have = measured.get(rel)
        if have is None:
            out.append(
                f"exports {rel}: allowlisted at {cap} but not scanned: drop the entry"
            )
            continue
        if have > cap:
            out.append(f"exports {rel}: exports {have} > {cap}")
        elif have <= EXPORT_CAP:
            out.append(
                f"exports {rel}: allowlisted at {cap} but has {have} exports "
                f"(under the cap {EXPORT_CAP}): drop the entry"
            )
        elif cap - have > SLACK:
            out.append(
                f"exports {rel}: recorded at {cap} but is {have}: "
                "re-record with --update"
            )
    for rel, have in sorted(measured.items()):
        if have > EXPORT_CAP and rel not in entries:
            out.append(
                f"exports {rel}: {have} exports over the cap {EXPORT_CAP} and "
                "not registered (add it to budget.json exports with a reason)"
            )
    return out


def _check_cycles(budget: dict, root: Path) -> list[str]:
    out: list[str] = []
    entries = budget.get("cycles", [])
    deps = _deps(root)[1]
    baseline: list[dict] = []
    for i, entry in enumerate(entries):
        if (
            isinstance(entry, dict)
            and isinstance(entry.get("members"), list)
            and isinstance(entry.get("edges"), int)
        ):
            baseline.append({"members": set(entry["members"]), "edges": entry["edges"]})
        else:
            out.append(f"cycles: malformed cycle entry #{i} (want {{members, edges}})")
    current = module_sccs(root, deps)
    edge_cache: dict[frozenset, int] = {}
    for scc in sorted(current, key=sorted):
        covering = [b for b in baseline if b["members"] >= scc]
        if not covering:
            grown = [b for b in baseline if b["members"] < scc]
            members = ", ".join(sorted(scc))
            if grown:
                was = ", ".join(sorted(grown[0]["members"]))
                out.append(
                    f"cycle grew ({len(scc)} modules, was {len(grown[0]['members'])}: "
                    f"{was}): {members}"
                )
            else:
                out.append(
                    f"new import cycle ({len(scc)} modules): {members} "
                    "(split it or register it in budget.json cycles)"
                )
            continue
        exact = next((b for b in covering if b["members"] == scc), None)
        if exact is not None:
            key = frozenset(scc)
            if key not in edge_cache:
                edge_cache[key] = scc_edge_count(scc, root, deps)
            have = edge_cache[key]
            if have > exact["edges"]:
                out.append(
                    f"cycle edges {have} > {exact['edges']} among: "
                    + ", ".join(sorted(scc))
                )
    return out


def _check_catalogs(budget: dict, root: Path) -> list[str]:
    out: list[str] = []
    entries = budget.get("catalogs", {})
    if not isinstance(entries, dict):
        return [f"catalogs: budget section must be an object, got {type(entries).__name__}"]
    stats = _catalog_stats(root)
    for rel, (lines, entries_n, code, is_catalog) in sorted(stats.items()):
        cap = entries.get(rel, CATALOG_CAP)
        if is_catalog and isinstance(cap, int) and entries_n > cap:
            note = f"allowlisted at {cap}" if rel in entries else f"catalog cap {cap}"
            out.append(f"catalogs {rel}: {entries_n} entries ({note})")
        elif (
            not is_catalog
            and entries_n >= CATALOG_MIN_ENTRIES
            and lines > CATALOG_CAP
        ):
            out.append(
                f"catalogs {rel}: dropped out of catalog territory: {code} code "
                f"lines among {entries_n} entries, {lines} lines total "
                "(extract the logic or split the dictionary)"
            )
    for rel, cap in sorted(entries.items()):
        stat = stats.get(rel)
        if stat is None:
            out.append(
                f"catalogs {rel}: allowlisted at {cap} but not scanned: drop the entry"
            )
            continue
        lines, entries_n, _, is_catalog = stat
        if not is_catalog and entries_n >= CATALOG_MIN_ENTRIES:
            # the ratio broke, not the file: dropping the entry would leave a
            # logic-heavy dictionary under ratchet-only rulers
            out.append(
                f"catalogs {rel}: allowlisted at {cap} but no longer a catalog "
                f"({entries_n} entries, {lines} lines): extract the logic or "
                "split the dictionary"
            )
        elif not is_catalog:
            out.append(
                f"catalogs {rel}: allowlisted at {cap} but no longer a catalog: "
                "drop the entry"
            )
        elif cap - entries_n > SLACK:
            out.append(
                f"catalogs {rel}: recorded at {cap} but is {entries_n}: "
                "re-record with --update"
            )
    return out


def check(root: Path | None = None) -> list[str]:
    """All violations (empty list = clean), sorted within each ruler."""
    root = root or REPO
    try:
        budget = load_budget(root)
    except json.JSONDecodeError as err:
        return [f"{BUDGET_PATH.as_posix()} is not valid JSON: {err}"]
    if not isinstance(budget, dict):
        return [f"{BUDGET_PATH.as_posix()}: top level must be an object"]
    return [
        *_stray_keys(budget),
        *_check_classes(budget, _class_metrics_detail(root)),
        *_check_functions(budget, measure_python_functions(root)),
        *_check_exports(budget, count_ts_exports(root)),
        *_check_cycles(budget, root),
        *_check_catalogs(budget, root),
    ]


def report(root: Path | None = None) -> str:
    """What a baseline would register today: every object over a threshold,
    with its measured value. Registration itself stays a hand-edited commit."""
    root = root or REPO
    lines: list[str] = []
    for name, metrics in sorted(measure_python_classes(root).items()):
        over = any(
            getattr(metrics, key) >= CLASS_THRESHOLDS[key]
            for key in _CLASS_THRESHOLD_KEYS
        )
        if over:
            lines.append(
                f"classes {name} "
                + json.dumps(
                    {k: getattr(metrics, k) for k in _CLASS_THRESHOLD_KEYS}
                )
            )
    for name, metrics in sorted(measure_python_functions(root).items()):
        if metrics.cx > FUNCTION_CX_THRESHOLD:
            lines.append(
                f"functions {name} " + json.dumps({"cx": metrics.cx, "lines": metrics.lines})
            )
    for rel, n in sorted(count_ts_exports(root).items()):
        if n > EXPORT_CAP:
            lines.append(f"exports {rel} {n}")
    cycle_deps = _deps(root)[1]
    for scc in sorted(module_sccs(root, cycle_deps), key=sorted):
        lines.append(
            f"cycles {json.dumps(sorted(scc))} edges={scc_edge_count(scc, root, cycle_deps)}"
        )
    return "\n".join(lines)


def update_budget(root: Path | None = None) -> int:
    """Shrink every existing entry to its measured value and drop dead ones.

    Never widens (a metric that grew keeps its old cap — the gate stays red)
    and never adds entries (an over-threshold object stays a violation until
    a hand-edited commit registers it). Prints every change for review.
    """
    root = root or REPO
    budget = load_budget(root)
    changes: list[str] = []

    classes = budget.get("classes", {})
    measured_classes = _class_metrics_detail(root)
    kept: dict[str, dict] = {}
    for name, entry in sorted(classes.items()):
        detail = measured_classes.get(name)
        registered = _registered_metrics(entry)
        if detail is None or registered is None or len(registered) != 3:
            changes.append(f"drop classes {name} (class or entry gone)")
            continue
        metrics, ambiguous = detail
        if ambiguous:
            # a truncated closure is not payable debt: leave the entry alone
            # until the ambiguity is fixed by hand
            changes.append(
                f"keep classes {name} (ambiguous closure: "
                + ", ".join(sorted(ambiguous))
                + ")"
            )
            kept[name] = registered
            continue
        if all(
            getattr(metrics, key) < CLASS_THRESHOLDS[key]
            for key in _CLASS_THRESHOLD_KEYS
        ):
            changes.append(f"drop classes {name} (under every threshold)")
            continue
        new = {
            key: min(registered[key], getattr(metrics, key))
            for key in _CLASS_THRESHOLD_KEYS
        }
        if new != registered:
            changes.append(f"classes {name}: {registered} -> {new}")
        kept[name] = new
    budget["classes"] = kept

    functions = budget.get("functions", {})
    measured_fns = measure_python_functions(root)
    kept = {}
    for name, entry in sorted(functions.items()):
        metrics = measured_fns.get(name)
        if metrics is None or not isinstance(entry, dict):
            changes.append(f"drop functions {name} (function or entry gone)")
            continue
        new = {
            key: min(entry[key], getattr(metrics, key))
            for key in _FUNCTION_METRIC_KEYS
            if isinstance(entry.get(key), int)
        }
        if len(new) != 2:
            changes.append(f"drop functions {name} (entry gone)")
            continue
        if new != {k: entry[k] for k in _FUNCTION_METRIC_KEYS}:
            changes.append(f"functions {name}: -> {new}")
        kept[name] = new
    budget["functions"] = kept

    exports = budget.get("exports", {})
    if not isinstance(exports, dict):
        changes.append("drop exports section (must be an object)")
        exports = {}
    measured_exports = count_ts_exports(root)
    kept = {}
    for rel, cap in sorted(exports.items()):
        if not isinstance(cap, int):
            changes.append(f"drop exports {rel} (malformed entry)")
            continue
        have = measured_exports.get(rel)
        if have is None:
            changes.append(f"drop exports {rel} (not scanned)")
            continue
        if have <= EXPORT_CAP:
            changes.append(f"drop exports {rel} ({have} <= cap {EXPORT_CAP})")
            continue
        if have < cap:
            changes.append(f"exports {rel}: {cap} -> {have}")
        kept[rel] = min(cap, have)
    budget["exports"] = kept

    cycles = budget.get("cycles", [])
    cycle_deps = _deps(root)[1]
    current = module_sccs(root, cycle_deps)
    kept_cycles = []
    for entry in cycles:
        if not (
            isinstance(entry, dict)
            and isinstance(entry.get("members"), list)
            and isinstance(entry.get("edges"), int)
        ):
            changes.append("drop malformed cycle entry")
            continue
        members = set(entry["members"])
        overlaps = sorted(
            (scc for scc in current if scc & members),
            key=lambda scc: len(scc & members),
            reverse=True,
        )
        if not overlaps or len(overlaps[0] & members) < 2:
            changes.append(f"drop cycle {sorted(members)} (no longer a cycle)")
            continue
        scc = overlaps[0]
        if members < scc:
            # grew: --update never widens a baseline (that would turn a
            # spec §1c failure green); the entry stays and the gate stays red
            changes.append(
                f"keep cycle {sorted(members)} as registered "
                f"(grew to {len(scc)} modules)"
            )
            kept_cycles.append(
                {"members": sorted(members), "edges": entry["edges"]}
            )
            continue
        edges = scc_edge_count(scc, root, cycle_deps)
        if scc != members:
            changes.append(
                f"cycle {sorted(members)} -> {sorted(scc)} (split or shrink)"
            )
        elif edges != entry["edges"]:
            changes.append(f"cycle edges {entry['edges']} -> {edges}")
        kept_cycles.append(
            {"members": sorted(scc), "edges": min(entry["edges"], edges)}
        )
    budget["cycles"] = kept_cycles

    catalogs = budget.get("catalogs", {})
    if not isinstance(catalogs, dict):
        changes.append("drop catalogs section (must be an object)")
        catalogs = {}
    stats = _catalog_stats(root)
    kept = {}
    for rel, cap in sorted(catalogs.items()):
        if not isinstance(cap, int):
            changes.append(f"drop catalogs {rel} (malformed entry)")
            continue
        stat = stats.get(rel)
        if stat is None or not stat[3]:
            changes.append(f"drop catalogs {rel} (no longer a catalog)")
            continue
        have = stat[1]
        if have <= CATALOG_CAP:
            changes.append(f"drop catalogs {rel} ({have} <= cap {CATALOG_CAP})")
            continue
        if have < cap:
            changes.append(f"catalogs {rel}: {cap} -> {have}")
        kept[rel] = min(cap, have)
    budget["catalogs"] = kept

    # prune notes whose subject vanished, keep everything else
    notes = budget.get("_notes")
    if isinstance(notes, dict):
        for section, keys in (
            ("classes", set(budget["classes"])),
            ("functions", set(budget["functions"])),
            ("exports", set(budget["exports"])),
            ("catalogs", set(budget["catalogs"])),
        ):
            block = notes.get(section)
            if isinstance(block, dict):
                notes[section] = {k: v for k, v in block.items() if k in keys}

    if not changes:
        # a tight budget must not be rewritten into the dumper's formatting
        print("budget already tight")
        return 0
    _dump_budget(root, budget)
    print("updated the budget:")
    for line in changes:
        print(f"  {line}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="scan this tree instead of the repo (for the self-test)",
    )
    parser.add_argument(
        "--report",
        action="store_true",
        help="print the values a baseline would register today, then exit",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help="shrink existing entries to measured values and drop dead ones",
    )
    args = parser.parse_args()
    root = args.root or REPO
    if args.report:
        print(report(args.root))
        return 0
    if args.update:
        return update_budget(args.root)
    violations = check(args.root)
    if violations:
        print("architecture shape budget exceeded:")
        for line in violations:
            print(f"  {line}")
        return 1
    print("architecture shape: ok")
    # a registered cycle that vanished is a win worth seeing, but it must not
    # fail the gate; --update records the shrink on the operator's next pass
    budget = load_budget(root)
    current = module_sccs(root, _deps(root)[1])
    for entry in budget.get("cycles", []):
        members = set(entry.get("members", [])) if isinstance(entry, dict) else set()
        if members and not any(scc & members for scc in current):
            print(
                f"note: cycle {sorted(members)} is fixed — "
                "run --update to record the shrink"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
