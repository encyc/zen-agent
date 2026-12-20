"""Tests for zenagent.bot.importer (skill scanner and LLM-assisted team importer)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from zenagent.bot import importer
from zenagent.bot.importer import (
    BotDraft,
    ImportScanResult,
    apply_bot_drafts,
    build_fallback_drafts,
    discover_directory_skills,
    scan_directory_for_bots,
)
from zenagent.bot.spec import _ID_RE, load_bot_spec


def _write_skill(base: Path, rel_dir: str, content: str) -> Path:
    skill_dir = base / rel_dir
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text(content, encoding="utf-8")
    return skill_file


def test_discover_directory_skills_scans_supported_roots(tmp_path: Path) -> None:
    s1 = _write_skill(
        tmp_path,
        "skill/risk-monitor",
        "---\nname: risk-monitor\ndescription: Monitor daily risk metrics.\n---\n# Body\n",
    )
    s2 = _write_skill(
        tmp_path,
        "skills/zhizu-data-dictionary",
        "---\nname: zhizu-data-dictionary\ndescription: >-\n  Shared schema and\n  metric definitions.\n---\n# Schema\n",
    )
    s3 = _write_skill(
        tmp_path,
        ".agents/skills/sql-helper",
        "---\nname: sql-helper\ndescription: Build Metabase SQL queries.\n---\n",
    )
    s4 = _write_skill(
        tmp_path,
        ".zenagent/skills/no-frontmatter",
        "# No Frontmatter Skill\n\nFallback description from body line.\n",
    )
    # Ignored file outside supported patterns
    _write_skill(tmp_path, "other/ignored-skill", "---\nname: ignored\n---\n")

    found = discover_directory_skills(tmp_path)
    by_name = {s.name: s for s in found}

    assert set(by_name) == {
        "risk-monitor",
        "zhizu-data-dictionary",
        "sql-helper",
        "no-frontmatter",
    }
    assert by_name["risk-monitor"].description == "Monitor daily risk metrics."
    assert by_name["risk-monitor"].file_path == str(s1.resolve())
    assert by_name["risk-monitor"].skill_dir == str(s1.parent.resolve())

    assert by_name["zhizu-data-dictionary"].description == "Shared schema and metric definitions."
    assert by_name["zhizu-data-dictionary"].file_path == str(s2.resolve())

    assert by_name["sql-helper"].file_path == str(s3.resolve())

    assert by_name["no-frontmatter"].file_path == str(s4.resolve())
    assert "Fallback description" in by_name["no-frontmatter"].description


def test_discover_directory_skills_missing_dir(tmp_path: Path) -> None:
    assert discover_directory_skills(tmp_path / "does-not-exist") == []


def test_build_fallback_drafts_is_one_to_one(tmp_path: Path) -> None:
    s1 = _write_skill(
        tmp_path,
        "skills/alpha",
        "---\nname: alpha\ndescription: Alpha helper\n---\n",
    )
    s2 = _write_skill(
        tmp_path,
        "skill/beta",
        "---\nname: beta\ndescription: Beta helper\n---\n",
    )
    skills = discover_directory_skills(tmp_path)
    drafts = build_fallback_drafts(tmp_path, skills)

    assert len(drafts) == 2
    assert {d.id for d in drafts} == {"alpha", "beta"}
    by_id = {d.id: d for d in drafts}
    assert by_id["alpha"].skills_allow == ("alpha",)
    assert by_id["alpha"].extra_skill_dirs == (str(s1.parent.parent.resolve()),)
    assert by_id["beta"].skills_allow == ("beta",)
    assert by_id["beta"].extra_skill_dirs == (str(s2.parent.parent.resolve()),)
    assert all(d.workspace_root == str(tmp_path.resolve()) for d in drafts)
    assert all(d.read_only is True for d in drafts)


def test_scan_directory_for_bots_llm_grouping_and_shared_skills(tmp_path: Path) -> None:
    _write_skill(
        tmp_path,
        "skills/risk-monitor",
        "---\nname: risk-monitor\ndescription: Daily risk metrics\n---\n",
    )
    _write_skill(
        tmp_path,
        "skills/strategy-evaluation",
        "---\nname: strategy-evaluation\ndescription: Strategy funnel analysis\n---\n",
    )
    _write_skill(
        tmp_path,
        "skills/zhizu-data-dictionary",
        "---\nname: zhizu-data-dictionary\ndescription: Shared data dictionary reference\n---\n",
    )

    seen_prompts: list[str] = []

    async def fake_completer(prompt: str) -> str:
        seen_prompts.append(prompt)
        payload = {
            "shared_skills": ["zhizu-data-dictionary"],
            "bots": [
                {
                    "id": "risk-analyst",
                    "name": "Risk Analyst",
                    "description": "Monitors risk and evaluates strategies.",
                    "system_prompt": "You are a risk analyst bot.",
                    "skills": ["risk-monitor", "strategy-evaluation"],
                    "read_only": True,
                }
            ],
        }
        return f"```json\n{json.dumps(payload)}\n```"

    result = asyncio.run(
        scan_directory_for_bots(tmp_path, use_llm=True, llm_completer=fake_completer)
    )

    assert isinstance(result, ImportScanResult)
    assert result.mode == "llm"
    assert result.warning is None
    assert result.shared_skills == ["zhizu-data-dictionary"]
    assert len(result.drafts) == 1
    draft = result.drafts[0]
    assert draft.id == "risk-analyst"
    assert draft.name == "Risk Analyst"
    assert "risk-monitor" in draft.skills_allow
    assert "strategy-evaluation" in draft.skills_allow
    assert "zhizu-data-dictionary" in draft.skills_allow
    assert str((tmp_path / "skills").resolve()) in draft.extra_skill_dirs
    assert seen_prompts and "zhizu-data-dictionary" in seen_prompts[0]


def test_scan_directory_for_bots_falls_back_on_error(tmp_path: Path) -> None:
    _write_skill(tmp_path, "skills/one", "---\nname: one\ndescription: Skill one\n---\n")

    async def failing_completer(prompt: str) -> str:
        raise RuntimeError("upstream boom")

    result = asyncio.run(
        scan_directory_for_bots(tmp_path, use_llm=True, llm_completer=failing_completer)
    )

    assert result.mode == "fallback"
    assert result.warning
    assert "upstream boom" in result.warning
    assert len(result.drafts) == 1
    assert result.drafts[0].id == "one"


def test_scan_directory_for_bots_falls_back_on_malformed_json(tmp_path: Path) -> None:
    _write_skill(tmp_path, "skills/one", "---\nname: one\ndescription: Skill one\n---\n")

    async def bad_json_completer(prompt: str) -> str:
        return "not json at all {broken"

    result = asyncio.run(
        scan_directory_for_bots(tmp_path, use_llm=True, llm_completer=bad_json_completer)
    )

    assert result.mode == "fallback"
    assert result.warning
    assert len(result.drafts) == 1


def test_scan_directory_for_bots_falls_back_on_timeout(tmp_path: Path) -> None:
    _write_skill(tmp_path, "skills/one", "---\nname: one\ndescription: Skill one\n---\n")

    async def slow_completer(prompt: str) -> str:
        await asyncio.sleep(5.0)
        return "{}"

    result = asyncio.run(
        scan_directory_for_bots(
            tmp_path,
            use_llm=True,
            llm_completer=slow_completer,
            timeout_sec=0.05,
        )
    )

    assert result.mode == "fallback"
    assert result.warning
    assert "timed out" in result.warning.lower()
    assert len(result.drafts) == 1


def test_scan_directory_for_bots_use_llm_false_skips_completer(tmp_path: Path) -> None:
    _write_skill(tmp_path, "skills/one", "---\nname: one\ndescription: Skill one\n---\n")
    called = False

    async def should_not_run(prompt: str) -> str:
        nonlocal called
        called = True
        return "{}"

    result = asyncio.run(
        scan_directory_for_bots(tmp_path, use_llm=False, llm_completer=should_not_run)
    )

    assert called is False
    assert result.mode == "fallback"
    assert len(result.drafts) == 1


def test_scan_directory_for_bots_default_completer_without_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_skill(tmp_path, "skills/one", "---\nname: one\ndescription: Skill one\n---\n")
    monkeypatch.setattr(importer, "_resolve_default_model_and_key", lambda: None)

    result = asyncio.run(scan_directory_for_bots(tmp_path, use_llm=True))

    assert result.mode == "fallback"
    assert result.warning
    assert len(result.drafts) == 1


def test_apply_bot_drafts_writes_valid_specs_and_sanitizes_ids(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    skills_dir = project_dir / "skills"
    skills_dir.mkdir(parents=True)
    target_dir = tmp_path / "bots"

    drafts = [
        BotDraft(
            id="风控助手 / Bot 1!!",
            name="风控助手",
            description="Risk monitoring assistant",
            system_prompt="You monitor risk.",
            skills_allow=("risk-monitor", "zhizu-data-dictionary"),
            extra_skill_dirs=(str(skills_dir.resolve()),),
            workspace_root=str(project_dir.resolve()),
            read_only=True,
        ),
        BotDraft(
            id="risk bot",
            name="Risk Bot A",
            description="First risk bot",
            system_prompt="First",
            skills_allow=("alpha",),
            extra_skill_dirs=(str(skills_dir.resolve()),),
            workspace_root=str(project_dir.resolve()),
            read_only=False,
        ),
        BotDraft(
            id="risk bot",
            name="Risk Bot B",
            description="Second risk bot",
            system_prompt="Second",
            skills_allow=("beta",),
            extra_skill_dirs=(str(skills_dir.resolve()),),
            workspace_root=str(project_dir.resolve()),
            read_only=True,
        ),
    ]

    paths = apply_bot_drafts(drafts, target_dir, model="openai/gpt-4.1-mini")
    assert len(paths) == 3

    loaded = [load_bot_spec(p) for p in paths]
    ids = [spec.metadata.id for spec in loaded]
    assert len(set(ids)) == 3
    for bot_id in ids:
        assert _ID_RE.match(bot_id), f"invalid sanitized id: {bot_id!r}"

    first = loaded[0]
    assert first.metadata.name == "风控助手"
    assert first.metadata.description == "Risk monitoring assistant"
    assert first.metadata.enabled is True
    assert first.runtime.model == "openai/gpt-4.1-mini"
    assert first.runtime.system_prompt == "You monitor risk."
    assert first.capabilities.skills.enabled is True
    assert first.capabilities.skills.allow == ("risk-monitor", "zhizu-data-dictionary")
    assert first.capabilities.skills.extra_dirs == (str(skills_dir.resolve()),)
    assert first.capabilities.tools_allow is not None
    assert "delegate_to_bot" in first.capabilities.tools_allow
    assert first.capabilities.read_only is True
    assert first.workspace.root == str(project_dir.resolve())

    second = loaded[1]
    assert second.capabilities.read_only is False
    assert second.capabilities.tools_allow is not None
    assert "delegate_to_bot" in second.capabilities.tools_allow


def test_default_llm_completer_returns_text_on_done(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from zenagent.events import AssistantEvent
    from zenagent.types import AssistantMessage, TextContent, Usage

    fake_model = SimpleNamespace(provider="mock", id="mock-model", api="mock-api")

    async def fake_stream(model, messages, tools, options):
        msg = AssistantMessage(
            content=[TextContent(text='{"bots": '), TextContent(text="[]}")],
            provider="mock",
            model="mock-model",
            usage=Usage(),
            stop_reason="stop",
            timestamp=0,
        )
        yield AssistantEvent(type="done", partial=msg, reason="stop")

    monkeypatch.setattr(importer, "stream_fn_for", lambda model: fake_stream)
    out = asyncio.run(
        importer._default_llm_completer("prompt", resolved=(fake_model, "sk-test"))
    )
    assert out == '{"bots": []}'


def test_default_llm_completer_raises_on_stream_error_and_preserves_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from zenagent.events import AssistantEvent
    from zenagent.types import AssistantMessage, Usage

    _write_skill(tmp_path, "skills/one", "---\nname: one\ndescription: Skill one\n---\n")
    fake_model = SimpleNamespace(provider="mock", id="mock-model", api="mock-api")
    resolve_calls = 0

    def fake_resolve():
        nonlocal resolve_calls
        resolve_calls += 1
        return (fake_model, "sk-test")

    async def fake_error_stream(model, messages, tools, options):
        msg = AssistantMessage(
            content=[],
            provider="mock",
            model="mock-model",
            usage=Usage(),
            stop_reason="error",
            timestamp=0,
            error_message="HTTP 401 unauthorized",
        )
        yield AssistantEvent(type="error", partial=msg, reason="error")

    monkeypatch.setattr(importer, "_resolve_default_model_and_key", fake_resolve)
    monkeypatch.setattr(importer, "stream_fn_for", lambda model: fake_error_stream)

    with pytest.raises(RuntimeError, match="HTTP 401 unauthorized"):
        asyncio.run(
            importer._default_llm_completer("prompt", resolved=(fake_model, "sk-test"))
        )

    result = asyncio.run(scan_directory_for_bots(tmp_path, use_llm=True))
    assert result.mode == "fallback"
    assert result.warning is not None
    assert "HTTP 401 unauthorized" in result.warning
    assert "invalid JSON" not in result.warning
    assert resolve_calls == 1


def test_resolve_default_model_and_key_allows_empty_string_for_keyless_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from zenagent import config as zen_config
    from zenagent.app import support as app_support
    from zenagent.providers import catalog as zen_catalog

    fake_model = SimpleNamespace(provider="ollama", id="llama3", api="openai-completions")
    monkeypatch.setattr(zen_config, "load_user_config", lambda: SimpleNamespace(default_model=None))
    monkeypatch.setattr(zen_catalog, "load_catalog", lambda: {"ollama": SimpleNamespace()})
    monkeypatch.setattr(zen_config, "apply_user_config", lambda cat, cfg, warnings: cat)
    monkeypatch.setattr(app_support, "resolve_model", lambda cat, model_id: fake_model)
    monkeypatch.setattr(app_support, "api_key_for", lambda cat, model: "")

    resolved = importer._resolve_default_model_and_key()
    assert resolved == (fake_model, "")

