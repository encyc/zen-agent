import math

import pytest

from zenagent.tools.chart import RENDER_CHART, validate_chart_args


def test_render_chart_metadata():
    assert RENDER_CHART.name == "render_chart"
    assert RENDER_CHART.approval == "read"

@pytest.mark.asyncio
async def test_bar_chart_returns_summary_text():
    res = await RENDER_CHART.execute(
        "tc-1",
        {
            "type": "bar",
            "title": "Q1-Q4 Revenue",
            "summary": "Revenue grew steadily from 100 to 160.",
            "labels": ["Q1", "Q2", "Q3", "Q4"],
            "series": [{"name": "Revenue", "data": [100, 120, 140, 160]}],
        },
        abort=None,
    )
    assert not res.is_error
    text = res.content[0].text
    assert "Q1-Q4 Revenue" in text
    assert "Revenue grew steadily from 100 to 160." in text

def test_pie_accepts_labels_plus_numbers_and_object_items():
    norm1 = validate_chart_args({
        "type": "pie", "title": "Share", "summary": "A leads",
        "labels": ["A", "B"], "series": [{"name": "Share", "data": [60, 40]}],
    })
    norm2 = validate_chart_args({
        "type": "pie", "title": "Share", "summary": "A leads",
        "series": [{"name": "Share", "data": [{"name": "A", "value": 60}, {"name": "B", "value": 40}]}],
    })
    assert norm1["series"][0]["data"] == norm2["series"][0]["data"]

def test_scatter_accepts_xy_pairs():
    norm = validate_chart_args({
        "type": "scatter", "title": "Latency vs Load", "summary": "Linear trend",
        "series": [{"name": "p95", "data": [[10, 1.2], [20, 2.5]]}],
    })
    assert len(norm["series"][0]["data"]) == 2

@pytest.mark.parametrize("bad_args", [
    {"type": "unknown", "title": "T", "summary": "S", "series": [{"name": "s", "data": [1]}]},
    {"type": "bar", "title": "", "summary": "S", "labels": ["a"], "series": [{"name": "s", "data": [1]}]},
    {"type": "bar", "title": "T", "summary": "", "labels": ["a"], "series": [{"name": "s", "data": [1]}]},
    {"type": "bar", "title": "T", "summary": "S", "labels": ["a"], "series": []},
    {"type": "line", "title": "T", "summary": "S", "labels": ["a"], "series": [{"name": "s", "data": [float("nan")]}]},
    {"type": "line", "title": "T", "summary": "S", "labels": ["a"], "series": [{"name": "s", "data": [math.inf]}]},
    {"type": "bar", "title": "T", "summary": "S", "labels": ["a"], "series": [{"name": f"s{i}", "data": [1]} for i in range(21)]},
    {"type": "line", "title": "T", "summary": "S", "labels": [str(i) for i in range(2001)], "series": [{"name": "s", "data": list(range(2001))}]},
    # Review fix 1: cartesian labels must match the data they name, or the
    # axis clips and the data table silently drops rows.
    {"type": "bar", "title": "T", "summary": "S", "labels": ["Q1"], "series": [{"name": "s", "data": [1, 2, 3, 4]}]},
    # Review fix 2: a pie renders only its first series; accepting more tells
    # the model both rendered while the user sees one.
    {"type": "pie", "title": "T", "summary": "S", "series": [
        {"name": "a", "data": [{"name": "x", "value": 1}]},
        {"name": "b", "data": [{"name": "y", "value": 2}]},
    ]},
])
@pytest.mark.asyncio
async def test_invalid_chart_args_return_error_result(bad_args):
    res = await RENDER_CHART.execute("tc-bad", bad_args, abort=None)
    assert res.is_error
