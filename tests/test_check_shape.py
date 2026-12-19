"""Unit tests for scripts/check_shape.py measuring core (Task 1).

Fixtures mirror the real layout the gate scans: a `zenagent/` package dir
and a `desktop/` tree under tmp_path, so the measured keys are the real
shapes (`zenagent.sub.Sub`, `zenagent/mod.py::C.m`, `desktop/src/...`).
"""

import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from check_shape import (
    ClassMetric,
    FunctionMetric,
    check,
    count_ts_exports,
    load_budget,
    measure_catalogs,
    measure_python_classes,
    measure_python_functions,
    module_sccs,
    scc_edge_count,
    update_budget,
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
    """Valid Python: entries are the dictionary, code lines follow it (regex
    classification treats the two identically)."""
    body = "".join(f'    "key{i}": "value {i}",\n' for i in range(entries))
    code = "".join(f"x{i} = {i}\n" for i in range(code_lines))
    path.write_text(f"D = {{\n{body}}}\n\n{code}")


def test_catalog_classification_matches_the_old_rules(tmp_path):
    pkg = tmp_path / "zenagent"
    pkg.mkdir()
    _catalog(pkg / "pure.py", entries=60)
    _catalog(pkg / "mixed.py", entries=60, code_lines=20)   # ratio 75% < 85%
    _catalog(pkg / "small.py", entries=40)                  # below MIN_ENTRIES
    cats = measure_catalogs(tmp_path)
    assert cats["zenagent/pure.py"] == (63, 60)  # D = { + 60 entries + } + blank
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


# ------------------------------------------------------------ budget gate ---
# Task 2: verdicts over docs/architecture/budget.json. Fixture layout mirrors
# the real tree: zenagent/ sources + docs/architecture/budget.json.



def _pkg_file(root: Path, name: str, text: str) -> Path:
    pkg = root / "zenagent"
    pkg.mkdir(exist_ok=True)
    path = pkg / name
    path.write_text(text)
    return path


def _public_class(n: int) -> str:
    return "class C:\n" + "".join(
        f"    def m{i}(self):\n        pass\n" for i in range(n)
    )


def _budget(root: Path, **sections) -> None:
    (root / "docs" / "architecture").mkdir(parents=True, exist_ok=True)
    (root / "docs" / "architecture" / "budget.json").write_text(
        json.dumps(sections)
    )


def test_load_budget_missing_file_is_an_empty_budget(tmp_path):
    assert load_budget(tmp_path) == {}


def test_clean_tree_passes_with_no_budget(tmp_path):
    _pkg_file(tmp_path, "a.py", "x = 1\n")
    assert check(tmp_path) == []


def test_class_growing_past_its_registration_fails(tmp_path):
    # registered entries must sit over a threshold: a 3-public class cannot
    # be registered at all (dead-config rule, tested separately).
    _pkg_file(tmp_path, "c.py", _public_class(45))
    _budget(tmp_path, classes={"zenagent.c.C": {"public": 45, "attrs": 0, "wmc": 0}})
    assert check(tmp_path) == []
    path = _pkg_file(tmp_path, "c.py", _public_class(46))
    out = check(tmp_path)
    assert any("zenagent.c.C: public 46 > 45" in v for v in out), (path, out)


def test_class_over_threshold_without_entry_fails(tmp_path):
    _pkg_file(tmp_path, "c.py", _public_class(45))
    out = check(tmp_path)
    assert any("zenagent.c.C" in v and "not registered" in v for v in out)


def test_registered_class_at_measured_values_passes(tmp_path):
    _pkg_file(tmp_path, "c.py", _public_class(45))
    _budget(tmp_path, classes={"zenagent.c.C": {"public": 45, "attrs": 0, "wmc": 0}})
    assert check(tmp_path) == []


def test_class_that_dropped_under_every_threshold_is_dead_config(tmp_path):
    _pkg_file(tmp_path, "c.py", _public_class(2))
    _budget(tmp_path, classes={"zenagent.c.C": {"public": 45, "attrs": 0, "wmc": 0}})
    out = check(tmp_path)
    assert any("zenagent.c.C" in v and "drop the entry" in v for v in out)


def test_class_stale_headroom_must_be_rerecorded(tmp_path):
    _pkg_file(tmp_path, "c.py", _public_class(45))
    _budget(tmp_path, classes={"zenagent.c.C": {"public": 60, "attrs": 0, "wmc": 0}})
    out = check(tmp_path)
    assert any("recorded at 60 but is 45" in v for v in out)


def test_function_growth_fails_on_cx_and_lines(tmp_path):
    body = "def f():\n    pass\n"
    _pkg_file(tmp_path, "f.py", body)
    _budget(tmp_path, functions={"zenagent/f.py::f": {"cx": 0, "lines": 2}})
    assert check(tmp_path) == []
    _pkg_file(tmp_path, "f.py", "def f():\n    if x:\n        pass\n    return 1\n")
    out = check(tmp_path)
    assert any("zenagent/f.py::f: cx 1 > 0" in v for v in out)
    assert any("zenagent/f.py::f: lines 4 > 2" in v for v in out)


def test_new_giant_function_requires_registration(tmp_path):
    body = "def f(a):\n" + "".join(
        f"    if a == {i}:\n        return {i}\n" for i in range(40)
    )
    _pkg_file(tmp_path, "big.py", body)
    measured = measure_python_functions(tmp_path)["zenagent/big.py::f"]
    assert measured.cx > 30
    out = check(tmp_path)
    assert any(
        "zenagent/big.py::f" in violation
        and "not registered" in violation
        and f"cx {measured.cx}" in violation
        for violation in out
    )
    _budget(
        tmp_path,
        functions={
            "zenagent/big.py::f": {"cx": measured.cx, "lines": measured.lines}
        },
    )
    assert check(tmp_path) == []


def test_function_entry_for_a_gone_function_is_dead_config(tmp_path):
    _pkg_file(tmp_path, "f.py", "x = 1\n")
    _budget(tmp_path, functions={"zenagent/f.py::f": {"cx": 0, "lines": 2}})
    out = check(tmp_path)
    assert any("zenagent/f.py::f" in v and "drop the entry" in v for v in out)


def _ts_file(root: Path, rel: str, exports: int) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"export const v{i} = {i}\n" for i in range(exports)))


def test_export_surface_gates_growth_and_unregistered_files(tmp_path):
    _ts_file(tmp_path, "desktop/src/m.ts", 30)
    out = check(tmp_path)
    assert any("desktop/src/m.ts" in v and "not registered" in v for v in out)
    _budget(tmp_path, exports={"desktop/src/m.ts": 30})
    assert check(tmp_path) == []
    _ts_file(tmp_path, "desktop/src/m.ts", 31)
    assert any("desktop/src/m.ts: exports 31 > 30" in v for v in check(tmp_path))


def test_export_entry_under_the_cap_is_dead_config(tmp_path):
    _ts_file(tmp_path, "desktop/src/m.ts", 20)
    _budget(tmp_path, exports={"desktop/src/m.ts": 30})
    out = check(tmp_path)
    assert any("desktop/src/m.ts" in v and "drop the entry" in v for v in out)


def _ring(root: Path, names: list[str]) -> None:
    for i, n in enumerate(names):
        _pkg_file(root, f"{n}.py", f"import zenagent.{names[(i + 1) % len(names)]}\n")


def test_unregistered_cycle_is_a_new_cycle_violation(tmp_path):
    _ring(tmp_path, ["a", "b"])
    out = check(tmp_path)
    assert any("new import cycle" in v and "zenagent.a" in v for v in out)


def test_registered_cycle_passes_at_measured_members_and_edges(tmp_path):
    _ring(tmp_path, ["a", "b"])
    _budget(tmp_path, cycles=[{"members": ["zenagent.a", "zenagent.b"], "edges": 2}])
    assert check(tmp_path) == []


def test_cycle_growing_a_member_fails(tmp_path):
    _ring(tmp_path, ["a", "b"])
    _budget(tmp_path, cycles=[{"members": ["zenagent.a", "zenagent.b"], "edges": 2}])
    _pkg_file(tmp_path, "c.py", "import zenagent.a\n")
    _pkg_file(tmp_path, "b.py", "import zenagent.a\nimport zenagent.c\n")
    out = check(tmp_path)
    assert any("cycle grew" in v for v in out)


def test_cycle_edge_growth_with_same_members_fails(tmp_path):
    _ring(tmp_path, ["a", "b", "c"])  # ring: 3 edges
    _budget(
        tmp_path,
        cycles=[{"members": ["zenagent.a", "zenagent.b", "zenagent.c"], "edges": 3}],
    )
    assert check(tmp_path) == []
    _pkg_file(tmp_path, "a.py", "import zenagent.b\nimport zenagent.c\n")  # chord
    out = check(tmp_path)
    assert any("cycle edges 4 > 3" in v for v in out)


def test_cycle_splitting_is_allowed_shrink(tmp_path):
    _ring(tmp_path, ["a", "b", "c"])
    _budget(
        tmp_path,
        cycles=[{"members": ["zenagent.a", "zenagent.b", "zenagent.c"], "edges": 3}],
    )
    _pkg_file(tmp_path, "c.py", "x = 1\n")  # break c->a: SCC splits
    assert check(tmp_path) == []


def test_malformed_cycle_entry_is_reported(tmp_path):
    _pkg_file(tmp_path, "a.py", "x = 1\n")
    _budget(tmp_path, cycles=[["zenagent.a", "zenagent.b"]])
    out = check(tmp_path)
    assert any("malformed cycle entry" in v for v in out)


def test_catalog_over_the_entry_cap_fails(tmp_path):
    body = "".join(f'    "k{i}": "v {i}",\n' for i in range(900))
    _pkg_file(tmp_path, "cat.py", f"D = {{\n{body}}}\n")
    out = check(tmp_path)
    assert any("900 entries" in v and "zenagent/cat.py" in v for v in out)


def test_registered_catalog_passes_then_growth_fails(tmp_path):
    body = "".join(f'    "k{i}": "v {i}",\n' for i in range(900))
    _pkg_file(tmp_path, "cat.py", f"D = {{\n{body}}}\n")
    _budget(tmp_path, catalogs={"zenagent/cat.py": 900})
    assert check(tmp_path) == []
    body = body + '    "kx": "vx",\n'
    _pkg_file(tmp_path, "cat.py", f"D = {{\n{body}}}\n")
    assert any("901 entries" in v for v in check(tmp_path))


def test_catalog_that_gains_logic_cannot_escape_every_ruler(tmp_path):
    """Without the LOC cap, a dictionary stuffed with logic used to leave all
    rulers' scope: ≥50 entries but ratio below 85% and >800 lines must fail."""
    pkg = tmp_path / "zenagent"
    pkg.mkdir(exist_ok=True)
    _catalog(pkg / "sneaky.py", entries=100, code_lines=750)
    out = check(tmp_path)
    assert any("dropped out of catalog territory" in v for v in out)


def test_stray_top_level_budget_keys_are_reported(tmp_path):
    _pkg_file(tmp_path, "a.py", "x = 1\n")
    _budget(tmp_path, classes={}, zenagent={"zenagent/a.py": 999})
    out = check(tmp_path)
    assert any('stray top-level key "zenagent"' in v for v in out)


def test_update_shrinks_drops_and_never_adds(tmp_path, capsys):
    _pkg_file(tmp_path, "c.py", _public_class(45))          # shrank from 60
    _pkg_file(tmp_path, "gone.py", "x = 1\n")               # entry's fn is gone
    _pkg_file(tmp_path, "new.py", _public_class(50))        # over threshold, unregistered
    _budget(
        tmp_path,
        classes={"zenagent.c.C": {"public": 60, "attrs": 0, "wmc": 0}},
        functions={"zenagent/gone.py::f": {"cx": 0, "lines": 2}},
        _notes={"_readme": "keep me"},
    )
    assert update_budget(tmp_path) == 0
    data = json.loads(
        (tmp_path / "docs" / "architecture" / "budget.json").read_text()
    )
    assert data["classes"] == {"zenagent.c.C": {"public": 45, "attrs": 0, "wmc": 0}}
    assert data["functions"] == {}
    assert data["_notes"]["_readme"] == "keep me"
    printed = capsys.readouterr().out
    assert "45" in printed and "drop" in printed
    # update must not silence the unregistered over-threshold class:
    assert any("zenagent.new.C" in v and "not registered" in v for v in check(tmp_path))


# ------------------------------------------------- final-review fix pass -----

def test_update_never_widens_a_grown_cycle(tmp_path):
    _ring(tmp_path, ["a", "b"])
    _budget(tmp_path, cycles=[{"members": ["zenagent.a", "zenagent.b"], "edges": 2}])
    # grow the SCC to three modules — a violation the gate reports
    _pkg_file(tmp_path, "c.py", "import zenagent.a\n")
    _pkg_file(tmp_path, "b.py", "import zenagent.a\nimport zenagent.c\n")
    assert any("cycle grew" in v for v in check(tmp_path))
    update_budget(tmp_path)
    data = json.loads(
        (tmp_path / "docs" / "architecture" / "budget.json").read_text()
    )
    assert data["cycles"] == [{"members": ["zenagent.a", "zenagent.b"], "edges": 2}]
    # ...and the gate stays red afterwards
    assert any("cycle grew" in v for v in check(tmp_path))


def test_ambiguous_base_name_is_a_named_violation(tmp_path):
    """Two in-package classes share the base's simple name: the closure is
    undefined, so the gate must name the knot instead of quietly stopping."""
    _pkg_file(tmp_path, "part_a.py", "class Part:\n    def p1(self):\n        pass\n")
    _pkg_file(tmp_path, "part_b.py", "class Part:\n    def p2(self):\n        pass\n")
    _pkg_file(
        tmp_path,
        "app.py",
        "class App(Part):\n    def a1(self):\n        pass\n",
    )
    out = check(tmp_path)
    assert any("ambiguous base" in v and "Part" in v for v in out), out


def test_ambiguous_closure_is_not_payable_headroom(tmp_path):
    """A decoy class collapsing the closure must not read as payable debt:
    no 're-record with --update' advice, and --update itself must not shrink
    the entry (that would ratify the loss)."""
    _pkg_file(
        tmp_path,
        "part_a.py",
        "class Part:\n"
        + "".join(f"    def p{i}(self):\n        pass\n" for i in range(25)),
    )
    _pkg_file(
        tmp_path,
        "app.py",
        "from .part_a import Part\nclass App(Part):\n"
        + "".join(f"    def m{i}(self):\n        pass\n" for i in range(20)),
    )
    _budget(tmp_path, classes={"zenagent.app.App": {"public": 45, "attrs": 0, "wmc": 0}})
    assert check(tmp_path) == []
    _pkg_file(tmp_path, "decoy.py", "class Part:\n    def q(self):\n        pass\n")
    out = check(tmp_path)
    assert any("ambiguous base" in v and "zenagent.part_a.Part" in v for v in out), out
    assert not any("re-record" in v for v in out)
    update_budget(tmp_path)
    data = json.loads(
        (tmp_path / "docs" / "architecture" / "budget.json").read_text()
    )
    assert data["classes"]["zenagent.app.App"]["public"] == 45


# --------------------------------------------------------- minors fix pass ---

def test_trystar_and_match_case_count_as_branches(tmp_path):
    """`except*` scores TryStar + one per handler; `match` scores one per
    case (both were invisible before the minors pass; the repo uses neither
    today, so baselines are unaffected)."""
    _pkg_file(
        tmp_path,
        "m.py",
        "def f(v):\n"
        "    match v:\n"
        "        case 1:\n"
        "            return 1\n"
        "        case _:\n"
        "            return 2\n"
        "\n"
        "def g():\n"
        "    try:\n"
        "        pass\n"
        "    except* ValueError:\n"
        "        pass\n",
    )
    fns = measure_python_functions(tmp_path)
    assert fns["zenagent/m.py::f"].cx == 2
    assert fns["zenagent/m.py::g"].cx == 2


def test_functions_wrapped_in_compound_statements_are_measured(tmp_path):
    """A def under a module-level if/try used to be invisible to every
    ruler; the walker now descends (classes stay top-level by design:
    TYPE_CHECKING stubs must not join the closure table)."""
    _pkg_file(
        tmp_path,
        "w.py",
        "if True:\n"
        "    def wrapped(a):\n"
        "        if a:\n"
        "            return 1\n"
        "        return 2\n"
        "\n"
        "try:\n"
        "    def tucked():\n"
        "        pass\n"
        "except OSError:\n"
        "    pass\n",
    )
    fns = measure_python_functions(tmp_path)
    assert fns["zenagent/w.py::wrapped"] == FunctionMetric(cx=1, lines=4)
    assert "zenagent/w.py::tucked" in fns


def test_malformed_budget_json_is_a_violation_not_a_traceback(tmp_path):
    _pkg_file(tmp_path, "a.py", "x = 1\n")
    (tmp_path / "docs" / "architecture").mkdir(parents=True)
    (tmp_path / "docs" / "architecture" / "budget.json").write_text("{oops")
    out = check(tmp_path)
    assert any("not valid JSON" in v for v in out)


def test_malformed_budget_sections_are_violations_not_crashes(tmp_path):
    _pkg_file(tmp_path, "a.py", "x = 1\n")
    _ts_file(tmp_path, "desktop/src/m.ts", 30)
    _budget(tmp_path, classes=[1, 2], exports={"desktop/src/m.ts": "many"})
    out = check(tmp_path)
    assert any("classes" in v and "must be an object" in v for v in out), out
    assert any("exports" in v and "integer" in v for v in out), out


def test_update_survives_malformed_sections(tmp_path):
    _pkg_file(tmp_path, "a.py", "x = 1\n")
    _ts_file(tmp_path, "desktop/src/m.ts", 30)
    _budget(tmp_path, exports={"desktop/src/m.ts": "many"})
    assert update_budget(tmp_path) == 0
    data = json.loads(
        (tmp_path / "docs" / "architecture" / "budget.json").read_text()
    )
    assert data["exports"] == {}


def test_update_leaves_a_tight_budget_file_untouched(tmp_path):
    _pkg_file(tmp_path, "c.py", _public_class(45))
    (tmp_path / "docs" / "architecture").mkdir(parents=True)
    path = tmp_path / "docs" / "architecture" / "budget.json"
    path.write_text(
        json.dumps(
            {"classes": {"zenagent.c.C": {"public": 45, "attrs": 0, "wmc": 0}}},
            indent=4,
        )
    )
    before = path.read_bytes()
    assert update_budget(tmp_path) == 0
    assert path.read_bytes() == before


def test_registered_catalog_that_gained_logic_is_not_told_to_drop(tmp_path):
    """Dropping the entry would leave the mixed file under ratchet-only
    rulers; the honest advice is extract-the-logic, not drop-the-entry."""
    pkg = tmp_path / "zenagent"
    pkg.mkdir()
    _catalog(pkg / "sneaky.py", entries=100, code_lines=750)
    _budget(tmp_path, catalogs={"zenagent/sneaky.py": 100})
    out = check(tmp_path)
    hits = [v for v in out if "zenagent/sneaky.py" in v]
    assert hits, out
    assert any("extract the logic or split" in v for v in hits)
    assert not any("drop the entry" in v for v in hits)


def test_a_fixed_cycle_is_reported_without_failing(tmp_path):
    """Splitting a registered cycle must be celebrated where the operator
    looks (gate stdout) without turning the gate red."""
    import subprocess

    _ring(tmp_path, ["a", "b"])
    _budget(tmp_path, cycles=[{"members": ["zenagent.a", "zenagent.b"], "edges": 2}])
    _pkg_file(tmp_path, "a.py", "x = 1\n")
    _pkg_file(tmp_path, "b.py", "x = 1\n")
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "check_shape.py"), "--root", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout
    assert "cycle" in result.stdout and "--update" in result.stdout
