"""Current architecture docs must name the real layers and one facts source."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_architecture_layers_include_bot_and_the_real_dependency_order() -> None:
    text = (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    assert "## 七层，依赖只向下" in text
    assert "│ bot/" in text
    assert "| `zenagent/bot/` |" in text
    assert "zenagent/bot/gateway.py" in text
    assert "cli → bot → app → tools → agent → providers → types/events" in text


def test_arch_gov_is_marked_superseded_not_a_current_baseline() -> None:
    readme = (ROOT / "docs" / "arch-gov" / "README.md").read_text(encoding="utf-8")
    assert "SUPERSEDED" in readme
    assert "docs/architecture/budget.json" in readme
    assert "scripts/check_shape.py" in readme
    assert "scripts/import_graph.py" in readme
    docs_index = (ROOT / "docs" / "README.md").read_text(encoding="utf-8")
    row = next(line for line in docs_index.splitlines() if "[arch-gov/]" in line)
    assert "SUPERSEDED" in row
    brief = (ROOT / "docs" / "arch-gov" / "brief.md").read_text(encoding="utf-8")
    assert brief.startswith("> **SUPERSEDED")


def test_architecture_doc_requires_unregistered_over_threshold_functions_to_fail() -> None:
    text = (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    assert "未登记的超阈函数直接判红" in text
    assert "新巨型函数暂不入约束" not in text


def test_public_entry_docs_use_the_seven_layer_story() -> None:
    for rel in (
        "README.md",
        "README.zh-CN.md",
        "docs/README.md",
        "docs/index.md",
    ):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "六层" not in text, f"{rel} still says 六层"
        assert "Six layers" not in text, f"{rel} still says Six layers"


def test_architecture_full_html_is_marked_superseded() -> None:
    html = (ROOT / "docs" / "public" / "architecture-full.html").read_text(
        encoding="utf-8"
    )
    assert '<meta name="arch-status" content="superseded">' in html
    assert "SUPERSEDED" in html
    architecture = (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    assert "互为正典" not in architecture
    assert "核心架构资产" not in architecture
