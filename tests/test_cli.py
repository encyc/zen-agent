"""Headless CLI tests: model resolution, streaming output, permission gate.

The network is replaced by a fake ``stream_fn`` injected through the
:class:`Runtime.bootstrap` seam (the one all four frontends assemble through),
so ``main()`` itself is exercised end to end while the assembly under test
stays real.
"""

import io
import time

import pytest

import zenagent.cli.main as cli_main
from zenagent.app.permissions import READ_ONLY_TOOLS, PermissionGate
from zenagent.config import UserConfig
from zenagent.events import AssistantEvent
from zenagent.providers.catalog import load_catalog
from zenagent.types import AssistantMessage, TextContent, ToolCall, Usage


@pytest.fixture(autouse=True)
def isolate_user_config(monkeypatch):
    """Tests must not read the developer's real ~/.zenagent/config.toml."""
    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config", lambda *a, **k: UserConfig()
    )


def fake_stream(text: str = "Hello from fake"):
    """A StreamFn that emits one text block and stops."""

    async def stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[],
            provider=model.provider,
            model=model.id,
            usage=Usage(),
            stop_reason="pending",
            timestamp=int(time.time()),
        )
        yield AssistantEvent(type="start", partial=partial)
        partial.content.append(TextContent(text=text))
        yield AssistantEvent(
            type="text_delta", partial=partial, delta=text, content_index=0
        )
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    return stream


def failing_stream(message: str = "boom"):
    async def stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[],
            provider=model.provider,
            model=model.id,
            usage=Usage(),
            stop_reason="pending",
            timestamp=int(time.time()),
        )
        yield AssistantEvent(type="start", partial=partial)
        partial.stop_reason = "error"
        partial.error_message = message
        yield AssistantEvent(type="error", partial=partial, reason="error")

    return stream


# ---------------------------------------------------------------------------
# Model resolution
# ---------------------------------------------------------------------------


def test_resolve_model_by_id_and_default():
    catalog = load_catalog()
    assert cli_main.resolve_model(catalog, "deepseek/deepseek-flash").id == "deepseek-flash"
    default = cli_main.resolve_model(catalog, None)
    assert default.default is True
    assert default.id == "glm-5.3"


def test_resolve_model_rejects_unknown_id():
    with pytest.raises(LookupError):
        cli_main.resolve_model(load_catalog(), "no-such-model")


# ---------------------------------------------------------------------------
# main() end to end (fake stream via the _bootstrap seam)
# ---------------------------------------------------------------------------


def _patch_bootstrap(monkeypatch, stream, captured: dict, on_built=None):
    """Wrap the assembly seam: inject ``stream``, keep the Runtime it built.

    Only the network is replaced. Catalog resolution, policy, tools, session
    and teardown run for real, so a flag that stops reaching the Runtime fails
    here instead of failing against a hand-built Agent.
    """
    from zenagent.app.runtime.core import Runtime

    real_bootstrap = Runtime.bootstrap.__func__

    async def bootstrap(cls, options, **kwargs):
        kwargs["stream_fn"] = stream
        runtime = await real_bootstrap(cls, options, **kwargs)
        captured.update(
            options=options,
            runtime=runtime,
            agent=runtime.agent,
            model=runtime.model,
            thinking=runtime.agent.thinking,
            gate=runtime.gate,
            tools=runtime.agent.tools,
        )
        if on_built is not None:
            on_built(runtime)
        return runtime

    monkeypatch.setattr(Runtime, "bootstrap", classmethod(bootstrap))


def test_main_headless_streams_text_and_returns_zero(monkeypatch, capsys):
    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    captured: dict = {}
    _patch_bootstrap(monkeypatch, fake_stream("Hello from fake"), captured)

    assert cli_main.main(["-p", "hi"]) == 0
    out = capsys.readouterr().out
    assert "Hello from fake" in out
    assert captured["model"].id == "glm-5.3"
    # a reasoning model defaults to thinking=medium (2026-12-25, Pi parity)
    assert captured["thinking"] == "medium"


def test_thinking_flag_is_forwarded(monkeypatch):
    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    captured: dict = {}
    _patch_bootstrap(monkeypatch, fake_stream(), captured)

    assert cli_main.main(["-p", "hi", "--thinking", "off"]) == 0
    assert captured["thinking"] == "off"
    assert cli_main.main(["-p", "hi", "--thinking", "low"]) == 0
    assert captured["thinking"] == "low"


def test_main_returns_one_and_reports_error(monkeypatch, capsys):
    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    _patch_bootstrap(monkeypatch, failing_stream("provider exploded"), {})

    assert cli_main.main(["-p", "hi"]) == 1
    captured = capsys.readouterr()
    assert "provider exploded" in captured.err


def test_missing_api_key_is_a_clean_error(monkeypatch, capsys):
    monkeypatch.delenv("ZAI_CODING_CN_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    _patch_bootstrap(monkeypatch, fake_stream(), {})

    assert cli_main.main(["-p", "hi"]) == 1
    err = capsys.readouterr().err
    assert "missing API key" in err
    assert "ZAI_CODING_CN_API_KEY" in err


def test_json_output_has_documented_fields(monkeypatch, capsys):
    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    _patch_bootstrap(monkeypatch, fake_stream("json text"), {})

    assert cli_main.main(["-p", "hi", "--json"]) == 0
    import json

    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["ok"] is True
    assert payload["text"] == "json text"
    assert payload["messages"] == 2
    assert set(payload["usage"]) == {
        "input",
        "output",
        "cache_read",
        "cache_write",
        "cost",
    }


def test_no_prompt_enters_the_interactive_repl(monkeypatch):
    """Without -p the CLI hands control to the REPL (behavior of Task 17)."""
    import zenagent.cli.repl as repl_module

    async def fake_repl(**kwargs):
        return 0

    monkeypatch.setattr(repl_module, "repl", fake_repl)
    assert cli_main.main([]) == 0


def test_repl_without_the_cli_extras_explains_instead_of_crashing(monkeypatch, capsys):
    """A kernel-only install (`pip install zenagent-py`) must not traceback."""
    monkeypatch.setattr(cli_main, "_missing_extra", lambda *modules: "rich")
    assert cli_main.main([]) == 2
    err = capsys.readouterr().err
    assert "the REPL needs the CLI extras (rich is missing)" in err
    assert "uv tool install" in err


def test_tui_without_the_cli_extras_explains_instead_of_crashing(monkeypatch, capsys):
    class FakeStdout(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr(cli_main.sys, "stdout", FakeStdout())
    monkeypatch.setattr(cli_main, "_missing_extra", lambda *modules: "textual")
    assert cli_main.main([]) == 2
    err = capsys.readouterr().err
    assert "the TUI needs the CLI extras (textual is missing)" in err


# ---------------------------------------------------------------------------
# PermissionGate
# ---------------------------------------------------------------------------


async def test_read_only_tools_pass_without_confirmation():
    gate = PermissionGate(assume_yes=False, interactive=False)
    for name in READ_ONLY_TOOLS:
        allowed, reason = await gate.check(name, {})
        assert allowed is True and reason == ""


async def test_write_tool_denied_in_non_interactive_run_without_yes():
    gate = PermissionGate(assume_yes=False, interactive=False)
    allowed, reason = await gate.check("write_file", {"path": "a.txt"})
    assert allowed is False
    assert "non-interactive" in reason and "--yes" in reason


async def test_yes_allows_write_tools():
    gate = PermissionGate(assume_yes=True, interactive=False)
    allowed, reason = await gate.check("bash", {"command": "rm -rf /tmp/x"})
    assert allowed is True and reason == ""


async def test_interactive_answers_y_n_and_a(monkeypatch):
    answers = iter(["n", "y", "a", "y"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    gate = PermissionGate(assume_yes=False, interactive=True)

    assert (await gate.check("write_file", {}))[0] is False
    assert (await gate.check("write_file", {}))[0] is True
    assert (await gate.check("write_file", {}))[0] is True  # "a" remembers
    # remembered: no prompt consumed for this one
    assert (await gate.check("write_file", {}))[0] is True


async def test_before_tool_call_shapes_block_reason_for_the_loop():
    gate = PermissionGate(assume_yes=False, interactive=False)
    call = ToolCall(id="c1", name="write_file", arguments={"path": "a"})
    verdict = await gate.before_tool_call(call, {"path": "a"})
    assert verdict == {"block": True, "reason": "permission denied for 'write_file': "
                       "this is a non-interactive run without --yes"}
    read = ToolCall(id="c2", name="read_file", arguments={"path": "a"})
    assert await gate.before_tool_call(read, {"path": "a"}) is None


def test_keyboard_interrupt_returns_one_without_traceback(monkeypatch, capsys):
    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")

    async def interrupted(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli_main, "run_headless", interrupted)
    assert cli_main.main(["-p", "hi"]) == 1
    err = capsys.readouterr().err
    assert "interrupted" in err


def test_config_default_model_is_used(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    from zenagent.config import UserConfig

    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config",
        lambda *a, **k: UserConfig(default_model="deepseek/deepseek-flash"),
    )
    captured: dict = {}
    _patch_bootstrap(monkeypatch, fake_stream(), captured)

    assert cli_main.main(["-p", "hi"]) == 0
    assert captured["model"].id == "deepseek-flash"


async def test_headless_resume_loads_the_previous_transcript(monkeypatch, tmp_path):
    import zenagent.agent.session as session_module
    from zenagent.agent.session import Session
    from zenagent.types import UserMessage

    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    monkeypatch.setattr(session_module, "sessions_dir", lambda *, root=None: tmp_path)
    path = tmp_path / "s.jsonl"
    await Session(path).append(UserMessage(content="earlier question", timestamp=1))

    captured: dict = {}
    _patch_bootstrap(monkeypatch, fake_stream("resumed ok"), captured)

    import asyncio as _asyncio

    assert await _asyncio.to_thread(cli_main.main, ["-p", "next question", "--resume", str(path)]) == 0
    texts = [
        m.content for m in captured["agent"].messages if isinstance(m, UserMessage)
    ]
    assert "earlier question" in texts


def test_headless_run_persists_a_session(monkeypatch, tmp_path):
    import zenagent.agent.session as session_module
    from zenagent.agent.session import Session

    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    monkeypatch.setattr(session_module, "sessions_dir", lambda *, root=None: tmp_path)
    _patch_bootstrap(monkeypatch, fake_stream("persisted"), {})

    assert cli_main.main(["-p", "hi"]) == 0
    files = list(tmp_path.glob("*.jsonl"))
    assert len(files) == 1
    assert len(Session(files[0]).load()) == 2  # user + assistant


# ---------------------------------------------------------------------------
# S1-T3: guardrails
# ---------------------------------------------------------------------------


def looping_tool_stream(tool_name: str = "ghost"):
    """Always asks for one more tool round, so the loop only a guardrail stops it."""

    async def stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[],
            provider=model.provider,
            model=model.id,
            usage=Usage(),
            stop_reason="pending",
            timestamp=int(time.time()),
        )
        yield AssistantEvent(type="start", partial=partial)
        call = ToolCall(id="c1", name=tool_name, arguments={})
        partial.content.append(call)
        yield AssistantEvent(type="toolcall_end", partial=partial, tool_call=call)
        partial.stop_reason = "tool_use"
        yield AssistantEvent(type="done", partial=partial, reason="tool_use")

    return stream


def test_removed_guardrail_flags_are_rejected(monkeypatch):
    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    _patch_bootstrap(monkeypatch, fake_stream(), {})

    with pytest.raises(SystemExit):
        cli_main.main(["-p", "hi", "--max-turns", "3"])
    with pytest.raises(SystemExit):
        cli_main.main(["-p", "hi", "--max-cost", "0.25"])


def test_a_runaway_exits_one(monkeypatch, capsys):
    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    _patch_bootstrap(monkeypatch, looping_tool_stream(), {})

    assert cli_main.main(["-p", "hi"]) == 1
    err = capsys.readouterr().err
    assert "loop_detected" in err


def test_json_reports_termination(monkeypatch, capsys):
    import json

    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    _patch_bootstrap(monkeypatch, fake_stream("ok"), {})
    assert cli_main.main(["-p", "hi", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["termination"] == "stop"
    assert payload["ok"] is True


# ---------------------------------------------------------------------------
# S1-T12: image attachments
# ---------------------------------------------------------------------------


def recording_stream(text: str = "seen"):
    """Fake stream that records the messages it was handed."""

    class Stream:
        def __init__(self) -> None:
            self.requests: list[list] = []

        async def __call__(self, model, messages, tools, options):
            self.requests.append(list(messages))
            partial = AssistantMessage(
                content=[TextContent(text=text)],
                provider=model.provider,
                model=model.id,
                usage=Usage(),
                stop_reason="stop",
                timestamp=int(time.time()),
            )
            yield AssistantEvent(type="done", partial=partial, reason="stop")

    return Stream()


def _png(tmp_path):
    path = tmp_path / "shot.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)
    return path


def test_image_flag_attaches_blocks_to_the_user_message(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    stream = recording_stream()
    captured: dict = {}
    _patch_bootstrap(monkeypatch, stream, captured)

    assert cli_main.main(["-p", "what is this?", "-m", "deepseek/deepseek-flash",
                          "--image", str(_png(tmp_path))]) == 0

    assert captured["model"].id == "deepseek-flash"
    user_message = stream.requests[0][1]
    assert isinstance(user_message.content, list)
    kinds = [type(block).__name__ for block in user_message.content]
    assert kinds == ["ImageContent", "TextContent"]  # image first, prompt last


def test_image_on_a_non_vision_model_fails_before_any_request(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    stream = recording_stream()
    _patch_bootstrap(monkeypatch, stream, {})

    assert cli_main.main(["-p", "hi", "-m", "deepseek/deepseek-v4-pro",
                          "--image", str(_png(tmp_path))]) == 1
    assert stream.requests == []  # no round trip wasted
    assert "does not accept images" in capsys.readouterr().err


def test_invalid_image_file_is_reported(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    bad = tmp_path / "not-an-image.png"
    bad.write_text("hello")
    _patch_bootstrap(monkeypatch, fake_stream(), {})
    assert cli_main.main(["-p", "hi", "-m", "deepseek/deepseek-flash", "--image", str(bad)]) == 1
    assert "does not look like" in capsys.readouterr().err


def test_missing_image_file_fails_before_the_session_is_created(
    monkeypatch, tmp_path, capsys
):
    """A typo'd path is a pre-assembly failure: no Runtime, no session file."""
    import zenagent.agent.session as session_module

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr(session_module, "sessions_dir", lambda *, root=None: tmp_path)
    captured: dict = {}
    _patch_bootstrap(monkeypatch, fake_stream(), captured)

    missing = tmp_path / "absent.png"
    code = cli_main.main(["-p", "hi", "-m", "deepseek/deepseek-flash", "--image", str(missing)])

    assert code == 1
    assert "no such file" in capsys.readouterr().err
    assert "runtime" not in captured
    assert list(tmp_path.glob("*.jsonl")) == []


def test_bare_model_flag_is_refused_before_bootstrap(monkeypatch, capsys):
    """`-m` is an explicit selection: the legacy config fallback must not apply."""
    from zenagent.config import UserConfig

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config",
        lambda *a, **k: UserConfig(default_model="deepseek-flash"),
    )
    captured: dict = {}
    _patch_bootstrap(monkeypatch, fake_stream(), captured)

    code = cli_main.main(["-p", "hi", "-m", "deepseek-flash"])

    assert code == 1
    err = capsys.readouterr().err
    assert "names no provider" in err
    assert "deepseek/deepseek-flash" in err
    assert "runtime" not in captured


# ---------------------------------------------------------------------------
# S2-T1: --cwd and --trace
# ---------------------------------------------------------------------------


def test_cwd_flag_changes_the_working_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    import os

    seen: dict = {}

    def record_cwd(runtime):
        seen["cwd"] = os.getcwd()

    _patch_bootstrap(monkeypatch, fake_stream(), {}, on_built=record_cwd)
    original = os.getcwd()
    try:
        assert cli_main.main(["-p", "hi", "--cwd", str(tmp_path)]) == 0
    finally:
        os.chdir(original)
    assert seen["cwd"] == str(tmp_path)


def test_bad_cwd_is_rejected(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    _patch_bootstrap(monkeypatch, fake_stream(), {})
    assert cli_main.main(["-p", "hi", "--cwd", str(tmp_path / "missing")]) == 1
    assert "not a directory" in capsys.readouterr().err


def test_trace_flag_writes_jsonl(monkeypatch, tmp_path):
    import json

    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    _patch_bootstrap(monkeypatch, looping_tool_stream(), {})
    trace_path = tmp_path / "run.jsonl"

    assert cli_main.main(["-p", "hi", "--trace", str(trace_path),
                          "--cwd", str(tmp_path)]) == 1
    lines = trace_path.read_text(encoding="utf-8").splitlines()
    assert lines
    payloads = [json.loads(line) for line in lines]
    assert any(p["type"] == "turn_start" for p in payloads)
    tool_events = [p["type"] for p in payloads if p["type"].startswith("tool_")]
    # The looping stream replays until the runaway guard stops it: every round
    # pairs one start with one end, and the first round is in order.
    assert tool_events[:2] == ["tool_start", "tool_end"]
    assert len(tool_events) % 2 == 0 and len(tool_events) >= 2


# ---------------------------------------------------------------------------
# S2-T3: MCP wiring
# ---------------------------------------------------------------------------


def _mcp_config(tmp_path, script: str, env: dict[str, str], name: str = "flaky"):
    import json as _json

    path = tmp_path / "mcp.json"
    path.write_text(
        _json.dumps(
            {
                "servers": {
                    name: {
                        "command": [__import__("sys").executable, script],
                        "env": env,
                    }
                }
            }
        )
    )
    return path


def test_headless_survives_a_down_mcp_server(monkeypatch, tmp_path, capsys):
    import sys as _sys
    from pathlib import Path as _Path

    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    flaky = str(_Path(__file__).resolve().parent / "fixtures" / "mcp_flaky_server.py")
    config = _mcp_config(tmp_path, flaky, {"MCP_READY_FILE": str(tmp_path / "never")})
    _patch_bootstrap(monkeypatch, fake_stream("ok"), {})

    assert cli_main.main(["-p", "hi", "--mcp-file", str(config)]) == 0
    assert "mcp flaky" in capsys.readouterr().err
    assert _sys.version  # silence unused-import style complaints in some linters


def test_no_mcp_flag_never_constructs_a_manager(monkeypatch):
    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")

    def explode(*args, **kwargs):
        raise AssertionError("McpManager must not be constructed with --no-mcp")

    monkeypatch.setattr("zenagent.app.runtime.plugin_wiring.McpManager", explode)
    _patch_bootstrap(monkeypatch, fake_stream("ok"), {})
    assert cli_main.main(["-p", "hi", "--no-mcp"]) == 0


def test_mcp_server_filter_selects_only_named_servers(monkeypatch, tmp_path):
    import json

    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    config = tmp_path / "mcp.json"
    config.write_text(
        json.dumps(
            {
                "servers": {
                    "alpha": {"command": ["echo", "a"]},
                    "beta": {"command": ["echo", "b"]},
                }
            }
        )
    )
    captured: dict = {}

    class FakeManager:
        def __init__(self, configs, **kwargs):
            captured["configs"] = list(configs)

        async def start(self):
            return []

        def tool_defs(self):
            return []

        async def close(self):
            return None

    monkeypatch.setattr("zenagent.app.runtime.plugin_wiring.McpManager", FakeManager)
    _patch_bootstrap(monkeypatch, fake_stream("ok"), {})

    assert cli_main.main(["-p", "hi", "--mcp-file", str(config),
                          "--mcp-server", "beta"]) == 0
    assert captured["configs"] == ["beta"]


# ---------------------------------------------------------------------------
# S2-T4: skills
# ---------------------------------------------------------------------------


def test_skills_are_injected_into_tools_and_prompt(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    skill_dir = tmp_path / ".zenagent" / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: demo\ndescription: demo skill for tests\n---\nBody here.\n"
    )
    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    captured: dict = {}
    _patch_bootstrap(monkeypatch, fake_stream(), captured)

    assert cli_main.main(["-p", "hi"]) == 0
    names = [tool.name for tool in captured["tools"]]
    assert "read_skill" in names
    assert "demo" in captured["agent"].system_prompt


def test_no_skills_flag_disables_discovery(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    skill_dir = tmp_path / ".zenagent" / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: demo\ndescription: d\n---\n")
    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    captured: dict = {}
    _patch_bootstrap(monkeypatch, fake_stream(), captured)

    assert cli_main.main(["-p", "hi", "--no-skills"]) == 0
    names = [tool.name for tool in captured["tools"]]
    assert "read_skill" not in names
    assert "## Skills" not in captured["agent"].system_prompt


def test_custom_provider_from_config_is_used(monkeypatch, tmp_path):
    from zenagent.config import UserConfig
    from zenagent.providers.catalog import ProviderConfig, model_from_mapping

    model = model_from_mapping(
        "local",
        "http://127.0.0.1:8080/v1",
        "openai-completions",
        {"id": "my-model", "context_window": 1000, "max_tokens": 100, "reasoning": False},
    )
    provider = ProviderConfig(
        id="local",
        name="Local",
        base_url=model.base_url,
        api_key_env="LOCAL_API_KEY",
        adapter="openai-completions",
        models=[model],
    )
    monkeypatch.setenv("LOCAL_API_KEY", "test-key")
    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config",
        lambda *a, **k: UserConfig(default_model="local/my-model", custom_providers={"local": provider}),
    )
    captured: dict = {}
    _patch_bootstrap(monkeypatch, fake_stream(), captured)

    assert cli_main.main(["-p", "hi"]) == 0
    assert captured["model"].id == "my-model"
    assert captured["model"].provider == "local"


def test_policy_flags_reach_the_permission_gate(monkeypatch):
    from zenagent.config import UserConfig

    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config",
        lambda *a, **k: UserConfig(tool_allow=["read_*"], tool_deny=["bash"]),
    )
    # prepare() reads the user config for the broker before bootstrap runs.
    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config",
        lambda *a, **k: UserConfig(tool_allow=["read_*"], tool_deny=["bash"]),
    )
    captured: dict = {}
    _patch_bootstrap(monkeypatch, fake_stream(), captured)

    assert cli_main.main(["-p", "hi", "--read-only"]) == 0
    gate = captured["gate"].gate
    assert gate.mode == "plan"
    assert gate.allow == ["read_*"]
    assert gate.deny == ["bash"]


def test_theme_flag_is_forwarded_to_the_repl(monkeypatch):
    import zenagent.cli.repl as repl_module

    captured: dict = {}

    async def fake_repl(**kwargs):
        captured.update(kwargs)
        return 0

    monkeypatch.setattr(repl_module, "repl", fake_repl)
    assert cli_main.main(["--theme", "mono"]) == 0
    assert captured["theme"] == "mono"


def test_version_flag_prints_the_version(capsys):
    import pytest

    from zenagent import __version__
    from zenagent.cli.main import build_parser

    parser = build_parser()
    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args(["--version"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out + capsys.readouterr().err
    assert __version__ in out


def _capture_gate_for(monkeypatch, argv):
    from zenagent.config import UserConfig

    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config", lambda *a, **k: UserConfig()
    )
    captured: dict = {}
    _patch_bootstrap(monkeypatch, fake_stream(), captured)
    assert cli_main.main(argv) == 0
    return captured["gate"]


def test_mode_flag_reaches_the_permission_gate(monkeypatch):
    gate = _capture_gate_for(monkeypatch, ["-p", "hi", "--mode", "auto"])
    assert gate.mode == "auto"


def test_yes_maps_to_auto_mode(monkeypatch):
    gate = _capture_gate_for(monkeypatch, ["-p", "hi", "--yes"])
    assert gate.mode == "auto"


def test_default_mode_is_ask(monkeypatch):
    gate = _capture_gate_for(monkeypatch, ["-p", "hi"])
    assert gate.mode == "ask"


@pytest.mark.parametrize("raw", ["zen", "yolo"])
def test_unknown_mode_is_rejected(monkeypatch, capsys, raw):
    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    with pytest.raises(SystemExit) as exc:
        cli_main.main(["-p", "hi", "--mode", raw])
    assert exc.value.code == 2
    assert f"unknown mode: {raw}" in capsys.readouterr().err


def test_headless_exposes_the_task_tool(monkeypatch, capsys):
    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    captured: dict = {}
    _patch_bootstrap(monkeypatch, fake_stream("ok"), captured)
    assert cli_main.main(["-p", "hi"]) == 0
    names = [tool.name for tool in captured["tools"]]
    assert "subagent" in names
    assert "ask" in names


def test_parser_accepts_guard_flags():
    args = cli_main.build_parser().parse_args(
        [
            "--allow-outside",
            "/tmp/a",
            "--allow-outside",
            "/tmp/b",
            "--allow-destructive",
            "--allow-protected",
        ]
    )
    assert args.allow_outside == ["/tmp/a", "/tmp/b"]
    assert args.allow_destructive is True
    assert args.allow_protected is True


async def test_headless_wires_policy_and_journal(monkeypatch, app_env):
    from pathlib import Path

    from zenagent import project

    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    captured: dict = {}
    _patch_bootstrap(monkeypatch, fake_stream("ok"), captured)

    code = await cli_main.run_headless(
        "hi",
        assume_yes=True,
        allow_outside=["/tmp/outside"],
        allow_destructive=True,
        allow_protected=True,
    )
    assert code == 0
    gate = captured["gate"].gate
    allow_outside = [str(path) for path in gate.policy.allow_outside]
    assert str(Path("/tmp/outside").resolve()) in allow_outside
    assert gate.policy.allow_destructive and gate.policy.allow_protected
    assert captured["agent"].after_tool_call is not None
    assert project.project_backups_dir().is_dir()


def test_repl_launch_forwards_thinking_metrics_and_images(monkeypatch, tmp_path):
    import zenagent.cli.repl as repl_module

    captured: dict = {}

    async def fake_repl(**kwargs):
        captured.update(kwargs)
        return 0

    monkeypatch.setattr(repl_module, "repl", fake_repl)
    image = _png(tmp_path)
    metrics = tmp_path / "metrics.jsonl"

    assert cli_main.main(
        [
            "--thinking", "low",
            "--metrics", str(metrics),
            "--image", str(image),
        ]
    ) == 0

    assert captured["thinking"] == "low"
    assert str(captured["metrics"]) == str(metrics)
    assert [str(p) for p in captured["images"]] == [str(image)]


def test_repl_launch_forwards_budget_flags(monkeypatch):
    """--retries must reach the REPL like the TUI; the turn/spend caps are gone."""
    import zenagent.cli.repl as repl_module

    captured: dict = {}

    async def fake_repl(**kwargs):
        captured.update(kwargs)
        return 0

    monkeypatch.setattr(repl_module, "repl", fake_repl)

    assert cli_main.main(["--no-tui", "--retries", "2"]) == 0

    assert "max_turns" not in captured and "max_cost" not in captured
    assert captured["retries"] == 2


def _tui_stdout(monkeypatch):
    import io

    class FakeStdout(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr(cli_main.sys, "stdout", FakeStdout())


def test_tui_forwards_thinking_trace_metrics_and_auto_compact(monkeypatch, tmp_path):
    from zenagent.app.runtime.core import Runtime

    _tui_stdout(monkeypatch)
    monkeypatch.setattr(cli_main, "_missing_extra", lambda *modules: None)
    captured: dict = {}

    async def fake_bootstrap(cls, options, **kwargs):
        captured["options"] = options
        raise RuntimeError("stop here")

    monkeypatch.setattr(Runtime, "bootstrap", classmethod(fake_bootstrap))
    trace = tmp_path / "t.jsonl"
    metrics = tmp_path / "m.jsonl"

    code = cli_main.main(
        [
            "--thinking", "low",
            "--trace", str(trace),
            "--metrics", str(metrics),
            "--no-auto-compact",
        ]
    )

    assert code == 2
    options = captured["options"]
    assert options.thinking == "low"
    assert str(options.trace) == str(trace)
    assert str(options.metrics) == str(metrics)
    assert options.auto_compact is False


def test_tui_launch_attaches_image_flags(monkeypatch, tmp_path):
    _tui_stdout(monkeypatch)
    monkeypatch.setattr(cli_main, "_missing_extra", lambda *modules: None)
    captured: dict = {}

    class FakeAgent:
        from zenagent.providers.catalog import Model
        from zenagent.providers.compat import CompatFlags
        from zenagent.types import Cost

        model = Model(
            id="deepseek-flash",
            provider="deepseek",
            api="openai-completions",
            base_url="https://x/v1",
            context_window=1000,
            max_tokens=100,
            reasoning=True,
            supports_vision=True,
            cost=Cost(),
            compat=CompatFlags(),
        )

    class FakeRuntime:
        agent = FakeAgent()

        async def close(self):
            return None

    async def fake_bootstrap(cls, options, **kwargs):
        return FakeRuntime()

    chat = object()

    async def fake_prepare(options, **kwargs):
        from zenagent.app.runtime.bootstrap import PreparedFrontend

        class FakeBroker:
            def set_confirm(self, confirm):
                return None

        return PreparedFrontend(
            runtime=FakeRuntime(), broker=FakeBroker(), chat=chat
        )

    class FakeApp:
        exit_summary = None

        def __init__(self, runtime, **kwargs):
            captured["images"] = kwargs.get("images")
            captured["chat"] = kwargs.get("chat")

        def request_tool_approval(self, *args, **kwargs):
            return "deny"

        async def run_async(self):
            return None

    monkeypatch.setattr(cli_main, "prepare", fake_prepare)
    monkeypatch.setattr("zenagent.cli.tui.run.ZenAgentApp", FakeApp)

    assert cli_main.main(["--image", str(_png(tmp_path))]) == 0
    assert len(captured["images"]) == 1
    # The app receives the bootstrapped chat, not a second controller of its own.
    assert captured["chat"] is chat


def test_tui_image_on_a_non_vision_model_fails(monkeypatch, tmp_path, capsys):
    from zenagent.providers.catalog import Model
    from zenagent.providers.compat import CompatFlags
    from zenagent.types import Cost

    _tui_stdout(monkeypatch)
    monkeypatch.setattr(cli_main, "_missing_extra", lambda *modules: None)

    class FakeAgent:
        model = Model(
            id="glm-5.3",
            provider="zai-coding-cn",
            api="openai-completions",
            base_url="https://x/v1",
            context_window=1000,
            max_tokens=100,
            reasoning=False,
            supports_vision=False,
            cost=Cost(),
            compat=CompatFlags(),
        )

    class FakeRuntime:
        agent = FakeAgent()

        async def close(self):
            return None

    async def fake_prepare(options, **kwargs):
        from zenagent.app.runtime.bootstrap import PreparedFrontend

        class FakeBroker:
            def set_confirm(self, confirm):
                return None

        return PreparedFrontend(runtime=FakeRuntime(), broker=FakeBroker())

    monkeypatch.setattr(cli_main, "prepare", fake_prepare)

    assert cli_main.main(["--image", str(_png(tmp_path))]) == 1
    assert "does not accept images" in capsys.readouterr().err


def test_json_without_a_prompt_is_rejected(monkeypatch, capsys):
    _tui_stdout(monkeypatch)
    assert cli_main.main(["--json"]) == 1
    assert "--json is only meaningful with -p/--prompt" in capsys.readouterr().err


def test_list_sessions_with_a_prompt_is_rejected(capsys):
    """-p must not be silently ignored by the list-sessions exit path."""
    assert cli_main.main(["-p", "hi", "--list-sessions"]) == 1
    assert "--list-sessions cannot be combined with -p/--prompt" in capsys.readouterr().err


def test_headless_json_emits_structured_error_on_pre_run_failures(
    monkeypatch, tmp_path, capsys
):
    """Pre-run failures in --json mode still emit a valid 7-field JSON object."""
    import json

    # 1. Invalid --cwd
    rc = cli_main.main(["-p", "hi", "--json", "--cwd", str(tmp_path / "missing-dir")])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["termination"] == "error"
    assert "missing-dir" in (payload["error"] or "")
    assert set(payload) >= {"ok", "text", "usage", "messages", "error", "termination", "detail"}

    # 2. Missing --image
    rc = cli_main.main(["-p", "hi", "--json", "--image", str(tmp_path / "nope.png")])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert "nope.png" in (payload["error"] or "")

    # 3. Bad config ValueError (no unhandled traceback)
    def bad_config(*a, **k):
        raise ValueError("bad config value")

    monkeypatch.setattr("zenagent.app.runtime.assembly.load_user_config", bad_config)
    rc = cli_main.main(["-p", "hi", "--json"])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert "bad config value" in (payload["error"] or "")


async def test_headless_passes_limits_compact_threshold(monkeypatch):
    from zenagent.config import UserConfig
    from zenagent.limits import Limits

    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config",
        lambda *a, **k: UserConfig(limits=Limits(compact_threshold=0.62)),
    )
    captured: dict = {}
    _patch_bootstrap(monkeypatch, fake_stream("ok"), captured)

    seen_threshold: list = []

    async def fake_compact(agent, session, *, threshold=0.85, print_fn=None, **kwargs):
        seen_threshold.append(threshold)
        return False

    monkeypatch.setattr(cli_main, "maybe_auto_compact", fake_compact)
    rc = await cli_main.run_headless("hi")
    assert rc == 0
    assert seen_threshold == [0.62]


async def test_non_interactive_broker_preserves_cli_flag_hints(tmp_path):
    from pathlib import Path

    from zenagent.app.permissions import PermissionBroker, build_permission_gate
    from zenagent.app.safety import GuardPolicy
    from zenagent.config import UserConfig

    ws = tmp_path / "ws"
    ws.mkdir()
    outside = Path.home() / "zen-outside-probe.txt"
    gate = build_permission_gate(
        interactive=False,
        assume_yes=False,
        mode="ask",
        policy=GuardPolicy.from_config(UserConfig(), cwd=ws),
    )
    broker = PermissionBroker.wrap(gate)

    allowed, reason = await broker.check("write_file", {"path": str(ws / "a.txt"), "content": "x"})
    assert not allowed
    assert "--yes" in reason

    allowed_out, reason_out = await broker.check(
        "write_file", {"path": str(outside), "content": "x"}
    )
    assert not allowed_out
    assert "--allow-outside" in reason_out


def test_headless_mcp_wait_is_bounded(monkeypatch):
    """A slow MCP server must not hold a one-shot run (was: unbounded await)."""
    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    seen: dict = {}

    def _on_built(runtime):
        async def fake_wait(*args, **kwargs):
            seen.update(kwargs)
            return False

        runtime.wait_mcp = fake_wait  # type: ignore[method-assign]

    _patch_bootstrap(monkeypatch, fake_stream("ok"), {}, on_built=_on_built)

    assert cli_main.main(["-p", "hi"]) == 0
    assert seen.get("timeout") is not None, "wait_mcp must be called with a timeout"
    assert 0 < float(seen["timeout"]) <= 5


def test_headless_clean_run_prints_no_warnings(monkeypatch, capsys):
    import json

    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.discover_skills",
        lambda *a, **k: ([], []),
    )
    _patch_bootstrap(monkeypatch, fake_stream("ok"), {})

    assert cli_main.main(["-p", "hi", "--yes", "--json"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out)["ok"] is True


def test_headless_does_not_block_on_a_slow_mcp(monkeypatch, capsys):
    import asyncio
    import json
    import time

    monkeypatch.setenv("ZAI_CODING_CN_API_KEY", "test-key")
    monkeypatch.setattr(cli_main, "BOOT_MCP_WAIT_S", 0.05)
    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.discover_skills",
        lambda *a, **k: ([], []),
    )

    class HangingMcp:
        def __init__(self) -> None:
            self.closed = False

        @property
        def connected_names(self) -> list[str]:
            return []

        def tool_defs(self) -> list:
            return []

        async def start(self) -> list[str]:
            await asyncio.sleep(5.0)
            return ["slow: timed out"]

        async def close(self) -> None:
            self.closed = True

    def _on_built(runtime):
        manager = HangingMcp()
        runtime.mcp = manager
        runtime.begin_mcp_start(manager)

    _patch_bootstrap(monkeypatch, fake_stream("ok"), {}, on_built=_on_built)

    started = time.monotonic()
    rc = cli_main.main(["-p", "hi", "--yes", "--json"])
    elapsed = time.monotonic() - started

    assert rc == 0
    assert elapsed < 3.0, elapsed
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
