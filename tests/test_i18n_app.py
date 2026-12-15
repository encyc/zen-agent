"""Shared app-layer chrome: slash args, mode summary and command descriptions."""

import pytest

from zenagent import i18n


@pytest.fixture(autouse=True)
def _restore_english():
    yield
    i18n.set_locale("en")


def test_slash_argument_descriptions_follow_the_locale():
    from zenagent.app.commands.slash_args import argument_values

    assert ("plan", "read-only planning; proposes a plan") in argument_values("/mode")
    i18n.set_locale("zh")
    assert ("plan", "只读规划，给出计划") in argument_values("/mode")
    assert ("light", "harbor 亮色") in argument_values("/theme")


def test_describe_modes_is_localized():
    from zenagent.app.modes import describe_modes

    assert describe_modes().startswith("modes: plan =")
    i18n.set_locale("zh")
    assert describe_modes().startswith("模式：plan =")


def test_language_command_message_is_localized():
    from zenagent.app.commands import registry as commands

    i18n.set_locale("zh")
    try:
        assert commands.t("cmdmsg.lang_unknown", requested="x", choices="auto|en|zh") == (
            "未知语言：x（可选 auto|en|zh）"
        )
    finally:
        i18n.set_locale("en")


async def test_command_descriptions_and_notices_are_chinese(fake_runtime, monkeypatch):
    from zenagent.cli.tui.app import ZenAgentApp
    from zenagent.cli.tui.widgets.rows import NoticeRow
    from zenagent.cli.tui.widgets.transcript import TranscriptView

    monkeypatch.setattr("zenagent.settings.get_pref", lambda name, default=None: None)
    app = ZenAgentApp(fake_runtime, language="zh")
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.commands.get("help").description == "列出全部命令"
        assert app.commands.get("theme").description == "设置配色主题：auto|dark|light"
        await app._dispatch_command("images", "clear")
        await pilot.pause()
        transcript = app.query_one(TranscriptView)
        notices = [row.plain for row in transcript.query(NoticeRow)]
        assert any("已清空附加图片" in line for line in notices)


def test_misc_messages_are_localized():
    i18n.set_locale("zh")
    try:
        assert i18n.t("type.command") == "命令"
        assert i18n.t("mode.unknown", mode="x") == "未知模式：x（可选 plan|ask|auto）"
        assert "未知 skill" in i18n.t("skill.unknown", name="nope", available="(none)")
        assert i18n.t("notice.compacted", tokens=1200) == (
            "已压缩 · 1,200 prompt token → 摘要"
        )
    finally:
        i18n.set_locale("en")


def test_unknown_skill_error_is_chinese():
    from zenagent.app.commands.skill import build_skill_submission

    i18n.set_locale("zh")
    try:
        resolution = build_skill_submission("/skill:nope", [])
        assert resolution is not None and resolution.error is not None
        assert "未知 skill：nope" in resolution.error
    finally:
        i18n.set_locale("en")


async def test_command_hints_prefix_is_chinese(fake_runtime, monkeypatch):
    from zenagent.cli.tui.app import ZenAgentApp

    monkeypatch.setattr("zenagent.settings.get_pref", lambda name, default=None: None)
    app = ZenAgentApp(fake_runtime, language="zh")
    async with app.run_test() as pilot:
        await pilot.pause()
        matches = app._command_matches("/he")
        assert matches and matches[0][1].startswith("命令 · ")


def test_repl_command_table_follows_locale():
    from types import SimpleNamespace
    from typing import cast

    from zenagent.app.commands.registry import AppServices, build_default_commands
    from zenagent.cli.completion import help_text, slash_commands

    registry = build_default_commands(cast(AppServices, SimpleNamespace()))
    i18n.set_locale("zh")
    try:
        table = slash_commands(registry)
        assert table["/help"] == "列出全部命令"
        assert table["/lang"] == "设置界面语言：auto|en|zh"
        assert "命令：" in help_text(registry)
        assert "agent 运行期间" in help_text(registry)
    finally:
        i18n.set_locale("en")


async def test_repl_slash_lang_switches_locale(services):
    from zenagent.app.commands.registry import CommandResult
    from zenagent.cli.repl import render_command_result

    calls: list[str] = []

    def fake_set_language(spec: str) -> None:
        i18n.set_locale(spec)
        calls.append(spec)

    render_command_result(
        CommandResult(language="zh"),
        name="lang",
        services=services,
        print_fn=lambda *a, **k: None,
        keybindings={},
        set_theme=lambda spec: None,
        set_language=fake_set_language,
    )
    assert i18n.active_locale() == "zh"
    assert calls == ["zh"]
