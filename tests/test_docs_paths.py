"""Every ``zenagent/*.py`` path a reference doc cites must exist.

Prose drifts silently: a refactor moves a file and the docs keep pointing at the
old one. This gate only checks existence (not behaviour), so it stays cheap and
truthful.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: The docs whose job is to say where code lives.
DOCS = [
    ROOT / "docs" / "architecture.md",
    ROOT / "docs" / "testing.md",
    ROOT / "docs" / "frontend-matrix.md",
    *sorted((ROOT / "docs" / "guide").glob("*.md")),
    *sorted((ROOT / "docs" / "reference").glob("*.md")),
    *sorted((ROOT / "docs" / "internals").glob("*.md")),
    ROOT / "docs" / "feature-map.md",
]

#: Source paths inside backticks. ``zenagent/...`` is absolute and a bare
#: ``providers/...`` means the same thing (docs shorten it); brace/star forms
#: are skipped because they name a family of files, not one path.
TOKEN = re.compile(r"`((?:zenagent/)?(?:agent|app|bot|cli|tools|providers|mcp|i18n|prompts)/[A-Za-z0-9_/.-]+\.py)`")

#: ``module.attr`` citations omit the ``.py`` suffix (``app/bootstrap.prepare()``,
#: ``app/records.open_session``); TOKEN cannot see them. The candidate file is
#: the part before the dotted attachment plus ``.py``.
SYMBOL_TOKEN = re.compile(
    r"`((?:zenagent/)?(?:agent|app|bot|cli|tools|providers|mcp|i18n|prompts)/[A-Za-z0-9_/]+)"
    r"\.([A-Za-z_][A-Za-z0-9_]*(?:\(\))?)`"
)

#: A dotted suffix that is a file extension, not a symbol attachment.
FILE_SUFFIXES = {"py", "md", "json", "toml", "yaml", "yml", "txt", "sh", "ts", "tsx", "html", "css"}


def _source_file(path: str) -> Path:
    """Resolve a bare ``app/...`` path the same way the doc reader does."""
    return ROOT / path if path.startswith("zenagent/") else ROOT / "zenagent" / path


def test_cited_source_paths_exist():
    missing = []
    for doc in DOCS:
        for line_no, line in enumerate(doc.read_text(encoding="utf-8").splitlines(), 1):
            for path in TOKEN.findall(line):
                if not _source_file(path).is_file():
                    missing.append(f"{doc.relative_to(ROOT)}:{line_no}: {path}")
    assert missing == []


def test_cited_source_symbols_point_at_existing_files():
    missing = []
    for doc in DOCS:
        for line_no, line in enumerate(doc.read_text(encoding="utf-8").splitlines(), 1):
            for path, symbol in SYMBOL_TOKEN.findall(line):
                if symbol.removesuffix("()") in FILE_SUFFIXES:
                    continue
                if not _source_file(path + ".py").is_file():
                    missing.append(f"{doc.relative_to(ROOT)}:{line_no}: {path}.{symbol}")
    assert missing == []
