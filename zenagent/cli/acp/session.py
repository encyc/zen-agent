"""One ACP session: a prepared ZenAgent runtime plus its prompt turn.

The session is the only place that knows both event vocabularies. It subscribes
to the agent stream, projects it to ACP ``session/update`` notifications, and
answers permission requests through the existing broker.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

from zenagent.acp.jsonrpc import INVALID_PARAMS, RpcError
from zenagent.app.bootstrap import PreparedFrontend
from zenagent.cli.acp.mapper import (
    content_blocks,
    plan_update,
    stop_reason,
    tool_kind,
    tool_locations,
    tool_title,
)
from zenagent.cli.acp.permissions import ask_permission
from zenagent.events import AgentEvent
from zenagent.types import AssistantMessage, ImageContent, TextContent


class AcpSession:
    def __init__(
        self,
        session_id: str,
        cwd: Path,
        prepared: PreparedFrontend,
        connection,
    ) -> None:
        self.session_id = session_id
        self.cwd = cwd
        self.prepared = prepared
        self.connection = connection
        self.runtime = prepared.runtime
        self.broker = prepared.broker
        chat = prepared.chat
        if chat is None:
            raise RuntimeError("ACP sessions need the view stack (ChatController)")
        self.chat = chat
        self._prompt_lock = asyncio.Lock()
        self._agent_end = asyncio.Event()
        self._termination: str | None = None
        self._cancel_requested = False
        self._prompt_active = False
        self._closed = False
        self._announced: set[str] = set()
        self._streamed_text = ""
        self._unsubscribe = self.runtime.agent.subscribe(self._on_event)
        self.broker.set_confirm(self._confirm)

    # -- prompt lifecycle ---------------------------------------------------

    async def prompt(
        self, text: str, images: list[ImageContent] | None = None
    ) -> dict:
        async with self._prompt_lock:
            if self._closed:
                raise RpcError(-32000, "session closed")
            if self.chat.busy:
                raise RpcError(-32000, "session busy")
            self._agent_end.clear()
            self._termination = None
            self._prompt_active = True
            try:
                await self.chat.submit(text, images=images)
                await self._agent_end.wait()
                await self.chat.wait_for_idle()
                return {"stopReason": stop_reason(self._termination)}
            finally:
                self._prompt_active = False
                self._cancel_requested = False

    def cancel(self) -> None:
        if not self._prompt_active:
            return
        self._cancel_requested = True
        # A permission dialog still waiting on the client would otherwise keep
        # the tool call (and the turn) alive after the user pressed stop.
        cancel_pending = getattr(self.connection, "cancel_pending", None)
        if cancel_pending is not None:
            cancel_pending()
        self.chat.abort()

    def set_mode(self, mode_id: str) -> None:
        try:
            self.runtime.set_mode(mode_id)
        except ValueError as exc:
            raise RpcError(INVALID_PARAMS, str(exc)) from exc
        self._emit(
            {
                "sessionUpdate": "current_mode_update",
                "currentModeId": self.runtime.mode,
            }
        )

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.cancel()
        self._unsubscribe()
        self.broker.set_confirm(None)
        self.chat.abort()
        async with self._prompt_lock:
            await self.chat.wait_for_idle()
            await self.runtime.close()

    # -- permission bridge --------------------------------------------------

    async def _confirm(self, tool_name, arguments, verdict):
        call = self.broker.current_tool_call
        tool_call_id = call.id if call is not None else f"perm-{uuid.uuid4().hex}"
        self.announce_tool_call(tool_call_id, tool_name, arguments, status="pending")
        return await ask_permission(
            self.connection,
            session_id=self.session_id,
            cwd=self.cwd,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            arguments=arguments,
            verdict=verdict,
        )

    def announce_tool_call(
        self,
        tool_call_id: str,
        name: str,
        arguments: dict,
        *,
        status: str = "pending",
    ) -> None:
        """Emit ``tool_call`` once, then ``tool_call_update`` for later states."""
        update = {
            "sessionUpdate": "tool_call",
            "toolCallId": tool_call_id,
            "title": tool_title(name, arguments),
            "kind": tool_kind(name),
            "status": status,
            "rawInput": arguments,
        }
        locations = tool_locations(name, arguments, self.cwd)
        if locations:
            update["locations"] = locations
        if tool_call_id in self._announced:
            update["sessionUpdate"] = "tool_call_update"
        else:
            self._announced.add(tool_call_id)
        self._emit(update)

    # -- event projection ---------------------------------------------------

    def _on_event(self, event: AgentEvent) -> None:
        if event.type == "message_start" and isinstance(
            event.message, AssistantMessage
        ):
            self._streamed_text = ""
        elif event.type == "message_update":
            self._on_message_update(event)
        elif event.type == "message_end" and isinstance(
            event.message, AssistantMessage
        ):
            self._flush_message_end(event.message)
        elif event.type == "tool_execution_start":
            self.announce_tool_call(
                str(event.tool_call_id),
                str(event.tool_name),
                event.args or {},
                status="in_progress",
            )
        elif event.type == "tool_execution_update":
            self._on_tool_update(event)
        elif event.type == "tool_execution_end":
            self._on_tool_end(event)
        elif event.type == "agent_end":
            self._termination = event.termination
            self._agent_end.set()

    def _on_message_update(self, event: AgentEvent) -> None:
        assistant = event.assistant_event
        if assistant is None:
            return
        delta = assistant.delta
        if assistant.type == "text_delta" and delta:
            self._streamed_text += delta
            self._emit(
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": delta},
                }
            )
        elif assistant.type == "thinking_delta" and delta:
            self._emit(
                {
                    "sessionUpdate": "agent_thought_chunk",
                    "content": {"type": "text", "text": delta},
                }
            )

    def _flush_message_end(self, message: AssistantMessage) -> None:
        """Emit text a provider only sent in the terminal message."""
        full = "".join(
            block.text for block in message.content if isinstance(block, TextContent)
        )
        if full and full.startswith(self._streamed_text) and len(full) > len(
            self._streamed_text
        ):
            suffix = full[len(self._streamed_text) :]
            self._emit(
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": suffix},
                }
            )
        elif full and not self._streamed_text:
            self._emit(
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": full},
                }
            )
        self._streamed_text = ""

    def _on_tool_update(self, event: AgentEvent) -> None:
        update: dict = {
            "sessionUpdate": "tool_call_update",
            "toolCallId": str(event.tool_call_id),
            "status": "in_progress",
        }
        blocks = content_blocks(event.partial_result)
        if blocks:
            update["content"] = blocks
        self._emit(update)

    def _on_tool_end(self, event: AgentEvent) -> None:
        update: dict = {
            "sessionUpdate": "tool_call_update",
            "toolCallId": str(event.tool_call_id),
            "status": "failed" if event.is_error else "completed",
        }
        blocks = content_blocks(event.result)
        if blocks:
            update["content"] = blocks
        self._emit(update)
        if event.tool_name == "todo":
            plan = plan_update(event.result)
            if plan is not None:
                self._emit(plan)

    def _emit(self, update: dict) -> None:
        self.connection.notify(
            "session/update", {"sessionId": self.session_id, "update": update}
        )


__all__ = ["AcpSession"]
