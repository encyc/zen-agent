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


def test_eval_runner_imports_the_canonical_attachment_helper():
    """`zen evals` imports read_image_argument inside run_case; the module move
    must be reflected there or every case crashes before running."""
    import importlib.util
    from pathlib import Path

    script = Path(__file__).resolve().parents[1] / "scripts" / "eval.py"
    spec = importlib.util.spec_from_file_location("zenagent_eval_script", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.read_image_argument.__module__ == "zenagent.attachments"


def test_check_result_enforces_max_output_chars():
    """A crispness budget for real models: the final text, not just the tools."""
    import importlib.util
    from pathlib import Path

    script = Path(__file__).resolve().parents[1] / "scripts" / "eval.py"
    spec = importlib.util.spec_from_file_location("zenagent_eval_script_budget", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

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
