"""The RpcServer core: child state, dispatch, and the chat/run wire handlers.

Composed from the domain mixins: FilesOps, SessionOps, PluginsOps,
ConfigOps, SecretsOps, SkillsOps.
Pure relocation from the pre-split ``cli/rpc.py`` — zero behavior change.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from pathlib import Path

from zenagent.agent import Agent
from zenagent.app.approval_router import (
    approval_event_for,
    register_approval,
)
from zenagent.app.support import model_id_of, model_ref_of
from zenagent.app.views import usage_total
from zenagent.cli.rpc import protocol, reqlog
from zenagent.cli.rpc.codec import serialize_event
from zenagent.cli.rpc.errors import failure_frame
from zenagent.cli.rpc.ops_browser import attach_browser_emitter, dispatch_server_ext_op
from zenagent.cli.rpc.ops_config import ConfigOps
from zenagent.cli.rpc.ops_ext import hello_app_extra
from zenagent.cli.rpc.ops_files import FilesOps
from zenagent.cli.rpc.ops_git import GitOps, dispatch_git_op
from zenagent.cli.rpc.ops_plugins import PluginsOps
from zenagent.cli.rpc.ops_secrets import SecretsOps
from zenagent.cli.rpc.ops_session import SessionOps, dispatch_session_snapshot
from zenagent.cli.rpc.ops_skills import SkillsOps
from zenagent.cli.rpc.ops_slow import SlowCommandOps
from zenagent.events import AgentEvent
from zenagent.limits import LimitsWriteError
from zenagent.project import project_key
from zenagent.types import AssistantMessage, TextContent

ReadLine = Callable[[], Awaitable[str | None]]
WriteLine = Callable[[str], None]

#: Server-side diagnostics; raw exception detail never crosses the wire.
logger = logging.getLogger(__name__)

PROTOCOL_VERSION = 5

#: Bound for one JSON-encoded tool argument blob in an event.
_ARGS_CHARS = 4000
#: Default approval timeout, matching the TUI modal.
_APPROVAL_TIMEOUT_S = 120.0


def _text_of(result) -> str:
    return "".join(
        block.text
        for block in getattr(result, "content", [])
        if isinstance(block, TextContent)
    )


def _message_text(message) -> str:
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content
    return _text_of(message)


def _answers_from_selection(questions: list[dict], raw: object) -> list[dict]:
    """Turn per-question option lists into the ask tool's answer dicts.

    Values that are not one of the question's labels are the card's custom
    text; the tool keeps them in ``custom`` so the model still sees them.
    """
    if not isinstance(raw, list):
        return []
    answers: list[dict] = []
    for index, question in enumerate(questions):
        if index >= len(raw):
            break
        values = raw[index]
        if not isinstance(values, list):
            continue
        labels = [option["label"] for option in question["options"]]
        selected = [
            value for value in values if isinstance(value, str) and value in labels
        ]
        custom = ", ".join(
            value
            for value in values
            if isinstance(value, str) and value not in labels and value.strip()
        )
        if not selected and not custom:
            continue
        answer: dict = {"id": question["id"], "selected": selected}
        if custom:
            answer["custom"] = custom
        answers.append(answer)
    return answers


def _usage(agent: Agent) -> dict:
    total = usage_total(agent.messages)
    return {
        "input": total.input,
        "output": total.output,
        "cache_read": total.cache_read,
        "cache_write": total.cache_write,
        "cost": total.cost.total,
    }


def _resolve_image_blocks(model, raw: object, request_id) -> tuple[list | None, dict | None]:
    """Validate and decode image arguments (file paths or clipboard data URLs)."""
    if raw is None:
        return None, None
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        return None, {
            "type": "error",
            "id": request_id,
            "message": "images must be a list of file paths",
        }
    if model is None:
        return None, {
            "type": "error",
            "id": request_id,
            "message": (
                "no model selected: pick one in Settings → Models before "
                "sending images"
            ),
        }
    if not model.supports_vision:
        return None, {
            "type": "error",
            "id": request_id,
            "message": f"{model.id} does not accept images",
        }
    from zenagent.attachments import read_image_argument, read_image_data_url

    blocks = []
    for path in raw:
        is_data = path.startswith("data:")
        try:
            blocks.append(
                read_image_data_url(path) if is_data else read_image_argument(Path(path))
            )
        except ValueError as exc:
            return None, failure_frame(
                request_id,
                code="image_read_failed",
                message="image read failed",
                exc=exc,
                op="read",
                path="clipboard" if is_data else path,
            )
    return blocks, None


def _prompt_request(server, request: dict, request_id) -> bool:
    """Serve one ``prompt`` request: text, attachments, or both.

    A pasted image with no caption is still a message — the desktop composer
    enables send whenever text OR images are present — so requiring text here
    silently dropped the attachment (the composer had already cleared it).
    Kept as a module-level helper so the dispatch class does not grow.
    """
    try:
        req = protocol.PromptRequest.from_payload(request)
        text = req.text
    except protocol.WireError as exc:
        message = (
            "prompt needs text"
            if exc.field == "text"
            else "images must be a list of file paths"
        )
        server._send({"type": "error", "id": request_id, "message": message})
        return True
    has_text = isinstance(text, str) and text.strip() != ""
    has_images = isinstance(req.images, list) and len(req.images) > 0
    if not has_text and not has_images:
        server._send(
            {"type": "error", "id": request_id, "message": "prompt needs text"}
        )
        return True
    images, image_error = server._read_prompt_images(req.images, request_id)
    if image_error is not None:
        server._send(image_error)
        return True
    if server.busy:
        server._send({"type": "error", "id": request_id, "message": "busy"})
        return True
    server._text = []
    server._task = asyncio.create_task(server._run_prompt(text, request_id, images))
    return True


class RpcServer(
    SlowCommandOps,
    FilesOps,
    SessionOps,
    PluginsOps,
    ConfigOps,
    SecretsOps,
    SkillsOps,
    GitOps,
):
    """Reads requests, streams agent events, writes one result per request."""

    def __init__(
        self,
        agent: Agent | None = None,
        read_line: ReadLine | None = None,
        write_line: WriteLine | None = None,
        *,
        runtime=None,
        chat=None,
        models=None,
        sessions=None,
        commands=None,
        approval_timeout_s: float = _APPROVAL_TIMEOUT_S,
        project: str | None = None,
        identity: str | None = None,
    ) -> None:
        self.runtime = runtime
        self._agent = agent
        self.chat = chat
        self.models = models
        self.sessions = sessions
        self.commands = commands
        self.approval_timeout_s = approval_timeout_s
        self.project = str(Path(project).resolve()) if project else ""
        self.project_key = project_key(self.project) if self.project else ""
        # Two slots of one project must not share an id prefix: an answer is
        # routed by that prefix, so it has to name the exact slot.
        self.identity = identity or self.project_key
        self._read_line = read_line
        self._write_line = write_line
        self._task: asyncio.Task | None = None
        self._init_slow()
        self._text: list[str] = []
        self._approvals: dict[str, asyncio.Future] = {}
        self._approval_seq = 0
        self._asks: dict[str, asyncio.Future] = {}
        self._ask_seq = 0
        self._closed = False
        #: Watched children and their patch counters (see SessionOps).
        self._init_subagent_stream()
        if chat is not None:
            # A child started with --resume already holds the session's
            # messages; seed the wire transcript from them so the first
            # `transcript` request (a GUI's first paint after a switch) is the
            # conversation, not an empty builder waiting for an RPC resume.
            chat.reload_transcript()
        self.agent.subscribe(self._on_event)
        if runtime is not None and chat is not None:
            # Mirror `runtime.ask_handler`: this slot's live subagent hook is
            # the server, so a watching client gets pushed row patches instead
            # of re-reading the transcript.
            runtime.subagent_observer = self.on_subagent_event
        attach_browser_emitter(self)

    # -- wire ---------------------------------------------------------------

    @property
    def agent(self) -> Agent:
        if self.runtime is not None:
            return self.runtime.agent
        if self._agent is None:  # pragma: no cover - construction guard
            raise RuntimeError("RpcServer needs an agent or a runtime")
        return self._agent

    @property
    def root(self) -> Path:
        """Project identity root for this server's runtime."""
        return self.runtime.root if self.runtime is not None else Path.cwd()

    @property
    def cwd(self) -> Path:
        """Working directory for relative file operations."""
        return self.runtime.cwd if self.runtime is not None else Path.cwd()

    def _send(self, payload: dict) -> None:
        if self._write_line is None:
            return
        if self.project:
            payload = {**payload, "project": self.project}
            # Slot frames also carry their session: one project may keep
            # several live sessions, and only the on-screen one may paint. A
            # standalone v2 server has a single session, so its wire shape
            # stays untouched.
            session = getattr(self.runtime, "session", None) if self.runtime else None
            path = getattr(session, "path", None)
            if path:
                payload = {**payload, "session": str(path)}
        self._write_line(json.dumps(payload, ensure_ascii=False, default=str))

    def _on_event(self, event: AgentEvent) -> None:
        if (
            event.type == "message_update"
            and event.assistant_event is not None
            and event.assistant_event.type == "text_delta"
            and event.assistant_event.delta
        ):
            self._text.append(event.assistant_event.delta)
        self._send({"type": "event", "event": serialize_event(event)})

    def _final_text(self) -> str:
        """The run's answer: streamed deltas, else the canonical final message.

        Deltas are the happy path, but a provider (or a buffered retry path)
        may only publish the terminal message; the TUI canonicalizes from
        ``message_end`` for exactly that reason.
        """
        text = "".join(self._text).strip()
        if text:
            return text
        for message in reversed(self.agent.messages):
            if isinstance(message, AssistantMessage):
                return _message_text(message).strip()
        return ""

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def busy(self) -> bool:
        """True while a run owns the agent, however it was started.

        ``prompt`` owns ``_task``; ``session op=retry`` and queued follow-ups
        start runs on the ChatController instead, so ``running`` alone would
        misreport the server as idle. A compaction is neither a run nor an
        agent stream, but it does own the transcript: a prompt or an in-place
        session switch must not land while it rewrites the session file.
        """
        return self.running or self.agent.is_streaming or self.compacting

    # -- approval round-trip ------------------------------------------------

    async def confirm(self, tool_name: str, arguments: dict, verdict=None) -> str:
        """Ask the client to approve one tool call; ``deny`` on timeout."""
        prefix = f"{self.identity}:" if self.identity else ""
        request_id = f"{prefix}a{self._approval_seq}"
        self._approval_seq += 1
        try:
            full = json.dumps(arguments, ensure_ascii=False, default=str)
        except (TypeError, ValueError):  # pragma: no cover - defensive
            full = str(arguments)
        args = full[:_ARGS_CHARS]
        event = approval_event_for(
            self,
            request_id,
            tool_name,
            args,
            verdict,
            # The approver must know they are approving a tail they cannot
            # see (audit P2): the broker still checks the full command.
            args_truncated=len(full) > _ARGS_CHARS,
        )
        self._send({"type": "event", "event": event})

        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._approvals[request_id] = future
        router = getattr(self, "approval_router", None)
        if router is not None:
            register_approval(router, self, request_id, future)
        try:
            return await asyncio.wait_for(future, self.approval_timeout_s)
        except TimeoutError:
            return "deny"
        finally:
            self._approvals.pop(request_id, None)
            if router is not None:
                router.forget(request_id)

    def _resolve_approval(self, request: dict) -> bool:
        request_id = request.get("request_id")
        decision = request.get("decision")
        if decision not in ("allow", "always", "deny"):
            self._send(
                {
                    "type": "error",
                    "id": request.get("id"),
                    "message": "decision must be allow|always|deny",
                }
            )
            return True
        future = self._approvals.get(str(request_id))
        if future is None or future.done():
            self._send(
                {
                    "type": "error",
                    "id": request.get("id"),
                    "message": f"no pending approval: {request_id}",
                }
            )
            return True
        future.set_result(decision)
        self._send({"type": "result", "id": request.get("id"), "ok": True})
        return True

    # -- ask round-trip -----------------------------------------------------

    async def ask(self, questions: list[dict]) -> list[dict]:
        """Ask the client the model's structured questions; ``[]`` when dismissed.

        Blocks the tool call exactly like an approval: the read loop keeps
        serving lines while the client renders the card and answers with
        ``{"type": "ask", "answers": [["label", ...] | null, ...]}``.
        """
        prefix = f"{self.identity}:" if self.identity else ""
        request_id = f"{prefix}q{self._ask_seq}"
        self._ask_seq += 1
        self._send(
            {
                "type": "event",
                "event": {
                    "type": "ask_request",
                    "request_id": request_id,
                    "questions": questions,
                },
            }
        )
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._asks[request_id] = future
        try:
            raw = await future
        except asyncio.CancelledError:
            # The run was aborted while the card was open: drop the stale
            # request instead of leaving a card that answers into the void.
            self._send(
                {
                    "type": "event",
                    "event": {"type": "ask_cancel", "request_id": request_id},
                }
            )
            raise
        finally:
            self._asks.pop(request_id, None)
        return _answers_from_selection(questions, raw)

    def _resolve_ask(self, request: dict) -> bool:
        request_id = request.get("request_id")
        raw = request.get("answers")
        if not isinstance(raw, list) or not all(
            item is None
            or (
                isinstance(item, list) and all(isinstance(value, str) for value in item)
            )
            for item in raw
        ):
            self._send(
                {
                    "type": "error",
                    "id": request.get("id"),
                    "message": "answers must be a list of string lists or null",
                }
            )
            return True
        future = self._asks.get(str(request_id))
        if future is None or future.done():
            self._send(
                {
                    "type": "error",
                    "id": request.get("id"),
                    "message": f"no pending ask: {request_id}",
                }
            )
            return True
        future.set_result(raw)
        self._send({"type": "result", "id": request.get("id"), "ok": True})
        return True

    # -- loop ---------------------------------------------------------------

    async def run(self) -> int:
        while True:
            line = await self._read_line()
            if line is None:
                break
            line = line.strip()
            if not line:
                continue
            started = time.perf_counter()
            ok = await self._handle_line(line)
            reqlog.record("slot", line, started)
            if not ok:
                await self._shutdown()
                return 0
        await self._shutdown()
        return 0

    async def _handle_line(self, line: str) -> bool:
        """Handle one request line; False means shutdown."""
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError(  # noqa: TRY004 - bad wire data is an error, not a type
                    "request must be a JSON object"
                )
        except ValueError as exc:
            self._send({"type": "error", "id": None, "message": f"bad request: {exc}"})
            return True

        kind = request.get("type")
        request_id = request.get("id")
        if kind == "hello":
            self._send({"type": "result", "id": request_id, "ok": True, "protocol_version": PROTOCOL_VERSION, **hello_app_extra(self)})
            if self.chat is not None:
                self.chat.on_frontend_ready()
            return True
        if kind == "prompt":
            return _prompt_request(self, request, request_id)
        if kind == "cancel":
            return self._cancel_request(request_id)
        if kind == "status":
            self._send(self._status_result(request_id))
            return True
        if kind == "shutdown":
            self._send({"type": "result", "id": request_id, "ok": True})
            return False
        if kind == "steer":
            return self._steer(request, request_id)
        if kind == "follow_up":
            return self._follow_up(request, request_id)
        if kind == "tools":
            self._send(
                {
                    "type": "result",
                    "id": request_id,
                    "ok": True,
                    "tools": [
                        {
                            "name": tool.name,
                            "description": tool.description,
                            "approval": getattr(tool, "approval", "exec"),
                        }
                        for tool in self.agent.tools
                    ],
                }
            )
            return True
        if kind == "models":
            self._send(self._models_result(request_id))
            return True
        if kind == "commands":
            self._send(self._commands_result(request_id))
            return True
        if kind == "transcript":
            self._send(self._transcript_result(request_id, request))
            return True
        if kind in ("job_output", "subagent_transcript"):
            return dispatch_session_snapshot(self, kind, request, request_id)
        if kind == "model":
            return self._model(request, request_id)
        if kind == "mode":
            return self._mode(request, request_id)
        if kind == "usage":
            self._send(
                {
                    "type": "result",
                    "id": request_id,
                    "ok": True,
                    "usage": _usage(self.agent),
                }
            )
            return True
        if kind == "approval":
            return self._resolve_approval(request)
        if kind == "ask":
            return self._resolve_ask(request)
        if kind == "session":
            await self._session(request, request_id)
            return True
        if kind == "command":
            return await self._command_request(request, request_id)
        if kind in ("fs_list", "fs_read", "fs_exists"):
            return await self._fs_request(request, request_id, kind[3:])
        if kind == "fs_index":
            await self._fs_index(request_id)
            return True
        if kind == "memory":
            self._memory_request(request, request_id)
            return True
        if kind in ("memory_state", "memory_set"):
            self._memory_switch(request, request_id, kind)
            return True
        if kind in ("git_worktrees", "git_changes", "git_log", "git_show", "git_diff", "git_stage", "git_unstage", "git_discard", "git_commit"):
            return await dispatch_git_op(self, kind, request, request_id)
        if kind in ("ext", "metrics", "rewind", "restore", "providers", "ssh", "browser_watch", "browser_unwatch", "browser_input", "browser_key", "browser_text", "browser_takeover", "browser_dialog"):
            return await dispatch_server_ext_op(self, kind, request, request_id)
        if kind == "secrets":
            await self._secrets(request, request_id)
            return True
        if kind == "skills":
            await self._skills(request, request_id)
            return True
        if kind in ("prefs", "set_pref"):
            await self._prefs(request, request_id)
            return True
        if kind == "limits":
            # A refused write (bad value, hand-mangled file) is a normal,
            # reportable outcome — the server must survive it and so must the
            # caller, so nothing here raises past the dispatch.
            try:
                await self._limits(request, request_id)
            except (LimitsWriteError, ValueError) as exc:
                self._send(
                    failure_frame(
                        request_id,
                        code="limits_failed",
                        message="limits failed",
                        exc=exc,
                        op=str(request.get("op") or ""),
                    )
                )
            return True
        if kind == "plugins":
            await self._plugins(request, request_id)
            return True
        if kind == "mcp":
            await self._mcp(request, request_id)
            return True
        if kind == "project":
            await self._project(request, request_id)
            return True
        self._send(
            {"type": "error", "id": request_id, "message": f"unknown type: {kind}"}
        )
        return True

    def _status_result(self, request_id) -> dict:
        # No model selected (desktop keyless boot): both model keys read ""
        # so the chip renders its placeholder instead of a model name.
        selected = self.agent.model
        payload = {
            "type": "result",
            "id": request_id,
            "ok": True,
            "running": self.busy,
            "messages": len(self.agent.messages),
            "model": model_id_of(selected),
            # The provider-qualified reference is what a client stores and
            # replays; a bare id is ambiguous across mirroring providers.
            "model_ref": model_ref_of(selected),
            "usage": _usage(self.agent),
            "termination": self.agent.termination,
        }
        if self.agent.termination_detail is not None:
            payload["detail"] = self.agent.termination_detail
        if self.runtime is not None:
            payload["session"] = str(self.runtime.session.path)
            payload["mode"] = self.runtime.mode
            payload["tools"] = len(self.agent.tools)
        if self.chat is not None:
            status = self.chat.status
            payload["busy"] = self.chat.busy
            payload["compacting"] = self.chat.compacting
            payload["follow_ups"] = status.follow_ups
            payload["steering"] = status.steering
            # Kernel follow-ups (the same run continues at its stop); the
            # desktop dock reads this flat key, not the nested snapshot.
            payload["continuing"] = status.continuing
            payload["cost"] = status.cost
            # The reducer the TUI renders: context composition, thinking,
            # todos, live jobs/subagents and the pending lanes. A client that
            # only reads `status` no longer has to guess.
            payload["thinking"] = status.thinking
            payload["context_used"] = status.context_used
            payload["context_window"] = status.context_window
            payload["context"] = asdict(status.context)
            payload["cache_hit_ratio"] = status.cache_hit_ratio
            payload["turn_ms"] = status.turn_ms
            payload["todos"] = status.todos
            payload["last_error"] = status.last_error
            payload["pending"] = [asdict(item) for item in status.pending]
            payload["jobs"] = [asdict(view) for view in status.jobs]
            payload["subagents"] = [asdict(view) for view in status.subagents]
            payload["active_subagent"] = status.active_subagent
            payload["subagent_cost"] = status.subagent_cost
            payload["subagent_tokens"] = status.subagent_tokens
            payload["goal"] = asdict(status.goal) if status.goal else None
            # The complete snapshot (every RunStatus field, nested dataclasses
            # included) so a client never has to guess which keys were
            # remembered. The flat keys above stay for older clients.
            payload["status"] = status.to_wire()
        return payload

    def _follow_up(self, request: dict, request_id) -> bool:
        """Queue text that extends the live run when it would otherwise stop.

        Images attached to a follow-up (a pasted screenshot sent while a run
        is streaming) cannot ride the engine's text-only continuation channel:
        they take the queue lane instead, which delivers the whole message as
        the next turn. Dropping them silently was the bug.
        """
        try:
            req = protocol.FollowUpRequest.from_payload(request)
            text = req.text
        except protocol.WireError:
            req = None
            text = None
        if not isinstance(text, str) or not text.strip():
            self._send(
                {"type": "error", "id": request_id, "message": "follow_up needs text"}
            )
            return True
        images = None
        if req is not None and isinstance(req.images, list) and req.images:
            images, image_error = self._read_prompt_images(req.images, request_id)
            if image_error is not None:
                self._send(image_error)
                return True
        if self.chat is not None:
            if images:
                self.chat.queue_follow_up(text, images)
            else:
                self.chat.follow_up(text)
        else:
            self.agent.follow_up(text)
        self._send({"type": "result", "id": request_id, "ok": True})
        return True

    def _steer(self, request: dict, request_id) -> bool:
        try:
            text = protocol.TextRequest.from_payload(request).text
        except protocol.WireError:
            text = None
        if not isinstance(text, str) or not text.strip():
            self._send(
                {"type": "error", "id": request_id, "message": "steer needs text"}
            )
            return True
        if self.chat is not None:
            self.chat.steer(text)
        else:
            self.agent.steer(text)
        self._send({"type": "result", "id": request_id, "ok": True})
        return True

    def _read_prompt_images(self, raw, request_id) -> tuple[list | None, dict | None]:
        """Load ``prompt.images`` paths; (blocks, None) or (None, error frame).

        An unreadable attachment's ValueError quotes the absolute path, so it
        becomes a sanitized frame (code + basename) instead of wire text.
        """
        return _resolve_image_blocks(self.agent.model, raw, request_id)

    async def _run_prompt(self, text: str, request_id, images=None) -> None:
        try:
            if self.runtime is not None and text:
                from zenagent.app.commands.dispatch import resolve_slash_input

                res = await resolve_slash_input(
                    text,
                    runtime=self.runtime,
                    commands=self.commands,
                    prompt_only=True,
                )
                resolution_type = res.kind
                if resolution_type == "blocked":
                    self._send(
                        {
                            "type": "error",
                            "id": request_id,
                            "message": res.message or "invalid prompt",
                            "code": "prompt_failed",
                        }
                    )
                    return
                if resolution_type == "prompt":
                    text = res.prompt_text
            if self.chat is not None:
                # Speaking in an automation run session claims it: the claim
                # record lands before the prompt, so the session is a
                # conversation from here on (sidebar shows it again).
                from zenagent.app.sessions import records as records_module

                records_module.claim_if_automation(self.runtime.session)
                await self.chat.submit(text, images=images)
                await self.chat.wait_for_idle()
            else:
                await self.agent.prompt(text, images=images)
        except Exception:
            # The raw exception may quote absolute paths or provider payloads;
            # it belongs in the server log, not on the wire (I3).
            logger.exception("prompt failed: request=%s", request_id)
            self._send(
                {
                    "type": "error",
                    "id": request_id,
                    "message": "prompt failed",
                    "code": "prompt_failed",
                }
            )
            return
        termination = self.agent.termination
        error = self.agent.error_message
        ok = error is None and termination in ("stop", "tool_terminate")
        payload = {
            "type": "result",
            "id": request_id,
            "ok": ok,
            "text": self._final_text(),
            "usage": _usage(self.agent),
            "termination": termination,
        }
        if self.agent.termination_detail is not None:
            payload["detail"] = self.agent.termination_detail
        if error is not None:
            payload["error"] = error
        elif not ok:
            payload["error"] = f"run stopped early ({termination})"
        if self.runtime is not None:
            payload["session"] = str(self.runtime.session.path)
        self._send(payload)

    # -- project state -----------------------------------------------------

    async def _shutdown(self) -> None:
        self._closed = True
        # A client that disconnects mid-approval will never answer: deny the
        # outstanding requests first so the run cannot stall for the full
        # approval timeout during shutdown.
        for future in list(self._approvals.values()):
            if not future.done():
                future.set_result("deny")
        for future in list(self._asks.values()):
            if not future.done():
                future.set_result([])
        if self.running:
            self.agent.abort()
            await asyncio.gather(self._task, return_exceptions=True)
        elif self.agent.is_streaming:
            # A retry/queued run owns a ChatController task, not ``_task``.
            self.agent.abort()
        await self._shutdown_slow()
        if self.chat is not None:
            await self.chat.wait_for_idle()
        # The slot is going away: stop forwarding child patches into a writer
        # that may already be closed.
        self._close_subagent_stream()
