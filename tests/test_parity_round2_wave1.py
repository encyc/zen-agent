"""Round 2 Wave 1 parity tests: ACP /swarm filter and non-idle-wakeup boundaries."""

from __future__ import annotations

from pathlib import Path

from conftest import text_stream

from zenagent.app.runtime.bootstrap import prepare
from zenagent.app.runtime.core import RuntimeOptions
from zenagent.cli.acp.commands import (
    UNSUPPORTED_ACP_COMMANDS,
    available_commands,
    handle_slash_prompt,
)
from zenagent.cli.acp.session import AcpSession


class _FakeConnection:
    def __init__(self) -> None:
        self.frames: list[dict] = []

    def notify(self, method: str, params: dict) -> None:
        self.frames.append({"method": method, "params": params})

    async def request(self, method: str, params: dict, **kwargs) -> dict:
        return {"outcome": {"outcome": "selected", "optionId": "allow_once"}}

    @property
    def text(self) -> str:
        chunks = [
            f["params"]["update"]["content"]["text"]
            for f in self.frames
            if f.get("method") == "session/update"
            and f["params"]["update"].get("sessionUpdate") == "agent_message_chunk"
        ]
        return "".join(chunks)


async def test_acp_filters_swarm_from_available_commands_and_intercepts_manual_input(
    tmp_path: Path,
) -> None:
    assert "swarm" in UNSUPPORTED_ACP_COMMANDS
    prepared = await prepare(
        RuntimeOptions(
            root=str(tmp_path),
            mcp_servers=False,
            api_key="test-key",
        ),
        stream_fn=text_stream("unused"),
        assume_yes=True,
    )
    try:
        names = {c["name"] for c in available_commands(prepared)}
        assert "swarm" not in names

        conn = _FakeConnection()
        session = AcpSession("s1", str(tmp_path), prepared, conn)
        outcome = await handle_slash_prompt(session, "/swarm status")
        assert outcome.handled is True
        assert outcome.response == {"stopReason": "end_turn"}
        assert "swarm" in conn.text.lower()
        assert "desktop" in conn.text.lower() or "tui" in conn.text.lower()
    finally:
        await prepared.runtime.close()


async def test_headless_views_false_never_wakes_on_background_job(
    tmp_path: Path,
) -> None:
    calls = 0

    async def counting_stream(model, messages, tools, options):
        nonlocal calls
        calls += 1
        async for ev in text_stream("ok")(model, messages, tools, options):
            yield ev

    prepared = await prepare(
        RuntimeOptions(
            root=str(tmp_path),
            mcp_servers=False,
            api_key="test-key",
        ),
        stream_fn=counting_stream,
        assume_yes=True,
        views=False,
    )
    try:
        assert prepared.chat is None
        assert calls == 0
    finally:
        await prepared.runtime.close()


async def test_acp_background_wakeup_false_skips_idle_wakeup_but_keeps_active_turn_drain(
    tmp_path: Path, monkeypatch
) -> None:
    from zenagent.tools.jobs import get_job_manager

    calls = 0

    async def counting_stream(model, messages, tools, options):
        nonlocal calls
        calls += 1
        async for ev in text_stream("ok")(model, messages, tools, options):
            yield ev

    prepared = await prepare(
        RuntimeOptions(
            root=str(tmp_path),
            mcp_servers=False,
            api_key="test-key",
        ),
        stream_fn=counting_stream,
        assume_yes=True,
        background_wakeup=False,
    )
    try:
        assert prepared.chat is not None
        # Firing job finish hook while idle must NOT start an unsolicited LLM turn
        jm = get_job_manager()
        job = await jm.start("echo done", cwd=str(tmp_path))
        await jm.wait(job.id, timeout_s=5.0)
        assert calls == 0

        # Active turn still works and drains normally
        await prepared.chat.submit("hello")
        await prepared.chat.wait_for_idle()
        assert calls == 1
    finally:
        await prepared.runtime.close()
