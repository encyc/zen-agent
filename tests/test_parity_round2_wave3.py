"""Round 2 Wave 3 parity tests: unified slash/skill/template/extension dispatch."""

from __future__ import annotations

from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock

from zenagent.app.commands.dispatch import resolve_slash_input
from zenagent.app.commands.types import CommandResult
from zenagent.skills import Skill
from zenagent.templates import PromptTemplate


@dataclass
class _FakeExtCmd:
    name: str
    description: str
    handler: object


def _make_fake_runtime(*, templates=(), extension_commands=None, skills=()):
    rt = MagicMock()
    rt.templates = list(templates)
    rt.extension_commands = dict(extension_commands or {})
    rt.skills = list(skills)
    rt.limits = MagicMock()
    rt.limits.max_body_bytes = 32768
    rt.agent = MagicMock()
    return rt


def _make_fake_commands(names=("help",)):
    reg = MagicMock()
    known = set(names)
    reg.get.side_effect = lambda n: MagicMock(name=n) if n in known else None
    reg.names.return_value = [MagicMock(name=n) for n in known]
    for m, n in zip(reg.names.return_value, known):
        m.name = n
    reg.dispatch = AsyncMock(
        side_effect=lambda n, arg: CommandResult(message=f"dispatched:{n}:{arg}")
    )
    return reg


async def test_resolve_slash_input_priority_and_mid_sentence_skill(tmp_path) -> None:
    skill_file = tmp_path / "SKILL.md"
    skill_file.write_text("---\nname: demo\ndescription: demo skill\n---\nDO DEMO", encoding="utf-8")
    skill = Skill(name="demo", description="demo skill", path=skill_file, body="DO DEMO")

    tpl = PromptTemplate(name="my-tpl", description="tpl", body="Review {{args}} now", path=tmp_path / "my-tpl.md")

    async def async_ext(agent, arg):
        return f"async-ext:{arg}"

    def sync_ext(agent, arg):
        return f"sync-ext:{arg}"

    rt = _make_fake_runtime(
        templates=[tpl],
        extension_commands={
            "my-ext": _FakeExtCmd("my-ext", "ext", async_ext),
            "sync-ext": _FakeExtCmd("sync-ext", "ext", sync_ext),
        },
        skills=[skill],
    )
    cmds = _make_fake_commands(("help", "blocked"))

    # 1. Mid-sentence /skill:demo expands BEFORE leading "/" check
    r1 = await resolve_slash_input("please /skill:demo run", runtime=rt, commands=cmds)
    assert r1.kind == "prompt"
    assert "DO DEMO" in r1.prompt_text

    # 2. Mid-sentence /help does NOT trigger command
    r2 = await resolve_slash_input("please /help", runtime=rt, commands=cmds)
    assert r2.kind == "none"

    # 3. Leading /blocked in blocked_names -> kind="blocked"
    r3 = await resolve_slash_input(
        "/blocked arg", runtime=rt, commands=cmds, blocked_names={"blocked"}
    )
    assert r3.kind == "blocked"
    assert r3.command_name == "blocked"

    # 4. Leading /help -> kind="command"
    r4 = await resolve_slash_input("/help topic", runtime=rt, commands=cmds)
    assert r4.kind == "command"
    assert r4.command_result is not None
    assert r4.command_result.message == "dispatched:help:topic"

    # 5. Leading /my-tpl arg -> kind="prompt"
    r5 = await resolve_slash_input("/my-tpl auth.py", runtime=rt, commands=cmds)
    assert r5.kind == "prompt"
    assert r5.prompt_text == "Review auth.py now" or "auth.py" in r5.prompt_text

    # 6. Leading /my-ext arg & /sync-ext arg -> kind="extension"
    r6 = await resolve_slash_input("/my-ext foo", runtime=rt, commands=cmds)
    assert r6.kind == "extension"
    assert r6.message == "async-ext:foo"

    r6s = await resolve_slash_input("/sync-ext bar", runtime=rt, commands=cmds)
    assert r6s.kind == "extension"
    assert r6s.message == "sync-ext:bar"

    # 7. prompt_only=True expands /skill: and templates, leaves builtin/extension as kind="none"
    r7_tpl = await resolve_slash_input(
        "/my-tpl foo", runtime=rt, commands=cmds, prompt_only=True
    )
    assert r7_tpl.kind == "prompt"
    assert r7_tpl.prompt_text == "Review foo now"

    r7_cmd = await resolve_slash_input(
        "/help", runtime=rt, commands=cmds, prompt_only=True
    )
    assert r7_cmd.kind == "none"

    r7_ext = await resolve_slash_input(
        "/my-ext foo", runtime=rt, commands=cmds, prompt_only=True
    )
    assert r7_ext.kind == "none"
