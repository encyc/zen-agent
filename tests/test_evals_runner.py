"""Eval reports: loading, writing, baseline comparison, and CLI delegation."""

import json

import pytest

from zenagent.evals_runner import (
    compare_reports,
    load_report,
    render_comparison,
    write_report,
)


def report(*entries: tuple[str, bool], **extra) -> dict:
    records = [{"id": case_id, "ok": ok} for case_id, ok in entries]
    return {
        "pass_rate": sum(ok for _, ok in entries) / len(entries) if entries else 0.0,
        "cost": 0.01,
        "records": records,
        **extra,
    }


def test_compare_reports_classifies_regressions_and_fixes():
    baseline = report(("a", True), ("b", False), ("c", True))
    current = report(("a", False), ("b", True), ("c", True), ("d", True))
    comparison = compare_reports(baseline, current)
    assert comparison["regressions"] == ["a"]
    assert comparison["fixes"] == ["b"]
    assert comparison["added"] == ["d"]
    assert comparison["removed"] == []
    text = render_comparison(comparison)
    assert "regressions: a" in text and "fixes: b" in text


def test_compare_reports_reports_removed_cases():
    comparison = compare_reports(report(("a", True), ("b", True)), report(("a", True)))
    assert comparison["removed"] == ["b"]


def test_compare_reports_with_no_changes():
    comparison = compare_reports(report(("a", True)), report(("a", True)))
    assert comparison["regressions"] == []
    assert "no status changes" in render_comparison(comparison)


def test_report_roundtrip(tmp_path):
    path = tmp_path / "reports" / "run.json"
    write_report(path, {"records": [{"id": "a", "ok": True}]})
    assert load_report(path)["records"][0]["id"] == "a"


def test_load_report_rejects_bad_files(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    with pytest.raises(ValueError, match="cannot read eval report"):
        load_report(bad)
    no_records = tmp_path / "empty.json"
    no_records.write_text(json.dumps({"pass_rate": 1.0}))
    with pytest.raises(ValueError, match="no records"):
        load_report(no_records)


def test_cli_evals_list_delegates(capsys):
    import zenagent.cli.main as cli_main

    assert cli_main.main(["evals", "--list"]) == 0
    out = capsys.readouterr().out
    assert "skill_use" in out and "mcp_tool" in out


def _load_eval_module(name: str = "zenagent_eval_script"):
    """Load scripts/eval.py with sys.modules populated before exec_module.

    Python 3.11-3.14 requires the module to exist in sys.modules while
    @dataclass processes string annotations from `from __future__ import
    annotations`.
    """
    import importlib.util
    import sys
    from pathlib import Path

    script = Path(__file__).resolve().parents[1] / "scripts" / "eval.py"
    spec = importlib.util.spec_from_file_location(name, script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(name, None)
        raise
    return module


def test_eval_runner_imports_the_canonical_attachment_helper():
    """`zen evals` imports read_image_argument inside run_case; the module move
    must be reflected there or every case crashes before running."""
    module = _load_eval_module("zenagent_eval_script")

    assert module.read_image_argument.__module__ == "zenagent.attachments"


def test_check_result_enforces_max_output_chars():
    """A crispness budget for real models: the final text, not just the tools."""
    from pathlib import Path

    module = _load_eval_module("zenagent_eval_script_budget")

    case = module.Case(id="c", prompt="p", expect={"max_output_chars": 10})
    result = module.RunResult(
        output="x" * 11,
        tools=[],
        calls=[],
        tool_results=[],
        tool_errors=[],
        termination="stop",
        error_message=None,
        cost=0.0,
        tokens_in=0,
        tokens_out=0,
        turns=1,
        duration_ms=1,
    )
    problems = module.check_result(case, result, Path("/tmp"))
    assert any("max_output_chars" in p for p in problems), problems


async def test_eval_run_case_uses_lean_prompt_and_enforces_max_turns(monkeypatch):
    """eval.py must run the real composed system prompt, lean tools, and max_turns."""
    from zenagent.agent import Agent as RealAgent
    from zenagent.events import AssistantEvent
    from zenagent.providers.catalog import CompatFlags, Cost, Model
    from zenagent.types import AssistantMessage, ToolCall, Usage

    module = _load_eval_module("zenagent_eval_script_run")

    captured: dict = {}

    async def looping_stream(model, messages, tools, options):
        msg = AssistantMessage(
            content=[ToolCall(id="c1", name="bash", arguments={"command": "echo hi"})],
            provider=model.provider,
            model=model.id,
            usage=Usage(),
            stop_reason="tool_use",
            timestamp=1,
        )
        yield AssistantEvent(type="done", partial=msg, reason="tool_use")

    def fake_agent(*args, **kwargs):
        captured["system_prompt"] = kwargs.get("system_prompt", "")
        captured["tools"] = kwargs.get("tools", [])
        kwargs["stream_fn"] = looping_stream
        return RealAgent(*args, **kwargs)

    monkeypatch.setattr(module, "Agent", fake_agent)

    model = Model(
        id="fake",
        provider="fake",
        api="openai-completions",
        base_url="http://localhost",
        context_window=128000,
        max_tokens=4096,
        reasoning=False,
        cost=Cost(),
        compat=CompatFlags(),
    )
    case = module.Case(
        id="loop_test",
        prompt="keep looping",
        options={"max_turns": 2, "thinking": "medium"},
        expect={"termination": "max_turns"},
    )
    results = await module.run_case(case, model, "k", repeats=1)
    result, problems = results[0]

    assert "Tool policy:" in captured["system_prompt"]
    assert "Be concise in your responses." in captured["system_prompt"]
    assert captured["tools"]
    assert all(len(t.description) <= 140 for t in captured["tools"])
    assert result.termination == "max_turns"
    assert problems == []
