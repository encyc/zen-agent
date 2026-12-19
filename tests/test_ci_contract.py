"""CI and the release workflow must run the same style of gate as local dev."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_gate_sync_installs_bot_extra() -> None:
    text = (ROOT / "scripts" / "check.sh").read_text(encoding="utf-8")
    assert "uv sync --extra cli --extra bot --dev" in text


def test_ci_matrix_covers_every_supported_python_minor() -> None:
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    for version in ("3.11", "3.12", "3.13", "3.14"):
        assert f'"{version}"' in text, f"ci.yml matrix is missing Python {version}"


def test_publish_runs_the_test_gate_before_building() -> None:
    text = (ROOT / ".github" / "workflows" / "publish.yml").read_text(encoding="utf-8")
    gate = "Run the test gate on the release commit"
    build = "Build sdist and wheel"
    assert gate in text and build in text
    assert text.index(gate) < text.index(build)
