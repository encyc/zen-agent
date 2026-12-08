"""The ``render_chart`` tool: a desktop-only chart spec returned to the UI.

The model passes a flat, semantic JSON spec (not a raw ECharts option); the
desktop renders it with lazily-loaded ECharts and every other entry point
never sees the tool at all (``RuntimeOptions.desktop_charts`` gate in
``skills_recompose``). The tool itself is pure presentation: it validates the
spec with the standard library only, echoes back a one-line confirmation whose
``title``/``summary`` double as the TUI/REPL degradation text, and hands the
normalized spec to the UI through ``details`` (model-invisible).

Validation rejects instead of repairs: a spec the model can fix with a clear
error is worth more than a silently-filtered chart (NaN, oversized series,
unknown type). The frontend applies its own non-finite filtering as a second
line of defense — here the numbers must be finite to pass at all.
"""

from __future__ import annotations

import math
from typing import Any

from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.prompts import tool_description
from zenagent.tools._result import text_result

__all__ = [
    "CHART_TYPES",
    "MAX_POINTS_PER_SERIES",
    "MAX_SERIES",
    "RENDER_CHART",
    "validate_chart_args",
]

CHART_TYPES: tuple[str, ...] = ("bar", "line", "area", "pie", "scatter")
MAX_SERIES = 20
MAX_POINTS_PER_SERIES = 2000


def _number(value: Any, where: str) -> float:
    """One finite, non-bool number; ``True`` is not ``1`` in chart data."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{where} must be a number")  # noqa: TRY004 - validation errors are ValueError by contract
    if not math.isfinite(value):
        raise ValueError(f"{where} must be a finite number (NaN/Infinity)")
    return float(value)


def _text(args: dict, key: str, *, required: bool) -> str:
    value = args.get(key)
    if value is None:
        if required:
            raise ValueError(f"{key} is required")
        return ""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _flag(args: dict, key: str) -> bool:
    value = args.get(key)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean")  # noqa: TRY004 - validation errors are ValueError by contract
    return value


def _labels(args: dict) -> list[str]:
    labels = args.get("labels")
    if labels is None:
        return []
    if not isinstance(labels, list) or not all(
        isinstance(label, str) for label in labels
    ):
        raise ValueError("labels must be a list of strings")
    return labels


def _cartesian_series(args: dict, labels: list[str]) -> list[dict[str, Any]]:
    """bar/line/area: each series is a name plus a flat list of numbers."""
    series = args.get("series")
    if not isinstance(series, list) or not series:
        raise ValueError("series must be a non-empty list")
    if len(series) > MAX_SERIES:
        raise ValueError(f"at most {MAX_SERIES} series are supported")
    normalized: list[dict[str, Any]] = []
    for index, entry in enumerate(series):
        if not isinstance(entry, dict):
            raise ValueError(f"series[{index}] must be an object")  # noqa: TRY004 - validation errors are ValueError by contract
        name = _text(entry, "name", required=True)
        data = entry.get("data")
        if not isinstance(data, list) or not data:
            raise ValueError(f"series[{index}].data must be a non-empty list")
        if len(data) > MAX_POINTS_PER_SERIES:
            raise ValueError(
                f"series[{index}] has {len(data)} points; the limit is "
                f"{MAX_POINTS_PER_SERIES}"
            )
        # Labels name the axis categories; a mismatch would clip the chart and
        # silently drop data-table rows. Omitted labels stay legal (the
        # frontend indexes the categories), a wrong count never does.
        if labels and len(labels) != len(data):
            raise ValueError(
                f"series[{index}]: {len(data)} values do not match "
                f"{len(labels)} labels"
            )
        points = [_number(value, f"series[{index}].data[{i}]") for i, value in enumerate(data)]
        normalized.append({"name": name, "data": points})
    return normalized


def _pie_series(args: dict, labels: list[str]) -> list[dict[str, Any]]:
    """pie: ``labels + [numbers]`` or ``[{"name", "value"}]``, one shape out."""
    series = args.get("series")
    if not isinstance(series, list) or not series:
        raise ValueError("series must be a non-empty list")
    # The card renders exactly one ring; a second series would be confirmed to
    # the model yet never drawn.
    if len(series) != 1:
        raise ValueError(f"pie takes exactly one series (got {len(series)})")
    normalized: list[dict[str, Any]] = []
    for index, entry in enumerate(series):
        if not isinstance(entry, dict):
            raise ValueError(f"series[{index}] must be an object")  # noqa: TRY004 - validation errors are ValueError by contract
        name = _text(entry, "name", required=True)
        data = entry.get("data")
        if not isinstance(data, list) or not data:
            raise ValueError(f"series[{index}].data must be a non-empty list")
        if len(data) > MAX_POINTS_PER_SERIES:
            raise ValueError(
                f"series[{index}] has {len(data)} points; the limit is "
                f"{MAX_POINTS_PER_SERIES}"
            )
        items: list[dict[str, Any]] = []
        if all(isinstance(item, dict) for item in data):
            for i, item in enumerate(data):
                item_name = _text(item, "name", required=True)
                items.append(
                    {"name": item_name, "value": _number(item.get("value"), f"series[{index}].data[{i}].value")}
                )
        else:
            if labels and len(labels) != len(data):
                raise ValueError(
                    f"series[{index}]: {len(data)} values do not match "
                    f"{len(labels)} labels"
                )
            for i, value in enumerate(data):
                item_name = labels[i] if labels else str(i + 1)
                items.append(
                    {"name": item_name, "value": _number(value, f"series[{index}].data[{i}]")}
                )
        normalized.append({"name": name, "data": items})
    return normalized


def _scatter_series(args: dict) -> list[dict[str, Any]]:
    """scatter: each point is an ``[x, y]`` pair of finite numbers."""
    series = args.get("series")
    if not isinstance(series, list) or not series:
        raise ValueError("series must be a non-empty list")
    if len(series) > MAX_SERIES:
        raise ValueError(f"at most {MAX_SERIES} series are supported")
    normalized: list[dict[str, Any]] = []
    for index, entry in enumerate(series):
        if not isinstance(entry, dict):
            raise ValueError(f"series[{index}] must be an object")  # noqa: TRY004 - validation errors are ValueError by contract
        name = _text(entry, "name", required=True)
        data = entry.get("data")
        if not isinstance(data, list) or not data:
            raise ValueError(f"series[{index}].data must be a non-empty list")
        if len(data) > MAX_POINTS_PER_SERIES:
            raise ValueError(
                f"series[{index}] has {len(data)} points; the limit is "
                f"{MAX_POINTS_PER_SERIES}"
            )
        points = []
        for i, pair in enumerate(data):
            if (
                not isinstance(pair, (list, tuple))
                or len(pair) != 2
            ):
                raise ValueError(
                    f"series[{index}].data[{i}] must be an [x, y] pair"
                )
            points.append(
                [
                    _number(pair[0], f"series[{index}].data[{i}].x"),
                    _number(pair[1], f"series[{index}].data[{i}].y"),
                ]
            )
        normalized.append({"name": name, "data": points})
    return normalized


def validate_chart_args(args: dict[str, Any]) -> dict[str, Any]:
    """Validate one ``render_chart`` call; return the normalized spec.

    Raises ``ValueError`` with a model-fixable message on any bad field. Pie
    data comes out as ``[{"name", "value"}]`` regardless of which form went in.
    """
    if not isinstance(args, dict):
        raise ValueError("chart arguments must be an object")  # noqa: TRY004 - validation errors are ValueError by contract
    chart_type = args.get("type")
    if chart_type not in CHART_TYPES:
        raise ValueError(
            f"type must be one of {', '.join(CHART_TYPES)} (got {chart_type!r})"
        )
    title = _text(args, "title", required=True)
    summary = _text(args, "summary", required=True)
    labels = _labels(args)
    if chart_type == "pie":
        series = _pie_series(args, labels)
    elif chart_type == "scatter":
        series = _scatter_series(args)
    else:
        series = _cartesian_series(args, labels)
    return {
        "type": chart_type,
        "title": title,
        "subtitle": _text(args, "subtitle", required=False),
        "summary": summary,
        "labels": labels,
        "series": series,
        "x_label": _text(args, "x_label", required=False),
        "y_label": _text(args, "y_label", required=False),
        "stacked": _flag(args, "stacked"),
        "horizontal": _flag(args, "horizontal"),
        "donut": _flag(args, "donut"),
    }


async def _render_chart(
    tool_call_id: str, args: dict, abort, on_update=None
) -> ToolResultAgent:
    try:
        normalized = validate_chart_args(args)
    except ValueError as exc:
        return text_result(str(exc), is_error=True)
    text = (
        f"Chart rendered: {normalized['title']} "
        f"({normalized['type']}, {len(normalized['series'])} series). "
        f"Summary: {normalized['summary']}"
    )
    return text_result(text, chart=normalized)


RENDER_CHART = AgentTool(
    name="render_chart",
    description=tool_description("render_chart"),
    parameters={
        "type": "object",
        "properties": {
            "type": {
                "type": "string",
                "enum": list(CHART_TYPES),
                "description": "Chart type: bar, line, area, pie or scatter.",
            },
            "title": {"type": "string", "description": "Chart title."},
            "subtitle": {
                "type": "string",
                "description": "Optional subtitle, e.g. a unit note.",
            },
            "summary": {
                "type": "string",
                "description": (
                    "1-2 sentence key takeaway; shown where the chart "
                    "cannot render."
                ),
            },
            "labels": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Category labels shared by all series.",
            },
            "series": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "data": {
                            "type": "array",
                            "description": (
                                "Numbers; pie may use [{name, value}] "
                                "instead; scatter uses [[x, y]] pairs."
                            ),
                        },
                    },
                    "required": ["name", "data"],
                },
                "description": "One entry per data series.",
            },
            "x_label": {"type": "string", "description": "Optional x-axis name."},
            "y_label": {"type": "string", "description": "Optional y-axis name."},
            "stacked": {"type": "boolean", "description": "Stack bar/area series."},
            "horizontal": {"type": "boolean", "description": "Horizontal bars."},
            "donut": {"type": "boolean", "description": "Pie as a donut."},
        },
        "required": ["type", "title", "summary", "series"],
    },
    approval="read",
    execute=_render_chart,
)
