"""Tests for the memory usage sidecar and its importance score."""

from zenagent.app.sessions.memory_usage import (
    MemoryUsageObserver,
    importance,
    load_usage,
    memory_usage_path,
)
from zenagent.events import AgentEvent


class _Result:
    def __init__(self, details):
        self.details = details
        self.is_error = False


def _event(tool, args, details):
    return AgentEvent(
        type="tool_execution_end", tool_name=tool, args=args, result=_Result(details)
    )


def test_observer_records_reads_search_hits_and_writes(tmp_path):
    path = memory_usage_path(tmp_path)
    assert path.name == "memory-usage.jsonl"
    # Machine-local state: never inside the project's own memory library.
    assert ".zenagent/memory" not in str(path)
    assert path.parent.name != "memory"
    obs = MemoryUsageObserver(path, session=lambda: "sess-1")
    obs(_event("memory", {"action": "read", "id": "abcd"}, {"action": "read", "count": 1}))
    obs(
        _event(
            "memory",
            {"action": "search", "query": "x"},
            {"action": "search", "count": 1, "ids": ["abcd"]},
        )
    )
    obs(
        _event(
            "memory_write",
            {"action": "update", "id": "abcd"},
            {"action": "update", "id": "abcd"},
        )
    )

    usage = load_usage(path)
    assert usage["abcd"]["reads"] == 1
    assert usage["abcd"]["writes"] == 1
    assert usage["abcd"]["search_hits"] == 1
    assert usage["abcd"]["last_hit"] is not None


def test_observer_ignores_errors_and_other_tools(tmp_path):
    path = memory_usage_path(tmp_path)
    obs = MemoryUsageObserver(path)
    obs(_event("bash", {"command": "ls"}, {}))
    broken = _event("memory", {"action": "read", "id": "abcd"}, {})
    broken.is_error = True
    obs(broken)
    assert load_usage(path) == {}


def test_load_usage_tolerates_torn_and_wrong_shaped_lines(tmp_path):
    path = memory_usage_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '{"ts": "2026-12-23T01:00:00", "op": "read", "id": "abcd", "session": null}\n'
        '{"ts": "2026-12, torn\n'
        '{"ts": 1, "op": "weird", "id": null}\n',
        encoding="utf-8",
    )
    usage = load_usage(path)
    assert usage["abcd"]["reads"] == 1
    assert load_usage(path / "missing.jsonl") == {}
    assert load_usage(None) == {}


def test_importance_prefers_read_and_hit_over_age():
    fresh_hit = importance(
        {"reads": 5, "search_hits": 2, "writes": 1, "last_hit": "2026-12-23T00:00:00"},
        now_ts=1_800_000_000,
    )
    never = importance({"reads": 0, "search_hits": 0, "writes": 0, "last_hit": None})
    assert fresh_hit > never
    assert importance(None) == 0.0
