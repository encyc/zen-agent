# tests/test_docs_automations.py
"""The automations guide must describe the CLI and the files that exist.

Docs drift silently; these greps are the cheap tripwire. They are deliberately
about *presence*, not wording — the guide can be rewritten freely as long as
every subcommand and every file it owns stays documented.
"""

from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def test_docs_automations_documents_every_subcommand():
    text = (REPO / "docs" / "guide" / "automations.md").read_text(encoding="utf-8")
    for sub in (
        "add",
        "list",
        "show",
        "edit",
        "enable",
        "disable",
        "rm",
        "history",
        "run",
    ):
        assert f"zen automations {sub}" in text, sub
    for word in (
        "desktop app",
        "权限",
        "tasks.json",
        "runs.jsonl",
        "timeout",
        "anchor",
    ):
        assert word in text, word
    # The retired per-project daemon must not be documented as if it exists.
    assert "zen daemon install" not in text


def test_the_guide_index_points_at_the_guide():
    index = (REPO / "docs" / "README.md").read_text(encoding="utf-8")
    assert "guide/automations.md" in index
