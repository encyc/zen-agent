"""One ACP session: a prepared ZenAgent runtime plus its prompt turn.

The session is the only place that knows both event vocabularies. It subscribes
to the agent stream, projects it to ACP ``session/update`` notifications, and
answers permission requests through the existing broker.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from pathlib import Path

from zenagent import settings
from zenagent.acp.jsonrpc import INVALID_PARAMS, RpcError
from zenagent.app.runtime.bootstrap import PreparedFrontend
from zenagent.app.views import usage_total
from zenagent.cli.acp.commands import available_commands, handle_slash_prompt
from zenagent.cli.acp.elicitation import (
    build_elicitation_handler,
    supports_elicitation,
)
from zenagent.cli.acp.mapper import (
    MODES,
    SANDBOX_CHOICES,
    THINKING_CHOICES,
    content_blocks,
    model_choice_label,
    plan_update,
    select_option,
    stop_reason,
    tool_kind,
    tool_locations,
    tool_title,
    turn_usage,
)
from zenagent.cli.acp.permissions import ask_permission
from zenagent.events import AgentEvent
from zenagent.providers.catalog import model_ref
from zenagent.tools.sandbox import configured_sandbox_mode
from zenagent.types import AssistantMessage, ImageContent, TextContent


class AcpSession:
    def __init__(
        self,
        session_id: str,
        cwd: Path,
        prepared: PreparedFrontend,
        connection,
        *,
        client_capabilities: dict | None = None,
    ) -> None:
        self.session_id = session_id
        self.cwd = cwd
        self.prepared = prepared
        self.connection = connection
        self.client_capabilities = dict(client_capabilities or {})
        self.runtime = prepared.runtime
        self.broker = prepared.broker
        chat = prepared.chat
        if chat is None:
            raise RuntimeError("ACP sessions need the view stack (ChatController)")
        self.chat = chat
        services = prepared.services
        if services is None:
            raise RuntimeError("ACP sessions need the service stack (ModelManager)")
        self.services = services
        self._prompt_lock = asyncio.Lock()
        self._agent_end = asyncio.Event()
        self._termination: str | None = None
        self._termination_detail: str | None = None
        self._cancel_requested = False
        self._prompt_active = False
        self._closed = False
        self._announced: set[str] = set()
        self._streamed_text = ""
        self._unsubscribe = self.runtime.agent.subscribe(self._on_event)
        self.broker.set_confirm(self._confirm)
        if supports_elicitation(self.client_capabilities):
            self.runtime.ask_handler = build_elicitation_handler(
                self.connection, self.session_id
            )
        self.runtime.subagent_observer = self._on_subagent_event

    def emit_available_commands(self) -> None:
        """Send ``available_commands_update`` for this session."""
        if self._closed:
            return
        self._emit(
            {
                "sessionUpdate": "available_commands_update",
                "availableCommands": available_commands(self.prepared),
            }
        )

    def emit_replay_update(self, update: dict) -> None:
        """Replay one pre-built ACP ``session/update`` payload."""
        self._emit(update)

    def emit_replay(self, role: str, text: str) -> None:
        """Replay one stored message, as ACP's session/load expects before it answers."""
        kind = "user_message_chunk" if role == "user" else "agent_message_chunk"
        self._emit({"sessionUpdate": kind, "content": {"type": "text", "text": text}})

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
            self._termination_detail = None
            self._prompt_active = True
            before_usage = usage_total(self.runtime.agent.messages)
            try:
                outcome = await handle_slash_prompt(self, text, images=images)
                if outcome.handled:
                    response = dict(outcome.response or {"stopReason": "end_turn"})
                    usage = turn_usage(
                        before_usage, usage_total(self.runtime.agent.messages)
                    )
                    if usage is not None:
                        response["usage"] = usage
                    return response
                await self.chat.submit(outcome.prompt_text, images=images)
                await self._agent_end.wait()
                await self.chat.wait_for_idle()
                # Read the failure *after* the turn settled: the chat
                # controller writes last_error in its own finally, which runs
                # after agent_end is emitted, so reading it inside the event
                # listener would always see the empty pre-run value.
                self._flush_run_failure(self._termination)
                response = {"stopReason": stop_reason(self._termination)}
                usage = turn_usage(
                    before_usage, usage_total(self.runtime.agent.messages)
                )
                if usage is not None:
                    response["usage"] = usage
                return response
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
            cancel_pending(scope=self.session_id)
        self.chat.abort()
        self.runtime.agent.abort()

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
        self._emit(
            {
                "sessionUpdate": "config_option_update",
                "configOptions": self.config_options(),
            }
        )

    # -- config options (model / thinking / mode) ---------------------------

    def config_options(self) -> list[dict]:
        """The full selector set, re-derived from live state.

        Clients re-render from this every time it is sent, so it is built from
        the runtime rather than cached: a model switch changes both the current
        model row and whether thinking is available at all.
        """
        models = self.services.models
        current_ref = models.current_ref()
        model_choices = []
        for entry in models.entries():
            if not entry.available:
                continue
            ref = f"{entry.provider}/{entry.id}"
            model_choices.append((ref, model_choice_label(entry.provider, entry.id, entry)))
        options = [
            select_option(
                "model",
                "Model",
                "model",
                current_ref,
                model_choices,
                description="Which catalog model answers. Names are provider/model-id.",
            )
        ]
        # Thinking is only meaningful for a reasoning model; offering the
        # selector for a model that cannot think would be a dead control.
        # No model selected (a model-less boot): no thinking selector either.
        selected = self.runtime.agent.model
        if selected is not None and selected.reasoning:
            options.append(
                select_option(
                    "thinking",
                    "Thinking",
                    "thought_level",
                    self.runtime.agent.thinking or "off",
                    [(level, level) for level in THINKING_CHOICES],
                    description="Reasoning effort; off sends no thinking budget.",
                )
            )
        options.append(
            select_option(
                "mode",
                "Mode",
                "mode",
                self.runtime.mode,
                [(mode, mode) for mode in MODES],
                description="plan reads only, ask confirms writes, auto does not.",
            )
        )
        sandbox_override = os.environ.get("ZENAGENT_SANDBOX") or getattr(
            getattr(self.runtime, "_options", None), "sandbox_mode", None
        )
        current_sandbox = (
            str(sandbox_override).strip().lower()
            if sandbox_override
            else str(configured_sandbox_mode())
        )
        if current_sandbox not in SANDBOX_CHOICES:
            current_sandbox = "auto"
        options.append(
            select_option(
                "sandbox",
                "Sandbox",
                "sandbox",
                current_sandbox,
                [(choice, choice) for choice in SANDBOX_CHOICES],
                description="OS filesystem/network sandbox mode for bash commands.",
            )
        )
        return options

    def set_config_option(self, config_id: str, value: str) -> list[dict]:
        """Apply one selector change and return the refreshed option set."""
        if config_id == "model":
            switch = self.services.models.switch(value)
            if not switch.ok:
                raise RpcError(
                    INVALID_PARAMS,
                    switch.reason or f"cannot switch to model {value!r}",
                )
        elif config_id == "thinking":
            if value not in THINKING_CHOICES:
                raise RpcError(INVALID_PARAMS, f"unknown thinking level {value!r}")
            selected = self.runtime.agent.model
            if selected is None or not selected.reasoning:
                label = model_ref(selected) if selected is not None else "no model"
                raise RpcError(INVALID_PARAMS, f"{label} cannot think")
            self.runtime.agent.thinking = None if value == "off" else value
        elif config_id == "mode":
            try:
                self.runtime.set_mode(value)
            except ValueError as exc:
                raise RpcError(INVALID_PARAMS, str(exc)) from exc
            self._emit(
                {
                    "sessionUpdate": "current_mode_update",
                    "currentModeId": self.runtime.mode,
                }
            )
        elif config_id == "sandbox":
            if value not in SANDBOX_CHOICES:
                raise RpcError(INVALID_PARAMS, f"unknown sandbox mode {value!r}")
            if os.environ.get("ZENAGENT_SANDBOX") or getattr(
                getattr(self.runtime, "_options", None), "sandbox_mode", None
            ):
                raise RpcError(
                    INVALID_PARAMS,
                    "sandbox mode is locked by --sandbox or ZENAGENT_SANDBOX",
                )
            settings.set_pref("sandbox_mode", value)
        else:
            raise RpcError(INVALID_PARAMS, f"unknown config option {config_id!r}")
        options = self.config_options()
        self._emit(
            {"sessionUpdate": "config_option_update", "configOptions": options}
        )
        return options

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.cancel()
        self._unsubscribe()
        self.broker.set_confirm(None)
        self.runtime.ask_handler = None
        self.runtime.subagent_observer = None
        self.chat.abort()
        async with self._prompt_lock:
            await self.chat.wait_for_idle()
            await self.runtime.close()

    def _on_subagent_event(self, call_id: str, kind: str, payload: object) -> None:
        """Forward live subagent lifecycle progress as a nested tool_call_update."""
        if self._closed or not call_id:
            return
        text: str | None = None
        if kind == "start" and isinstance(payload, dict):
            name = payload.get("name") or "subagent"
            model = payload.get("model") or ""
            text = f"[subagent {name} started{f' ({model})' if model else ''}]"
        elif kind == "tool_execution_start":
            tool_name = getattr(payload, "tool_name", None)
            if isinstance(tool_name, str) and tool_name:
                text = f"[subagent tool: {tool_name}]"
        elif kind == "end" and isinstance(payload, dict):
            status = payload.get("status") or "ok"
            turns = payload.get("turns") or 0
            text = f"[subagent finished: {status}, {turns} turn(s)]"
        if text is None:
            return
        self._emit(
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": str(call_id),
                "status": "in_progress",
                "content": [
                    {"type": "content", "content": {"type": "text", "text": text}}
                ],
            }
        )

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
        elif event.type == "retry_attempt" and event.retry is not None:
            retry = event.retry
            reason = getattr(retry.message, "error_message", None) or "transient error"
            self._emit(
                {
                    "sessionUpdate": "agent_thought_chunk",
                    "content": {
                        "type": "text",
                        "text": (
                            f"[retry {retry.attempt}/{retry.max_retries} in "
                            f"{retry.delay_s:.1f}s: {reason}]\n"
                        ),
                    },
                }
            )
        elif event.type == "context_compacted" and event.compaction is not None:
            info = event.compaction
            self._emit(
                {
                    "sessionUpdate": "agent_thought_chunk",
                    "content": {
                        "type": "text",
                        "text": (
                            f"[context compacted: {info.before_messages} → "
                            f"{info.after_messages} messages]\n"
                        ),
                    },
                }
            )
        elif event.type == "agent_end":
            self._termination = event.termination
            self._termination_detail = getattr(event, "detail", None)
            # Settle the turn even if anything later explodes: a listener that
            # raises must not leave prompt() waiting on this event forever.
            self._agent_end.set()

    def _flush_run_failure(self, termination: str | None) -> None:
        """Tell the reader why a run failed or stopped on a loop guard, as message text."""
        if termination == "loop_detected":
            detail = self._termination_detail or "loop detected"
            self._emit(
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {
                        "type": "text",
                        "text": f"\n\n[stopped: {detail}]\n",
                    },
                }
            )
            return
        if termination != "error":
            return
        error = self.chat.status.last_error
        if not error:
            return
        self._emit(
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": f"\n\n{error}\n"},
            }
        )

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
