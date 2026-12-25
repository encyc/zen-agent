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


async def test_rpc_prompt_command_and_commands_unified_dispatch(tmp_path) -> None:
    from conftest import text_stream

    from zenagent.app.runtime.bootstrap import prepare
    from zenagent.app.runtime.core import RuntimeOptions
    from zenagent.cli.rpc.server import RpcServer
    from zenagent.extensions import ExtensionCommand

    skill_dir = tmp_path / ".zenagent" / "skills" / "demo-rpc"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: demo-rpc\ndescription: rpc skill\n---\nRPC SKILL BODY",
        encoding="utf-8",
    )
    tpl_dir = tmp_path / ".zenagent" / "commands"
    tpl_dir.mkdir(parents=True)
    (tpl_dir / "tpl-rpc.md").write_text("Check {{args}}", encoding="utf-8")

    prepared = await prepare(
        RuntimeOptions(root=str(tmp_path), mcp_servers=False, api_key="test-key"),
        stream_fn=text_stream("ok"),
        assume_yes=True,
    )
    try:
        prepared.runtime.extension_commands["ext-rpc"] = ExtensionCommand(
            name="ext-rpc",
            description="ext rpc",
            handler=lambda agent, arg: f"ext-ok:{arg}",
        )
        import json

        sent: list[dict] = []
        server = RpcServer(
            prepared.runtime.agent,
            write_line=lambda line: sent.append(json.loads(line)),
            runtime=prepared.runtime,
            chat=prepared.chat,
            models=prepared.services.models,
            sessions=prepared.services.sessions,
            commands=prepared.commands,
        )

        # 1. commands op includes builtin + template + extension with source
        await server._handle_line(json.dumps({"type": "commands", "id": "c1"}))
        cmds_frame = next(f for f in sent if f.get("id") == "c1")
        by_name = {c["name"]: c for c in cmds_frame["commands"]}
        assert by_name["help"]["source"] == "builtin"
        assert by_name["tpl-rpc"]["source"] == "template"
        assert by_name["ext-rpc"]["source"] == "extension"

        # 2. command op executes extension command
        await server._handle_line(
            json.dumps({"type": "command", "id": "c2", "name": "ext-rpc", "argument": "x"})
        )
        ext_frame = next(f for f in sent if f.get("id") == "c2")
        assert ext_frame["ok"] is True
        assert ext_frame["message"] == "ext-ok:x"

        # 3. command op submits template
        await server._handle_line(
            json.dumps({"type": "command", "id": "c3", "name": "tpl-rpc", "argument": "main.py"})
        )
        tpl_frame = next(f for f in sent if f.get("id") == "c3")
        assert tpl_frame["ok"] is True
        assert tpl_frame["submitted"] is True
        await prepared.chat.wait_for_idle()

        # 4. command op unknown command returns error frame with code
        await server._handle_line(
            json.dumps({"type": "command", "id": "c4", "name": "no-such-cmd"})
        )
        err_frame = next(f for f in sent if f.get("id") == "c4")
        assert err_frame["type"] == "error"
        assert err_frame["code"] == "command_failed"

        # 5. prompt op expands /tpl-rpc and mid-sentence /skill:demo-rpc, leaves /help alone
        await server._handle_line(
            json.dumps({"type": "prompt", "id": "p1", "text": "please /skill:demo-rpc inspect"})
        )
        if server._task is not None:
            await server._task
        p1_frame = next(f for f in sent if f.get("id") == "p1")
        assert p1_frame["ok"] is True
        from zenagent.types import UserMessage

        user_texts = [
            m.content
            for m in prepared.runtime.agent.messages
            if isinstance(m, UserMessage)
        ]
        assert "RPC SKILL BODY" in "\n".join(str(t) for t in user_texts)

        # 6. command op empty template returns error instead of fake submitted=True
        (tpl_dir / "empty-tpl.md").write_text("   \n", encoding="utf-8")
        prepared.runtime.reload_templates() if hasattr(prepared.runtime, "reload_templates") else prepared.runtime.templates.append(
            PromptTemplate(name="empty-tpl", description="empty", body="   ", path=tpl_dir / "empty-tpl.md")
        )
        await server._handle_line(
            json.dumps({"type": "command", "id": "c5", "name": "empty-tpl"})
        )
        empty_frame = next(f for f in sent if f.get("id") == "c5")
        assert empty_frame["type"] == "error"
        assert empty_frame["code"] == "command_failed"

        # 7. command op /skill:demo-rpc returns submitted=True via unified dispatch
        await server._handle_line(
            json.dumps({"type": "command", "id": "c6", "name": "skill:demo-rpc", "argument": "go"})
        )
        skill_frame = next(f for f in sent if f.get("id") == "c6")
        assert skill_frame["ok"] is True
        assert skill_frame["submitted"] is True
        await prepared.chat.wait_for_idle()
    finally:
        await prepared.runtime.close()


async def test_repl_local_slash_commands_not_bypassed(tmp_path) -> None:
    from conftest import text_stream

    from zenagent.app.runtime.bootstrap import prepare
    from zenagent.app.runtime.core import RuntimeOptions
    from zenagent.cli.interaction import split_input
    from zenagent.cli.repl import _resolve_repl_turn

    prepared = await prepare(
        RuntimeOptions(root=str(tmp_path), mcp_servers=False, api_key="test-key"),
        stream_fn=text_stream("ok"),
        assume_yes=True,
    )
    try:
        printed: list[str] = []

        async def noop_dispatch(name: str, arg: str):
            return None

        for line in ("/followup next step", "/queue"):
            cmd, arg = split_input(line)
            action, _ = await _resolve_repl_turn(
                line,
                cmd,
                arg,
                runtime=prepared.runtime,
                commands=prepared.commands,
                services=prepared.services,
                chat=prepared.chat,
                dispatch_slash=noop_dispatch,
                print_fn=printed.append,
                print_help=lambda: None,
                active_keybindings={},
                set_theme=lambda _: None,
                set_language=lambda _: None,
                printer=MagicMock(),
                refresh_lists=lambda: None,
            )
            assert action == "continue"
        assert not any("unknown" in p.lower() for p in printed)
    finally:
        await prepared.runtime.close()


async def test_extension_error_prefix_and_tui_leading_space_slash(tmp_path) -> None:
    from conftest import text_stream

    from zenagent.app.runtime.bootstrap import prepare
    from zenagent.app.runtime.core import RuntimeOptions
    from zenagent.cli.acp.commands import handle_slash_prompt
    from zenagent.cli.acp.session import AcpSession
    from zenagent.cli.interaction import split_input
    from zenagent.cli.repl import _resolve_repl_turn
    from zenagent.cli.tui.app_parts.drafts import _submit_tui_input
    from zenagent.extensions import ExtensionCommand

    def boom(_agent, _arg):
        raise RuntimeError("boom!")

    prepared = await prepare(
        RuntimeOptions(root=str(tmp_path), mcp_servers=False, api_key="test-key"),
        stream_fn=text_stream("ok"),
        assume_yes=True,
        background_wakeup=False,
    )
    try:
        prepared.runtime.extension_commands["fail-ext"] = ExtensionCommand(
            name="fail-ext", description="fail", handler=boom
        )

        # 1. REPL prefixes failing extension command with /fail-ext:
        printed: list[str] = []
        cmd, arg = split_input("/fail-ext")
        await _resolve_repl_turn(
            "/fail-ext",
            cmd,
            arg,
            runtime=prepared.runtime,
            commands=prepared.commands,
            services=prepared.services,
            chat=prepared.chat,
            dispatch_slash=lambda *a: None,
            print_fn=printed.append,
            print_help=lambda: None,
            active_keybindings={},
            set_theme=lambda _: None,
            set_language=lambda _: None,
            printer=MagicMock(),
            refresh_lists=lambda: None,
        )
        assert any(p.startswith("/fail-ext:") for p in printed)

        # 2. ACP prefixes failing extension command with /fail-ext:
        class _Conn:
            def __init__(self) -> None:
                self.frames: list[dict] = []

            def notify(self, method: str, params: dict) -> None:
                self.frames.append({"method": method, "params": params})

        conn = _Conn()
        session = AcpSession("s-err", str(tmp_path), prepared, conn)
        await handle_slash_prompt(session, "/fail-ext")
        acp_text = "".join(
            f["params"]["update"]["content"]["text"]
            for f in conn.frames
            if f.get("method") == "session/update"
            and f["params"]["update"].get("sessionUpdate") == "agent_message_chunk"
        )
        assert acp_text.startswith("/fail-ext:")

        # 3. TUI leading-whitespace unknown slash " /unknown" shows notice, does not submit
        notices: list[str] = []
        fake_log = MagicMock()
        fake_log.append_notice.side_effect = notices.append
        fake_app = MagicMock()
        fake_app.runtime = prepared.runtime
        fake_app.commands = prepared.commands
        fake_app.query.return_value = [fake_log]
        fake_app.chat.submit = AsyncMock()
        await _submit_tui_input(fake_app, " /unknown")
        fake_app.chat.submit.assert_not_awaited()
        assert len(notices) == 1
    finally:
        await prepared.runtime.close()


async def test_acp_unified_dispatch_supports_templates_extensions_and_mid_sentence_skill(
    tmp_path,
) -> None:
    from conftest import text_stream

    from zenagent.app.runtime.bootstrap import prepare
    from zenagent.app.runtime.core import RuntimeOptions
    from zenagent.cli.acp.commands import available_commands, handle_slash_prompt
    from zenagent.cli.acp.session import AcpSession
    from zenagent.extensions import ExtensionCommand

    skill_dir = tmp_path / ".zenagent" / "skills" / "demo-acp"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: demo-acp\ndescription: acp skill\n---\nACP SKILL BODY",
        encoding="utf-8",
    )
    tpl_dir = tmp_path / ".zenagent" / "commands"
    tpl_dir.mkdir(parents=True)
    (tpl_dir / "tpl-acp.md").write_text("Audit {{args}}", encoding="utf-8")

    class _Conn:
        def __init__(self) -> None:
            self.frames: list[dict] = []

        def notify(self, method: str, params: dict) -> None:
            self.frames.append({"method": method, "params": params})

        async def request(self, method: str, params: dict, **kwargs) -> dict:
            return {"outcome": {"outcome": "selected", "optionId": "allow_once"}}

        @property
        def text(self) -> str:
            return "".join(
                f["params"]["update"]["content"]["text"]
                for f in self.frames
                if f.get("method") == "session/update"
                and f["params"]["update"].get("sessionUpdate") == "agent_message_chunk"
            )

    prepared = await prepare(
        RuntimeOptions(root=str(tmp_path), mcp_servers=False, api_key="test-key"),
        stream_fn=text_stream("ok"),
        assume_yes=True,
        background_wakeup=False,
    )
    try:
        prepared.runtime.extension_commands["ext-acp"] = ExtensionCommand(
            name="ext-acp",
            description="ext acp",
            handler=lambda agent, arg: f"acp-ext:{arg}",
        )
        names = {c["name"] for c in available_commands(prepared)}
        assert "tpl-acp" in names
        assert "ext-acp" in names
        assert "swarm" not in names

        conn = _Conn()
        session = AcpSession("s-acp", str(tmp_path), prepared, conn)

        o1 = await handle_slash_prompt(session, "please /skill:demo-acp check")
        assert o1.handled is False
        assert "ACP SKILL BODY" in o1.prompt_text

        o2 = await handle_slash_prompt(session, "/tpl-acp foo.py")
        assert o2.handled is False
        assert "foo.py" in o2.prompt_text

        o3 = await handle_slash_prompt(session, "/ext-acp bar")
        assert o3.handled is True
        assert o3.response == {"stopReason": "end_turn"}
        assert "acp-ext:bar" in conn.text
    finally:
        await prepared.runtime.close()
