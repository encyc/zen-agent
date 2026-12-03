"""Extensions: loading, isolation, commands, hooks, and CLI wiring."""

import asyncio

from zenagent.cli.repl import repl
from zenagent.extensions import load_extensions

GOOD = '''
from zenagent.agent.loop import AgentTool, ToolResultAgent
from zenagent.types import TextContent


async def echo(call_id, args, abort, on_update=None):
    return ToolResultAgent(content=[TextContent(text=f"ext:{args.get('text', '')}")])


async def hello(agent, argument):
    return f"hello {argument}"


def register(api):
    api.register_tool(AgentTool(
        name="ext_echo",
        description="echo from an extension",
        parameters={"type": "object", "properties": {"text": {"type": "string"}}},
        execute=echo,
    ))
    api.register_command("hello", "greet someone", hello)
    api.add_system_prompt("EXTENSION PROMPT")
    api.on("agent_end", lambda event: None)
'''


def write(tmp_path, name: str, source: str):
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    return path


def test_loads_tools_commands_prompt_and_hooks(tmp_path):
    loaded = load_extensions([write(tmp_path, "good.py", GOOD)])
    assert loaded.warnings == []
    assert [tool.name for tool in loaded.tools] == ["ext_echo"]
    assert "hello" in loaded.commands
    assert "EXTENSION PROMPT" in loaded.prompt_text
    assert "agent_end" in loaded.hooks


def test_registered_tool_executes(tmp_path):
    loaded = load_extensions([write(tmp_path, "good.py", GOOD)])
    tool = loaded.tools[0]
    result = asyncio.run(tool.execute("c1", {"text": "hi"}, None))
    assert result.content[0].text == "ext:hi"


def test_broken_extensions_are_skipped_with_warnings(tmp_path):
    broken_syntax = write(tmp_path, "syntax.py", "def register(api)\n")
    raises = write(
        tmp_path,
        "raises.py",
        "def register(api):\n    raise RuntimeError('boom')\n",
    )
    no_register = write(tmp_path, "noreg.py", "VALUE = 1\n")
    good = write(tmp_path, "good.py", GOOD)

    loaded = load_extensions([broken_syntax, raises, no_register, good])
    assert len(loaded.warnings) == 3
    assert any("SyntaxError" in warning for warning in loaded.warnings)
    assert any("boom" in warning for warning in loaded.warnings)
    assert any("register" in warning for warning in loaded.warnings)
    assert [tool.name for tool in loaded.tools] == ["ext_echo"]  # good still loaded


def test_duplicate_command_keeps_the_first(tmp_path):
    first = write(tmp_path, "a.py", GOOD)
    second = write(
        tmp_path,
        "b.py",
        "def register(api):\n    api.register_command('hello', 'second', lambda a, b: 'x')\n",
    )
    loaded = load_extensions([first, second])
    assert loaded.commands["hello"].description == "greet someone"
    assert any("already registered" in warning for warning in loaded.warnings)


def test_missing_extension_file_warns(tmp_path):
    loaded = load_extensions([tmp_path / "nope.py"])
    assert loaded.warnings and "not found" in loaded.warnings[0]


async def test_extension_command_runs_via_repl(tmp_path, monkeypatch):
    import zenagent.agent.session as session_module
    from zenagent.config import UserConfig

    monkeypatch.setattr(
        "zenagent.app.bootstrap.load_user_config", lambda *a, **k: UserConfig()
    )
    monkeypatch.setattr(
        "zenagent.app.bootstrap.load_user_config",
        lambda *args, **kwargs: UserConfig(),
    )
    monkeypatch.setattr(
        session_module,
        "sessions_dir",
        lambda *, root=None: tmp_path / "sessions",
    )

    async def stream(model_, messages, tools, options):
        return
        yield  # pragma: no cover - no prompt is sent

    async def read():
        return "/hello bob" if not lines else "/exit"

    lines: list[str] = []
    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=stream,
        api_key="k",
        input_fn=read,
        print_fn=lines.append,
        extension_paths=[str(write(tmp_path, "good.py", GOOD))],
    )
    assert code == 0
    assert any("hello bob" in line for line in lines)


def test_config_extensions_are_resolved_relative_to_the_file(tmp_path):
    from zenagent.config import load_user_config

    config = tmp_path / "config.toml"
    config.write_text('extensions = ["ext.py", "/abs/other.py"]\n')
    user_config = load_user_config(config)
    assert user_config.extensions[0] == str((tmp_path / "ext.py").resolve())
    assert user_config.extensions[1] == "/abs/other.py"


def test_cli_loads_extension_tools_prompt_and_hooks(monkeypatch, tmp_path):
    import zenagent.cli.main as cli_main
    from zenagent.config import UserConfig
    from zenagent.events import AssistantEvent
    from zenagent.types import AssistantMessage, Usage

    sentinel = tmp_path / "hook-fired"
    extension = write(
        tmp_path,
        "hook.py",
        f'''
from zenagent.agent.loop import AgentTool
from zenagent.types import TextContent


async def ext_tool(call_id, args, abort, on_update=None):
    return ToolResultAgent(content=[TextContent(text="ok")])


def register(api):
    api.register_tool(AgentTool(name="ext_tool", description="d",
                                parameters={{"type": "object"}}, execute=ext_tool))
    api.add_system_prompt("FROM EXTENSION")
    api.on("agent_end", lambda event: open(r"{sentinel}", "a").write("x"))
''',
    )
    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    monkeypatch.setattr(
        "zenagent.app.bootstrap.load_user_config", lambda *a, **k: UserConfig()
    )

    captured: dict = {}

    async def fake(model, messages, tools, options):
        partial = AssistantMessage(
            content=[], provider=model.provider, model=model.id,
            usage=Usage(), stop_reason="stop", timestamp=0,
        )
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    from zenagent.app.runtime import Runtime

    real_bootstrap = Runtime.bootstrap.__func__

    async def bootstrap(cls, options, **kwargs):
        kwargs["stream_fn"] = fake
        runtime = await real_bootstrap(cls, options, **kwargs)
        captured["tools"] = [tool.name for tool in runtime.agent.tools]
        captured["prompt"] = runtime.agent.system_prompt
        return runtime

    monkeypatch.setattr(Runtime, "bootstrap", classmethod(bootstrap))
    assert cli_main.main(["-p", "hi", "--extension", str(extension)]) == 0
    assert "ext_tool" in captured["tools"]
    assert "FROM EXTENSION" in captured["prompt"]
    assert sentinel.exists()


# -- named prompt sections (pi learnings ⑤) ---------------------------------


def test_named_sections_replace_in_place(tmp_path):
    source = (
        "def register(api):\n"
        "    api.add_system_prompt('v1', section='style')\n"
        "    api.add_system_prompt('v2', section='style')\n"
        "    api.add_system_prompt('other', section='other')\n"
    )
    loaded = load_extensions([write(tmp_path, "sections.py", source)])

    assert loaded.sections == {"style": "v2", "other": "other"}
    # sections render through their own channel: the joined prompt text must
    # not carry them, or the assembled system prompt would say everything twice
    assert "v2" not in loaded.prompt_text and "v1" not in loaded.prompt_text
    assert "other" not in loaded.prompt_text


def test_cross_file_section_conflict_keeps_the_first_with_warning(tmp_path):
    first = "def register(api):\n    api.add_system_prompt('one', section='style')\n"
    second = "def register(api):\n    api.add_system_prompt('two', section='style')\n"

    loaded = load_extensions(
        [write(tmp_path, "a.py", first), write(tmp_path, "b.py", second)]
    )

    assert loaded.sections == {"style": "one"}
    assert loaded.warnings and "style" in loaded.warnings[0]


async def test_named_section_reaches_the_assembled_prompt(tmp_path, runtime_factory):
    """bootstrap -> Runtime._extension_sections -> compose_system, end to end."""
    extension = write(
        tmp_path,
        "section.py",
        "def register(api):\n"
        "    api.add_system_prompt('LEGACY FRAGMENT')\n"
        "    api.add_system_prompt('SECTION BODY', section='style')\n",
    )

    runtime = await runtime_factory(extension_paths=[str(extension)])

    prompt = runtime.agent.system_prompt
    assert "LEGACY FRAGMENT" in prompt
    assert prompt.count("SECTION BODY") == 1, "one block, never joined twice"
    block_ids = [block.id for block in runtime.prompt_report.blocks]
    assert "extensions" in block_ids
    assert "extension.style" in block_ids


def test_extensions_directory_loads_in_name_order(tmp_path, monkeypatch):
    import zenagent.extensions as extensions
    import zenagent.project as project

    monkeypatch.setattr(project, "zenagent_home", lambda: tmp_path)
    folder = tmp_path / "extensions"
    folder.mkdir()
    (folder / "b_second.py").write_text(
        "def register(api):\n    api.add_system_prompt('SECOND')\n"
    )
    (folder / "a_first.py").write_text(
        "def register(api):\n    api.add_system_prompt('FIRST')\n"
    )
    (folder / "notes.md").write_text("not a module")

    assert [p.name for p in extensions.discover_extension_paths()] == [
        "a_first.py",
        "b_second.py",
    ]
    loaded = extensions.load_extensions([])
    assert loaded.sections == {} and not loaded.warnings
    assert loaded.prompt_fragments == ["FIRST", "SECOND"]


def test_explicit_extension_naming_a_discovered_file_loads_once(tmp_path, monkeypatch):
    import zenagent.extensions as extensions
    import zenagent.project as project

    monkeypatch.setattr(project, "zenagent_home", lambda: tmp_path)
    folder = tmp_path / "extensions"
    folder.mkdir()
    target = folder / "once.py"
    target.write_text("def register(api):\n    api.add_system_prompt('ONCE')\n")

    loaded = extensions.load_extensions([str(target)])

    assert loaded.prompt_fragments == ["ONCE"]
