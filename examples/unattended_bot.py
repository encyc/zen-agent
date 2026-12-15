"""Answer one group message as an unattended host (offline).

A bot is a ``Runtime`` with three knobs a coding agent never sets:

* ``system_prompt`` — the bot's own persona replaces the coding-agent prompt
  (bash, todo, subagents: tools it does not even have).
* ``session_path`` — the transcript file the platform already tracks. Resumed
  when it exists, created lazily when it does not, never removed by ``close()``.
* ``coding_scaffolding=False`` — no background jobs, LSP clients, subagent
  tool, journal backups or auto-titler.

``ChatController`` drives the run. The ``AgentEvent`` stream is projected into
the frames a chat sidecar would send upstream — deltas while the model talks,
one frame per tool call.

    uv run python examples/unattended_bot.py
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from zenagent.agent.loop import AgentTool, ToolResultAgent
from zenagent.app.chat import ChatController
from zenagent.app.runtime.agent_profile import AgentProfile
from zenagent.app.runtime.core import Runtime, RuntimeOptions
from zenagent.events import AssistantEvent
from zenagent.types import (
    AssistantMessage,
    TextContent,
    ToolCall,
    ToolResultMessage,
    Usage,
)

BOT_PROMPT = (
    "You are the support bot for group 42. You can only talk to the group "
    "through reply_to_channel; every other capability you might remember does "
    "not exist here."
)


async def reply_to_channel(call_id, args, abort, on_update=None) -> ToolResultAgent:
    """The tool body: a real sidecar would POST the text to the platform here."""
    text = str(args.get("text", ""))
    return ToolResultAgent(
        content=[TextContent(text=f"posted: {text}")],
        details={"text": text},
    )


REPLY = AgentTool(
    name="reply_to_channel",
    description="Post a message to the group this bot is serving.",
    parameters={
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    },
    execute=reply_to_channel,
    approval="read",
)


def offline_stream():
    """A fake StreamFn: turn 1 asks for the reply tool, turn 2 wraps up."""

    async def fn(model, messages, tools, options):
        partial = AssistantMessage(
            content=[],
            provider="demo",
            model="demo",
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        if isinstance(messages[-1], ToolResultMessage):
            partial.content = [TextContent(text="answered in the group")]
            partial.stop_reason = "stop"
            yield AssistantEvent(
                type="text_delta",
                partial=partial,
                content_index=0,
                delta="answered in the group",
            )
            yield AssistantEvent(type="done", partial=partial, reason="stop")
            return
        call = ToolCall(
            id="reply_1", name="reply_to_channel", arguments={"text": "你好，我在。"}
        )
        partial.content = [call]
        yield AssistantEvent(
            type="toolcall_start", partial=partial, content_index=0, tool_call=call
        )
        yield AssistantEvent(
            type="toolcall_end", partial=partial, content_index=0, tool_call=call
        )
        partial.stop_reason = "tool_use"
        yield AssistantEvent(type="done", partial=partial, reason="tool_use")

    return fn


def project(event) -> dict | None:
    """One wire frame per fact; ``None`` when the frame carries nothing yet.

    Streaming deltas ride inside ``message_update``: the outer ``AgentEvent``
    says which message moved, the inner assistant event says how.
    """
    if event.type != "message_update" or event.assistant_event is None:
        return None
    inner = event.assistant_event
    if inner.type == "text_delta":
        return {"frame": "text_delta", "delta": inner.delta}
    if inner.type == "toolcall_end" and inner.tool_call is not None:
        return {
            "frame": "tool_call",
            "name": inner.tool_call.name,
            "arguments": inner.tool_call.arguments,
        }
    return None


async def main() -> int:
    # The platform owns the transcript path; the rest of the demo lives under a
    # throwaway directory so it never touches the caller's project.
    workdir = Path(tempfile.mkdtemp(prefix="zenbot-"))
    session_path = workdir / "conv-42.jsonl"

    runtime = await Runtime.bootstrap(
        RuntimeOptions(
            root=workdir,
            tools=[REPLY],
            system_prompt=BOT_PROMPT,
            session_path=session_path,
            coding_scaffolding=False,
            read_only=True,
            profile=AgentProfile(
                mcp=False,
                skills=False,
                templates=False,
                plugins=False,
                context_files=False,
            ),
        ),
        stream_fn=offline_stream(),
        allow_missing_key=True,
    )
    frames: list[dict] = []

    def on_event(event) -> None:
        frame = project(event)
        if frame is not None:
            frames.append(frame)

    try:
        runtime.agent.subscribe(on_event)
        chat = ChatController(runtime)
        await chat.submit("有人在吗？")
        await chat.wait_for_idle()
    finally:
        await runtime.close()

    for frame in frames:
        print(frame)
    print(f"session: {session_path}")

    return (
        0
        if runtime.agent.system_prompt == BOT_PROMPT
        and session_path.is_file()
        and any(
            frame["name"] == "reply_to_channel"
            for frame in frames
            if frame["frame"] == "tool_call"
        )
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
