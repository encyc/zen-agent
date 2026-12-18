"""Wave 4 ACP protocol deep alignment tests.

Covers:
- available_commands_update filtering + /skill:<name> + slash dispatch + single-turn /goal
- session/list, session/resume (no replay), session/fork
- ask -> elicitation/create bridge (supported vs unsupported fallback)
- edit_file/write_file ACP diff content blocks, turn usage, full replay, subagent progress
- mcpServers negotiation (stdio + http, sse skipped, --no-mcp respected) & sandbox configOption
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from conftest import scripted_stream, text_stream

from zenagent.acp.jsonrpc import RpcError
from zenagent.app.runtime.agent_profile import AgentProfile
from zenagent.app.runtime.bootstrap import prepare
from zenagent.app.runtime.core import RuntimeOptions
from zenagent.cli.acp.agent import AcpAgent
from zenagent.cli.acp.commands import (
    BLOCKED_SESSION_COMMANDS,
    LOCAL_UI_COMMANDS,
    available_commands,
)
from zenagent.cli.acp.mcp_bridge import attach_session_mcp, parse_acp_mcp_servers
from zenagent.cli.acp.replay import replay_updates
from zenagent.cli.acp.session import AcpSession
from zenagent.events import AssistantEvent
from zenagent.types import (
    AssistantMessage,
    ImageContent,
    TextContent,
    ThinkingContent,
    ToolCall,
    ToolResultMessage,
    Usage,
    UserMessage,
)


class FakeAcpConnection:
    def __init__(self, *, elicitation_response: dict | None = None) -> None:
        self.frames: list[dict] = []
        self.requests: list[tuple[str, dict]] = []
        self.request_kwargs: list[dict] = []
        self.elicitation_response = elicitation_response

    def notify(self, method: str, params: dict) -> None:
        self.frames.append({"method": method, "params": params})

    async def request(self, method: str, params: dict, **kwargs) -> dict:
        self.requests.append((method, params))
        self.request_kwargs.append(kwargs)
        if method == "elicitation/create":
            return self.elicitation_response or {"action": "decline"}
        return {"outcome": {"outcome": "selected", "optionId": "allow_once"}}

    @property
    def updates(self) -> list[dict]:
        return [
            f["params"]["update"]
            for f in self.frames
            if f.get("method") == "session/update"
        ]


def _usage_stream(text: str, *, inp: int = 12, out: int = 8):
    async def stream(model, messages, tools, options):
        msg = AssistantMessage(
            content=[TextContent(text=text)],
            provider="p",
            model="m",
            usage=Usage(input=inp, output=out),
            stop_reason="stop",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=msg)
        yield AssistantEvent(type="text_delta", partial=msg, content_index=0, delta=text)
        yield AssistantEvent(type="done", partial=msg, reason="stop")

    return stream


# ---------------------------------------------------------------------------
# 1. Slash commands, skills, and single-turn /goal
# ---------------------------------------------------------------------------


async def test_available_commands_filters_session_and_local_ui_and_keeps_undo(
    app_env, tmp_path
):
    prepared = await prepare(
        RuntimeOptions(
            root=tmp_path,
            mode="ask",
            profile=AgentProfile(mcp=False, skills=False, templates=False),
        ),
        stream_fn=text_stream("ok"),
        allow_missing_key=True,
    )
    try:
        cmds = available_commands(prepared)
        names = {c["name"] for c in cmds}
        for blocked in BLOCKED_SESSION_COMMANDS | LOCAL_UI_COMMANDS:
            assert blocked not in names
        assert "undo" in names
        assert "mode" in names
        assert "goal" in names
        assert "sandbox" in names
    finally:
        await prepared.runtime.close()


async def test_acp_slash_dispatch_and_blocked_guidance(app_env, tmp_path):
    conn = FakeAcpConnection()
    prepared = await prepare(
        RuntimeOptions(
            root=tmp_path,
            mode="ask",
            profile=AgentProfile(mcp=False, skills=False, templates=False),
        ),
        stream_fn=text_stream("unused"),
        allow_missing_key=True,
    )
    session = AcpSession("s1", tmp_path, prepared, conn)
    try:
        # Blocked session-switch command returns helpful guidance without crashing.
        res_new = await session.prompt("/new")
        assert res_new == {"stopReason": "end_turn"}
        texts = [
            u["content"]["text"]
            for u in conn.updates
            if u.get("sessionUpdate") == "agent_message_chunk"
        ]
        assert any("session/new" in t for t in texts)

        # Shared command /mode plan switches runtime mode and emits mode+config updates.
        conn.frames.clear()
        res_mode = await session.prompt("/mode plan")
        assert res_mode == {"stopReason": "end_turn"}
        assert session.runtime.mode == "plan"
        kinds = [u["sessionUpdate"] for u in conn.updates]
        assert "current_mode_update" in kinds
        assert "config_option_update" in kinds
    finally:
        await session.close()


async def test_acp_single_turn_goal_runs_to_completion(app_env, tmp_path):
    from zenagent.app.goal.state import GoalLimits, GoalVerdict

    class TwoTurnVerifier:
        def __init__(self) -> None:
            self.calls = 0

        async def verify(self, goal, ctx):
            self.calls += 1
            if self.calls >= 2:
                return GoalVerdict(verdict="met", reason="verified")
            return GoalVerdict(verdict="not_met", reason="keep going")

    conn = FakeAcpConnection()
    prepared = await prepare(
        RuntimeOptions(
            root=tmp_path,
            mode="auto",
            profile=AgentProfile(mcp=False, skills=False, templates=False),
        ),
        stream_fn=scripted_stream(
            [("text", "step 1 done"), ("end", "stop")],
            [("text", "all done"), ("end", "stop")],
        ),
        allow_missing_key=True,
    )
    prepared.runtime.goal.configure(limits=GoalLimits(), verifier=TwoTurnVerifier())
    session = AcpSession("s-goal", tmp_path, prepared, conn)
    try:
        res = await session.prompt("/goal ship wave 4")
        assert res["stopReason"] == "end_turn"
        snap = session.runtime.goal.snapshot()
        assert snap is not None
        assert snap.status == "complete"
        assert snap.turns_used == 2
        all_text = "".join(
            u["content"]["text"]
            for u in conn.updates
            if u.get("sessionUpdate") == "agent_message_chunk"
        )
        assert "step 1 done" in all_text
        assert "all done" in all_text
        assert "[goal complete: 2 turn(s)]" in all_text
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# 2. session/list, session/resume, session/fork
# ---------------------------------------------------------------------------


async def test_session_list_resume_and_fork(app_env, tmp_path):
    conn = FakeAcpConnection()

    async def factory(cwd: Path, resume: Path | None = None):
        return await prepare(
            RuntimeOptions(
                root=cwd,
                mode="ask",
                resume=resume,
                profile=AgentProfile(mcp=False, skills=False, templates=False),
            ),
            stream_fn=_usage_stream("hello from acp", inp=15, out=7),
            allow_missing_key=True,
        )

    agent = AcpAgent(conn, factory)
    try:
        init = await agent.handle_request("initialize", {"protocolVersion": 1})
        assert "list" in init["agentCapabilities"]["sessionCapabilities"]
        assert "resume" in init["agentCapabilities"]["sessionCapabilities"]
        assert "fork" in init["agentCapabilities"]["sessionCapabilities"]

        new = await agent.handle_request(
            "session/new", {"cwd": str(tmp_path), "mcpServers": []}
        )
        sid = new["sessionId"]
        # Let call_soon emit available_commands_update
        await asyncio.sleep(0)
        assert any(
            u.get("sessionUpdate") == "available_commands_update" for u in conn.updates
        )

        # Prompt returns usage when non-zero
        prompt_res = await agent.handle_request(
            "session/prompt",
            {"sessionId": sid, "prompt": [{"type": "text", "text": "hi"}]},
        )
        assert prompt_res["stopReason"] == "end_turn"
        assert prompt_res["usage"]["inputTokens"] == 15
        assert prompt_res["usage"]["outputTokens"] == 7
        assert prompt_res["usage"]["totalTokens"] == 22

        await agent.handle_request("session/close", {"sessionId": sid})

        # session/list discovers the saved session
        listed = await agent.handle_request("session/list", {"cwd": str(tmp_path)})
        assert any(s["sessionId"] == sid for s in listed["sessions"])

        # session/resume reopens WITHOUT replaying transcript chunks
        conn.frames.clear()
        resumed = await agent.handle_request(
            "session/resume", {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []}
        )
        assert resumed["modes"]["currentModeId"] == "ask"
        replay_chunks = [
            u
            for u in conn.updates
            if u.get("sessionUpdate") in ("user_message_chunk", "agent_message_chunk")
        ]
        assert replay_chunks == []

        # session/fork creates a new independent session id
        forked = await agent.handle_request(
            "session/fork", {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []}
        )
        assert forked["sessionId"] != sid
        assert forked["sessionId"] in agent.sessions
    finally:
        await agent.close()


# ---------------------------------------------------------------------------
# 3. ask -> elicitation/create
# ---------------------------------------------------------------------------


async def test_ask_bridges_to_elicitation_when_supported(app_env, tmp_path):
    conn = FakeAcpConnection(
        elicitation_response={
            "action": "accept",
            "content": {
                "lang": "Python",
                "lang_custom": "3.13+",
                "tags": ["fast", "typed"],
            },
        }
    )
    prepared = await prepare(
        RuntimeOptions(
            root=tmp_path,
            mode="auto",
            profile=AgentProfile(mcp=False, skills=False, templates=False),
        ),
        stream_fn=text_stream("ok"),
        allow_missing_key=True,
    )
    session = AcpSession(
        "s-elicit",
        tmp_path,
        prepared,
        conn,
        client_capabilities={"elicitation": {"form": {}}},
    )
    try:
        assert session.runtime.ask_handler is not None
        ask_tool = next(t for t in session.runtime.agent.tools if t.name == "ask")
        result = await ask_tool.execute(
            "call-ask",
            {
                "questions": [
                    {
                        "id": "lang",
                        "question": "Pick a language",
                        "options": [{"label": "Python"}, {"label": "Rust"}],
                        "recommended": "Python",
                    },
                    {
                        "id": "tags",
                        "question": "Pick tags",
                        "multi": True,
                        "options": [
                            {"label": "fast"},
                            {"label": "typed"},
                            {"label": "minimal"},
                        ],
                    },
                ]
            },
            None,
        )
        assert not result.is_error
        assert any(method == "elicitation/create" for method, _ in conn.requests)
        assert any(
            method == "elicitation/create" and kwargs.get("scope") == "s-elicit"
            for (method, _), kwargs in zip(conn.requests, conn.request_kwargs)
        )
        answers = result.details["answers"]
        assert answers[0] == {"id": "lang", "selected": ["Python"], "custom": "3.13+"}
        assert answers[1] == {"id": "tags", "selected": ["fast", "typed"]}
    finally:
        await session.close()


async def test_ask_degrades_when_client_lacks_elicitation(app_env, tmp_path):
    conn = FakeAcpConnection()
    prepared = await prepare(
        RuntimeOptions(
            root=tmp_path,
            mode="auto",
            profile=AgentProfile(mcp=False, skills=False, templates=False),
        ),
        stream_fn=text_stream("ok"),
        allow_missing_key=True,
    )
    session = AcpSession("s-no-elicit", tmp_path, prepared, conn, client_capabilities={})
    try:
        assert session.runtime.ask_handler is None
        ask_tool = next(t for t in session.runtime.agent.tools if t.name == "ask")
        result = await ask_tool.execute(
            "call-ask",
            {
                "questions": [
                    {
                        "id": "q1",
                        "question": "Continue?",
                        "options": [{"label": "Yes"}, {"label": "No"}],
                    }
                ]
            },
            None,
        )
        assert result.details.get("available") is False
        assert conn.requests == []
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# 4. Tool diff block, full replay, and subagent progress
# ---------------------------------------------------------------------------


async def test_write_file_emits_acp_diff_block(app_env, tmp_path):
    conn = FakeAcpConnection()
    prepared = await prepare(
        RuntimeOptions(
            root=tmp_path,
            mode="auto",
            profile=AgentProfile(mcp=False, skills=False, templates=False),
        ),
        stream_fn=scripted_stream(
            [
                ("tool", ("c1", "write_file", {"path": "hello.txt", "content": "world\n"})),
                ("end", "tool_use"),
            ],
            [("text", "done"), ("end", "stop")],
        ),
        allow_missing_key=True,
    )
    session = AcpSession("s-diff", tmp_path, prepared, conn)
    try:
        await session.prompt("write hello.txt")
        diff_blocks = [
            block
            for u in conn.updates
            if u.get("sessionUpdate") == "tool_call_update"
            for block in u.get("content", [])
            if block.get("type") == "diff"
        ]
        assert len(diff_blocks) == 1
        assert diff_blocks[0]["path"].endswith("hello.txt")
        assert diff_blocks[0]["oldText"] is None
        assert diff_blocks[0]["newText"] == "world\n"
    finally:
        await session.close()


async def test_full_replay_includes_thoughts_tools_and_images(app_env, tmp_path):
    from zenagent.agent.session import Session

    path = tmp_path / "replay.jsonl"
    store = Session(path)
    await store.append(
        UserMessage(
            content=[
                TextContent(text="inspect this"),
                ImageContent(data="AAAA", mime_type="image/png"),
            ],
            timestamp=0,
        )
    )
    await store.append(
        AssistantMessage(
            content=[
                ThinkingContent(thinking="let me check"),
                ToolCall(id="tc-1", name="read_file", arguments={"path": "a.py"}),
                TextContent(text="all good"),
            ],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="stop",
            timestamp=0,
        )
    )
    await store.append(
        ToolResultMessage(
            tool_call_id="tc-1",
            tool_name="read_file",
            content=[TextContent(text="print(1)")],
            is_error=False,
            timestamp=0,
        )
    )
    updates = replay_updates(path, tmp_path)
    kinds = [u["sessionUpdate"] for u in updates]
    assert "user_message_chunk" in kinds
    assert "agent_thought_chunk" in kinds
    assert "tool_call" in kinds
    assert "tool_call_update" in kinds
    assert "agent_message_chunk" in kinds
    assert any(
        u.get("sessionUpdate") == "user_message_chunk"
        and u["content"].get("type") == "image"
        for u in updates
    )


async def test_subagent_observer_emits_nested_tool_call_updates(app_env, tmp_path):
    conn = FakeAcpConnection()
    prepared = await prepare(
        RuntimeOptions(
            root=tmp_path,
            mode="ask",
            profile=AgentProfile(mcp=False, skills=False, templates=False),
        ),
        stream_fn=text_stream("ok"),
        allow_missing_key=True,
    )
    session = AcpSession("s-sub", tmp_path, prepared, conn)
    try:
        obs = session.runtime.subagent_observer
        assert obs is not None
        obs("parent-call-1", "start", {"name": "researcher", "model": "m1"})
        obs("parent-call-1", "end", {"status": "ok", "turns": 2})
        tool_updates = [
            u for u in conn.updates if u.get("sessionUpdate") == "tool_call_update"
        ]
        assert len(tool_updates) == 2
        assert tool_updates[0]["toolCallId"] == "parent-call-1"
        assert "researcher" in tool_updates[0]["content"][0]["content"]["text"]
        assert "2 turn(s)" in tool_updates[1]["content"][0]["content"]["text"]
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# 5. mcpServers negotiation & sandbox configOption
# ---------------------------------------------------------------------------


def test_parse_acp_mcp_servers_supports_stdio_and_http_skips_sse():
    configs, warnings = parse_acp_mcp_servers(
        [
            {
                "name": "fs",
                "command": "npx",
                "args": ["-y", "server-fs"],
                "env": [{"name": "FOO", "value": "bar"}],
            },
            {
                "type": "http",
                "name": "remote",
                "url": "https://example.com/mcp",
                "headers": [{"name": "Authorization", "value": "Bearer tok"}],
            },
            {
                "type": "sse",
                "name": "legacy",
                "url": "https://example.com/sse",
            },
        ]
    )
    assert set(configs) == {"fs", "remote"}
    assert configs["fs"].command == ["npx", "-y", "server-fs"]
    assert configs["fs"].env == {"FOO": "bar"}
    assert configs["remote"].url == "https://example.com/mcp"
    assert configs["remote"].headers == {"Authorization": "Bearer tok"}
    assert any("sse" in w for w in warnings)


async def test_attach_session_mcp_respects_no_mcp(app_env, tmp_path):
    prepared = await prepare(
        RuntimeOptions(
            root=tmp_path,
            mode="ask",
            profile=AgentProfile(mcp=False, skills=False, templates=False),
        ),
        stream_fn=text_stream("ok"),
        allow_missing_key=True,
    )
    try:
        warnings = await attach_session_mcp(
            prepared.runtime,
            [{"name": "fs", "command": "echo", "args": ["hi"]}],
        )
        assert warnings == []
        assert prepared.runtime.mcp is None
    finally:
        await prepared.runtime.close()


async def test_sandbox_config_option_reads_writes_and_respects_env_lock(
    app_env, tmp_path, monkeypatch
):
    conn = FakeAcpConnection()
    prepared = await prepare(
        RuntimeOptions(
            root=tmp_path,
            mode="ask",
            profile=AgentProfile(mcp=False, skills=False, templates=False),
        ),
        stream_fn=text_stream("ok"),
        allow_missing_key=True,
    )
    session = AcpSession("s-sbx", tmp_path, prepared, conn)
    try:
        opts = session.config_options()
        sbx = next(o for o in opts if o["id"] == "sandbox")
        assert sbx["currentValue"] == "auto"

        updated = session.set_config_option("sandbox", "off")
        assert next(o for o in updated if o["id"] == "sandbox")["currentValue"] == "off"

        monkeypatch.setenv("ZENAGENT_SANDBOX", "on")
        with pytest.raises(RpcError):
            session.set_config_option("sandbox", "off")
    finally:
        await session.close()
