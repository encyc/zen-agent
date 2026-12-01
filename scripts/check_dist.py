#!/usr/bin/env python3
"""Artifact contents gate for ``release-check.sh`` (wheel + sdist).

Lives in a file rather than a shell heredoc so the test suite can run it
against real and synthetic artifacts (``tests/test_release_artifacts.py``).
Every problem is printed to stderr and the process exits 1; a clean run
prints the two ``ok`` lines the release log has always shown.
"""

from __future__ import annotations

import sys
import tarfile
import zipfile

JUNK_SUFFIXES = (".append", ".orig", ".rej", ".bak", ".swp", ".tmp", ".pyc", ".DS_Store")
DEV_DIRS = ("tests/", "docs/", "evals/", "scripts/", ".github/", "examples/")

#: PEP 561 asks for a zero-byte marker; it is the one deliberate empty file.
ALLOWED_EMPTY = {"zenagent/py.typed"}


def check_wheel(zf: zipfile.ZipFile, version: str) -> tuple[list[str], list[str]]:
    dist_info = f"zenagent_py-{version}.dist-info"
    problems: list[str] = []
    entries = zf.infolist()
    wheel_names = [entry.filename for entry in entries]
    required = {
        "zenagent/__init__.py",
        "zenagent/cli/main.py",
        "zenagent/cli/tui/app.py",
        "zenagent/app/runtime.py",
        "zenagent/agent/agent.py",
        "zenagent/tools/web/providers.py",
        "zenagent/settings.py",
        # The marker's disappearance must fail here, not in a downstream
        # type check: this is the ship-audit for py.typed.
        "zenagent/py.typed",
        f"{dist_info}/METADATA",
        f"{dist_info}/entry_points.txt",
    }
    missing = sorted(required - set(wheel_names))
    if missing:
        problems.append(f"wheel is missing {missing}")
    shipped_dev = [
        name
        for name in wheel_names
        if name.startswith(DEV_DIRS) or "__pycache__" in name or name.endswith(JUNK_SUFFIXES)
    ]
    if shipped_dev:
        problems.append(f"wheel ships dev or junk files: {shipped_dev[:5]}")
    empty = [
        entry.filename
        for entry in entries
        if not entry.is_dir()
        and entry.file_size == 0
        and entry.filename not in ALLOWED_EMPTY
    ]
    if empty:
        problems.append(f"wheel ships empty files: {empty[:5]}")
    metadata = zf.read(f"{dist_info}/METADATA").decode("utf-8", "replace")
    for needle in (
        f"Version: {version}",
        "Name: zenagent-py",
        "Requires-Python: >=3.11",
        "Provides-Extra: cli",
        "Requires-Dist: textual",
    ):
        if needle not in metadata:
            problems.append(f"METADATA is missing {needle!r}")
    entry_points = zf.read(f"{dist_info}/entry_points.txt").decode("utf-8", "replace")
    if "zen = zenagent.cli.main:main" not in entry_points:
        problems.append("entry_points.txt does not define the zen command")
    return problems, wheel_names


def check_sdist(tf: tarfile.TarFile, version: str) -> list[str]:
    root = f"zenagent_py-{version}"
    members = [member.name for member in tf.getmembers()]
    sdist_names = [
        name[len(root) + 1 :] if name.startswith(root + "/") else name for name in members
    ]
    problems: list[str] = []
    required = {"pyproject.toml", "README.md", "zenagent/__init__.py", "zenagent/cli/tui/app.py"}
    missing = sorted(required - set(sdist_names))
    if missing:
        problems.append(f"sdist is missing {missing}")
    # The build backend rewrites pyproject.toml and keeps the original beside it;
    # that one is expected, unlike an editing leftover (`*.orig`, `*.append`, ...).
    shipped_dev = [
        name
        for name in sdist_names
        if (name.startswith(DEV_DIRS) or "__pycache__" in name or name.endswith(JUNK_SUFFIXES))
        and name != "pyproject.toml.orig"
    ]
    if shipped_dev:
        problems.append(f"sdist ships dev or junk files: {shipped_dev[:5]}")
    return problems


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print("usage: check_dist.py WHEEL SDIST VERSION", file=sys.stderr)
        return 2
    wheel_path, sdist_path, version = argv[1:4]
    problems: list[str] = []
    with zipfile.ZipFile(wheel_path) as zf:
        wheel_problems, wheel_names = check_wheel(zf, version)
    problems.extend(wheel_problems)
    with tarfile.open(sdist_path) as tf:
        problems.extend(check_sdist(tf, version))
    if problems:
        for problem in problems:
            print(f"  problem: {problem}", file=sys.stderr)
        return 1
    wheel_files = [name for name in wheel_names if not name.endswith("/")]
    print(f"  ok    wheel: {len(wheel_files)} files, no dev/junk/empty files")
    print("  ok    sdist: pyproject.toml + README.md + the package only")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
