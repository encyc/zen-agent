"""Full ACP history replay for ``session/load``.

Projects stored transcript messages (user text/images, assistant thoughts,
assistant prose, and historical tool calls + results) into ACP ``session/update``
payloads.
"""

from __future__ import annotations

from pathlib import Path

from zenagent.app.sessions import records
from zenagent.cli.acp.mapper import (
    content_blocks,
    tool_kind,
    tool_locations,
    tool_title,
)
from zenagent.types import (
    AssistantMessage,
    ImageContent,
    TextContent,
    ThinkingContent,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)

__all__ = ["replay_updates"]


def _user_updates(message: UserMessage) -> list[dict]:
    content = message.content
    if isinstance(content, str):
        return (
            [
                {
                    "sessionUpdate": "user_message_chunk",
                    "content": {"type": "text", "text": content},
                }
            ]
            if content
            else []
        )
    updates: list[dict] = []
    for block in content:
        if isinstance(block, TextContent) and block.text:
            updates.append(
                {
                    "sessionUpdate": "user_message_chunk",
                    "content": {"type": "text", "text": block.text},
                }
            )
        elif isinstance(block, ImageContent):
            updates.append(
                {
                    "sessionUpdate": "user_message_chunk",
                    "content": {
                        "type": "image",
                        "data": block.data,
                        "mimeType": block.mime_type,
                    },
                }
            )
    return updates


def _assistant_updates(
    message: AssistantMessage,
    cwd: Path,
    result_errors: dict[str, bool],
) -> list[dict]:
    updates: list[dict] = []
    for block in message.content:
        if isinstance(block, ThinkingContent) and block.thinking:
            updates.append(
                {
                    "sessionUpdate": "agent_thought_chunk",
                    "content": {"type": "text", "text": block.thinking},
                }
            )
        elif isinstance(block, TextContent) and block.text:
            updates.append(
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": block.text},
                }
            )
        elif isinstance(block, ToolCall):
            args = block.arguments if isinstance(block.arguments, dict) else {}
            failed = result_errors.get(block.id, False)
            payload: dict = {
                "sessionUpdate": "tool_call",
                "toolCallId": block.id,
                "title": tool_title(block.name, args),
                "kind": tool_kind(block.name),
                "status": "failed" if failed else "completed",
                "rawInput": args,
            }
            locations = tool_locations(block.name, args, cwd)
            if locations:
                payload["locations"] = locations
            updates.append(payload)
    return updates


def _tool_result_updates(message: ToolResultMessage) -> list[dict]:
    payload: dict = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": message.tool_call_id,
        "status": "failed" if message.is_error else "completed",
    }
    blocks = content_blocks(message)
    if blocks:
        payload["content"] = blocks
    return [payload]


def replay_updates(path: Path, cwd: Path) -> list[dict]:
    """Project a stored JSONL transcript into ACP ``session/update`` dicts."""
    try:
        history = records.open_session(path).load()
    except OSError:
        return []
    result_errors = {
        msg.tool_call_id: bool(msg.is_error)
        for msg in history
        if isinstance(msg, ToolResultMessage)
    }
    updates: list[dict] = []
    for message in history:
        if isinstance(message, UserMessage):
            updates.extend(_user_updates(message))
        elif isinstance(message, AssistantMessage):
            updates.extend(_assistant_updates(message, cwd, result_errors))
        elif isinstance(message, ToolResultMessage):
            updates.extend(_tool_result_updates(message))
    return updates
