"""The architecture shape gate, end to end through the CLI.

Each ruler gets one fail case (spec acceptance §2), plus the spec's
acceptance pins: the mixin bypass test (§3), the RpcHost false-positive test
(§4), the deleted-LOC proof (§5) and the catalog-in-entries rule (§6).
"""

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_shape.py"


def run_gate(root: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root), *extra],
        capture_output=True,
        text=True,
        check=False,
    )


def write_budget(root: Path, **sections) -> None:
    (root / "docs" / "architecture").mkdir(parents=True, exist_ok=True)
    (root / "docs" / "architecture" / "budget.json").write_text(json.dumps(sections))


def py_class(root: Path, rel: str, name: str, public: int) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"class {name}:\n"
        + "".join(f"    def m{i}(self):\n        pass\n" for i in range(public))
    )


# --------------------------------------------------------------- the rulers ---

def test_small_tree_passes(tmp_path):
    (tmp_path / "zenagent").mkdir()
    (tmp_path / "zenagent" / "tiny.py").write_text("x = 1\n")
    result = run_gate(tmp_path)
    assert result.returncode == 0, result.stdout


def test_class_gaining_a_public_method_fails(tmp_path):
    py_class(tmp_path, "zenagent/c.py", "C", 45)
    write_budget(
        tmp_path, classes={"zenagent.c.C": {"public": 45, "attrs": 0, "wmc": 0}}
    )
    assert run_gate(tmp_path).returncode == 0
    py_class(tmp_path, "zenagent/c.py", "C", 46)
    result = run_gate(tmp_path)
    assert result.returncode == 1
    assert "zenagent.c.C: public 46 > 45" in result.stdout


def test_function_gaining_a_branch_fails(tmp_path):
    (tmp_path / "zenagent").mkdir()
    (tmp_path / "zenagent" / "f.py").write_text("def f():\n    pass\n")
    write_budget(tmp_path, functions={"zenagent/f.py::f": {"cx": 0, "lines": 2}})
    assert run_gate(tmp_path).returncode == 0
    (tmp_path / "zenagent" / "f.py").write_text(
        "def f():\n    if x:\n        pass\n"
    )
    result = run_gate(tmp_path)
    assert result.returncode == 1
    assert "zenagent/f.py::f: cx 1 > 0" in result.stdout


def test_module_gaining_an_export_fails(tmp_path):
    src = tmp_path / "desktop" / "src"
    src.mkdir(parents=True)
    (src / "m.ts").write_text("".join(f"export const v{i} = {i}\n" for i in range(26)))
    write_budget(tmp_path, exports={"desktop/src/m.ts": 26})
    assert run_gate(tmp_path).returncode == 0
    (src / "m.ts").write_text(
        "".join(f"export const v{i} = {i}\n" for i in range(27))
    )
    result = run_gate(tmp_path)
    assert result.returncode == 1
    assert "desktop/src/m.ts: exports 27 > 26" in result.stdout


def test_new_import_cycle_fails(tmp_path):
    (tmp_path / "zenagent").mkdir()
    (tmp_path / "zenagent" / "a.py").write_text("import zenagent.b\n")
    (tmp_path / "zenagent" / "b.py").write_text("import zenagent.a\n")
    result = run_gate(tmp_path)
    assert result.returncode == 1
    assert "new import cycle" in result.stdout and "zenagent.a" in result.stdout


# ------------------------------------------------- spec §3: the bypass test ---

def test_moving_public_methods_into_a_mixin_does_not_shrink_the_class(tmp_path):
    """Splitting a class across files must not read as treating it: the
    closure counts every in-package base, so the numbers cannot move."""
    (tmp_path / "zenagent").mkdir()
    (tmp_path / "zenagent" / "app.py").write_text(
        "from zenagent.part import Part\n"
        "class App(Part):\n"
        + "".join(f"    def m{i}(self):\n        pass\n" for i in range(20))
    )
    (tmp_path / "zenagent" / "part.py").write_text(
        "class Part:\n"
        + "".join(f"    def p{i}(self):\n        pass\n" for i in range(25))
    )
    write_budget(
        tmp_path, classes={"zenagent.app.App": {"public": 45, "attrs": 0, "wmc": 0}}
    )
    assert run_gate(tmp_path).returncode == 0
    # "fix" it by moving 25 public methods into a brand-new mixin file:
    (tmp_path / "zenagent" / "more.py").write_text(
        "class More:\n"
        + "".join(f"    def q{i}(self):\n        pass\n" for i in range(25))
    )
    (tmp_path / "zenagent" / "app.py").write_text(
        "from zenagent.part import Part\n"
        "from zenagent.more import More\n"
        "class App(Part, More):\n"
        + "".join(f"    def m{i}(self):\n        pass\n" for i in range(20))
    )
    result = run_gate(tmp_path)
    # closure is still 70 public methods (20+25+25); the budget has 45, so the
    # gate bites exactly as it did before the cosmetic move.
    assert result.returncode == 1
    assert "zenagent.app.App: public 70 > 45" in result.stdout


# ------------------------------------------- spec §4: the false-positive test --

def test_wide_wmc_dispatch_class_registered_at_measured_passes(tmp_path):
    """RpcHost's shape: WMC 266 over 4 public methods — complex but narrow.
    Registered at its measured values it must sit green, with the gate
    saying nothing about it."""
    (tmp_path / "zenagent").mkdir()
    (tmp_path / "zenagent" / "host.py").write_text(
        "class Host:\n"
        "    def serve(self):\n"
        + "".join(
            f"        if kind == {i!r}:\n            return {i}\n" for i in range(260)
        )
        + "        raise ValueError\n"
        + "    def stop(self):\n        pass\n"
    )
    write_budget(
        tmp_path,
        classes={"zenagent.host.Host": {"public": 2, "attrs": 0, "wmc": 260}},
        functions={"zenagent/host.py::Host.serve": {"cx": 260, "lines": 522}},
    )
    result = run_gate(tmp_path)
    assert result.returncode == 0, result.stdout
    assert "zenagent.host.Host" not in result.stdout


# ------------------------------------------------ spec §5: the LOC gate is gone

def test_an_oversized_plain_file_no_longer_fails(tmp_path):
    (tmp_path / "zenagent").mkdir()
    (tmp_path / "zenagent" / "big.py").write_text("# line\n" * 801)
    result = run_gate(tmp_path)
    assert result.returncode == 0, result.stdout


# ------------------------------------------------ spec §6: catalogs in entries

def _catalog(path: Path, entries: int, code_lines: int = 0) -> None:
    body = "".join(f'    "key{i}": "value {i}",\n' for i in range(entries))
    code = "".join(f"x{i} = {i}\n" for i in range(code_lines))
    path.write_text(f"D = {{\n{body}}}\n\n{code}")


def test_message_dictionaries_are_measured_in_entries(tmp_path):
    (tmp_path / "zenagent").mkdir()
    _catalog(tmp_path / "zenagent" / "i18n.py", entries=850)
    result = run_gate(tmp_path)
    assert result.returncode == 1
    assert "850 entries" in result.stdout and "catalog cap 800" in result.stdout
    write_budget(tmp_path, catalogs={"zenagent/i18n.py": 850})
    assert run_gate(tmp_path).returncode == 0


def test_logic_stuffed_into_a_dictionary_cannot_escape(tmp_path):
    (tmp_path / "zenagent").mkdir()
    _catalog(tmp_path / "zenagent" / "sneaky.py", entries=100, code_lines=750)
    result = run_gate(tmp_path)
    assert result.returncode == 1
    assert "dropped out of catalog territory" in result.stdout


# ------------------------------------------------------------- discipline -----

def test_stray_top_level_budget_keys_are_reported(tmp_path):
    (tmp_path / "zenagent").mkdir()
    (tmp_path / "zenagent" / "tiny.py").write_text("x = 1\n")
    write_budget(tmp_path, classes={}, zenagent={"zenagent/tiny.py": 999})
    result = run_gate(tmp_path)
    assert result.returncode == 1
    assert 'stray top-level key "zenagent"' in result.stdout


def test_new_giant_function_requires_registration_end_to_end(tmp_path):
    body = "def f(a):\n" + "".join(
        f"    if a == {i}:\n        return {i}\n" for i in range(40)
    )
    (tmp_path / "zenagent").mkdir()
    (tmp_path / "zenagent" / "big.py").write_text(body)
    result = run_gate(tmp_path)
    assert result.returncode == 1, result.stdout
    assert "zenagent/big.py::f" in result.stdout
    assert "not registered" in result.stdout
    write_budget(
        tmp_path,
        functions={"zenagent/big.py::f": {"cx": 40, "lines": 81}},
    )
    assert run_gate(tmp_path).returncode == 0, result.stdout


# ---------------------------------------------------------------- --update ----

def _tighten(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root), "--update"],
        capture_output=True,
        text=True,
        check=False,
    )


def test_update_shrinks_caps_drops_dead_entries_and_never_adds(tmp_path):
    py_class(tmp_path, "zenagent/c.py", "C", 45)             # shrank from 60
    (tmp_path / "zenagent" / "gone.py").write_text("x = 1\n")
    py_class(tmp_path, "zenagent/new.py", "N", 50)           # unregistered debt
    write_budget(
        tmp_path,
        classes={"zenagent.c.C": {"public": 60, "attrs": 0, "wmc": 0}},
        functions={"zenagent/gone.py::f": {"cx": 0, "lines": 2}},
        _notes={"_readme": "keep me", "classes": {"zenagent.c.C": "payback"}},
    )
    result = _tighten(tmp_path)
    assert result.returncode == 0, result.stdout
    data = json.loads(
        (tmp_path / "docs" / "architecture" / "budget.json").read_text()
    )
    assert data["classes"] == {"zenagent.c.C": {"public": 45, "attrs": 0, "wmc": 0}}
    assert data["functions"] == {}
    assert data["_notes"]["_readme"] == "keep me"
    # the kept entry keeps its note; the dropped function had none to prune
    assert data["_notes"]["classes"] == {"zenagent.c.C": "payback"}
    assert "drop" in result.stdout and "45" in result.stdout
    # --update never registers the new debt by itself:
    assert run_gate(tmp_path).returncode == 1
    assert "zenagent.new.N" in run_gate(tmp_path).stdout
