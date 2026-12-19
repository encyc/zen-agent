"""CI and the release workflow must run the same style of gate as local dev."""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_gate_sync_installs_bot_extra() -> None:
    text = (ROOT / "scripts" / "check.sh").read_text(encoding="utf-8")
    assert "uv sync --extra cli --extra bot --dev" in text


def test_ci_matrix_covers_every_supported_python_minor() -> None:
    yaml = pytest.importorskip("yaml")
    data = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )
    matrix = data["jobs"]["check"]["strategy"]["matrix"]
    assert matrix["python"] == ["3.11", "3.12", "3.13", "3.14"]


def test_publish_runs_the_test_gate_before_building() -> None:
    yaml = pytest.importorskip("yaml")
    data = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "publish.yml").read_text(encoding="utf-8")
    )
    steps = data["jobs"]["publish"]["steps"]
    names = [step.get("name") for step in steps]
    gate = "Run the test gate on the release commit"
    build = "Build sdist and wheel"
    assert gate in names and build in names
    assert names.index(gate) < names.index(build)
    gate_step = steps[names.index(gate)]
    assert gate_step.get("run") == "bash scripts/check.sh"
