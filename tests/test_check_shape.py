"""Unit tests for scripts/check_shape.py measuring core (Task 1).

Fixtures mirror the real layout the gate scans: a `zenagent/` package dir
and a `desktop/` tree under tmp_path, so the measured keys are the real
shapes (`zenagent.sub.Sub`, `zenagent/mod.py::C.m`, `desktop/src/...`).
"""

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import check_shape  # noqa: E402
from check_shape import (  # noqa: E402
    FunctionMetric,
    ClassMetric,
    count_ts_exports,
    measure_catalogs,
    measure_python_classes,
    measure_python_functions,
    module_sccs,
    scc_edge_count,
)


# ----------------------------------------------------------- class closure ---

def test_closure_counts_mixin_methods(tmp_path):
    """Base lives in another file, Sub inherits it: public/wmc merge over the
    closure, methods dedupe by name and the subclass override wins."""
    pkg = tmp_path / "zenagent"
    pkg.mkdir()
    (pkg / "base.py").write_text(
        "class Base:\n"
        "    def alpha(self):\n"
        "        if x:\n"              # overridden below: must NOT count
        "            pass\n"
        "    def beta(self):\n"
        "        if y:\n"              # survives into the closure: wmc 1
        "            pass\n"
    )
    (pkg / "sub.py").write_text(
        "from .base import Base\n"
        "class Sub(Base):\n"
        "    def alpha(self):\n"
        "        pass\n"
        "    def gamma(self):\n"
        "        pass\n"
    )
    sub = measure_python_classes(tmp_path)["zenagent.sub.Sub"]
    # closure methods {alpha, beta, gamma}; Sub.alpha overrides Base.alpha
    # (counted once, its branch-free body wins): only beta's if survives.
    assert sub == ClassMetric(public=3, attrs=0, wmc=1)


def test_external_base_stops_the_recursion(tmp_path):
    """A base the package does not define (Textual widget, ABC, ...) ends the
    closure walk instead of crashing or pulling in foreign methods."""
    pkg = tmp_path / "zenagent"
    pkg.mkdir()
    (pkg / "w.py").write_text(
        "class W(Widget):\n"
        "    def one(self):\n"
        "        pass\n"
    )
    w = measure_python_classes(tmp_path)["zenagent.w.W"]
    assert w == ClassMetric(public=1, attrs=0, wmc=0)


def test_same_simple_name_in_two_modules_is_two_objects(tmp_path):
    pkg = tmp_path / "zenagent"
    pkg.mkdir()
    (pkg / "a.py").write_text("class Foo:\n    def m(self):\n        pass\n")
    (pkg / "b.py").write_text(
        "class Foo:\n"
        "    def m(self):\n"
        "        pass\n"
        "    def n(self):\n"
        "        pass\n"
    )
    metrics = measure_python_classes(tmp_path)
    assert metrics["zenagent.a.Foo"] == ClassMetric(public=1, attrs=0, wmc=0)
    assert metrics["zenagent.b.Foo"] == ClassMetric(public=2, attrs=0, wmc=0)


def test_attrs_is_the_union_of_self_assignments(tmp_path):
    pkg = tmp_path / "zenagent"
    pkg.mkdir()
    (pkg / "s.py").write_text(
        "class S:\n"
        "    def __init__(self):\n"
        "        self.x = 1\n"
        "    def later(self):\n"
        "        self.y: int = 2\n"
        "        self.x = 3\n"          # repeat: union, not count
    )
    s = measure_python_classes(tmp_path)["zenagent.s.S"]
    # `__init__` is a private name: public counts only `later`.
    assert s == ClassMetric(public=1, attrs=2, wmc=0)


def test_class_in_package_init_keys_to_the_package(tmp_path):
    pkg = tmp_path / "zenagent"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("class Top:\n    def m(self):\n        pass\n")
    top = measure_python_classes(tmp_path)["zenagent.Top"]
    assert top.public == 1


# ---------------------------------------------------------------- functions ---

def test_function_cx_and_lines_use_the_pinned_rules(tmp_path):
    """Branch nodes: if/for/while/ifexp/except/with/assert/BoolOp/
    comprehension/try, one each; lines = end_lineno - lineno + 1."""
    pkg = tmp_path / "zenagent"
    pkg.mkdir()
    (pkg / "f.py").write_text(
        "def f(items, flag):\n"          # 1
        "    if flag and items:\n"       # 2  (If + BoolOp)
        "        for i in items:\n"      # 3
        "            yield [x for x in i if x]\n"  # 4 (one comprehension node)
        "\n"
    )
    f = measure_python_functions(tmp_path)["zenagent/f.py::f"]
    assert f == FunctionMetric(cx=4, lines=4)


def test_try_counts_one_plus_one_per_handler(tmp_path):
    pkg = tmp_path / "zenagent"
    pkg.mkdir()
    (pkg / "t.py").write_text(
        "def t():\n"
        "    try:\n"
        "        pass\n"
        "    except ValueError:\n"
        "        pass\n"
        "    except KeyError:\n"
        "        pass\n"
    )
    t = measure_python_functions(tmp_path)["zenagent/t.py::t"]
    assert t.cx == 3  # Try + 2 handlers


def test_nested_qualnames_get_their_own_entries(tmp_path):
    pkg = tmp_path / "zenagent"
    pkg.mkdir()
    (pkg / "n.py").write_text(
        "def outer():\n"
        "    def inner():\n"
        "        pass\n"
        "    return inner\n"
        "\n"
        "class C:\n"
        "    def m(self):\n"
        "        pass\n"
    )
    fns = measure_python_functions(tmp_path)
    assert "zenagent/n.py::outer" in fns
    assert "zenagent/n.py::outer.inner" in fns
    assert "zenagent/n.py::C.m" in fns


def test_functions_scope_covers_tests_directory(tmp_path):
    pkg = tmp_path / "zenagent"
    pkg.mkdir()
    (pkg / "x.py").write_text("x = 1\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text(
        "def test_x():\n"
        "    if a:\n"
        "        pass\n"
    )
    fns = measure_python_functions(tmp_path)
    assert "tests/test_x.py::test_x" in fns
    assert fns["tests/test_x.py::test_x"].cx == 1


# --------------------------------------------------------------- TS exports ---

def test_ts_exports_count_declaration_forms_only(tmp_path):
    base = tmp_path / "desktop" / "src"
    base.mkdir(parents=True)
    (base / "m.ts").write_text(
        "export const a = 1\n"
        "export function b() {}\n"
        "export default function c() {}\n"
        "export async function d() {}\n"
        "export interface E {}\n"
        "export type F = string\n"
        "export enum G {}\n"
        "export class H {}\n"
        "export let i = 2\n"
        "const hidden = 3\n"
        "export { hidden as j }\n"       # re-export form: not a declaration
    )
    out = count_ts_exports(tmp_path)
    assert out["desktop/src/m.ts"] == 9


def test_gen_ts_files_are_skipped(tmp_path):
    base = tmp_path / "desktop" / "src"
    base.mkdir(parents=True)
    (base / "wire.gen.ts").write_text("export const a = 1\nexport const b = 2\n")
    assert count_ts_exports(tmp_path) == {}


# ---------------------------------------------------------------- catalogs ---

def _catalog(path: Path, entries: int, code_lines: int = 0) -> None:
    body = "".join(f'    "key{i}": "value {i}",\n' for i in range(entries))
    body += "".join(f"    x{i} = {i}\n" for i in range(code_lines))
    path.write_text(f"D = {{\n{body}}}\n")


def test_catalog_classification_matches_the_old_rules(tmp_path):
    pkg = tmp_path / "zenagent"
    pkg.mkdir()
    _catalog(pkg / "pure.py", entries=60)
    _catalog(pkg / "mixed.py", entries=60, code_lines=20)   # ratio 75% < 85%
    _catalog(pkg / "small.py", entries=40)                  # below MIN_ENTRIES
    cats = measure_catalogs(tmp_path)
    assert cats["zenagent/pure.py"] == (62, 60)
    assert cats["zenagent/mixed.py"][1] is None
    assert cats["zenagent/small.py"][1] is None


# ------------------------------------------------------------------- cycles ---

def test_sccs_and_edge_count_on_a_two_module_cycle(tmp_path):
    pkg = tmp_path / "zenagent"
    pkg.mkdir()
    (pkg / "a.py").write_text("import zenagent.b\nimport zenagent.solo\n")
    (pkg / "b.py").write_text("import zenagent.a\n")
    (pkg / "solo.py").write_text("x = 1\n")
    sccs = module_sccs(tmp_path)
    assert len(sccs) == 1
    (scc,) = sccs
    assert scc == {"zenagent.a", "zenagent.b"}
    assert scc_edge_count(scc, tmp_path) == 2


def test_module_sccs_empty_when_no_cycle(tmp_path):
    pkg = tmp_path / "zenagent"
    pkg.mkdir()
    (pkg / "a.py").write_text("import zenagent.b\n")
    (pkg / "b.py").write_text("x = 1\n")
    assert module_sccs(tmp_path) == []
