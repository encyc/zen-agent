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
from zenagent.app.views import usage_total
from zenagent.cli.rpc import protocol, reqlog
from zenagent.cli.rpc.codec import serialize_event
from zenagent.cli.rpc.errors import failure_frame
from zenagent.cli.rpc.ops_config import ConfigOps
from zenagent.cli.rpc.ops_files import FilesOps
from zenagent.cli.rpc.ops_git import GitOps
from zenagent.cli.rpc.ops_plugins import PluginsOps
from zenagent.cli.rpc.ops_secrets import SecretsOps
from zenagent.cli.rpc.ops_session import SessionOps
from zenagent.cli.rpc.ops_skills import SkillsOps
from zenagent.events import AgentEvent
from zenagent.limits import LimitsWriteError
from zenagent.project import project_key
from zenagent.providers.catalog import model_ref
from zenagent.types import AssistantMessage, TextContent

ReadLine = Callable[[], Awaitable[str | None]]
WriteLine = Callable[[str], None]

#: Server-side diagnostics; raw exception detail never crosses the wire.
logger = logging.getLogger(__name__)

PROTOCOL_VERSION = 4

#: Bound for one JSON-encoded tool argument blob in an event.
_ARGS_CHARS = 4000
#: Default approval timeout, matching the TUI modal.
_APPROVAL_TIMEOUT_S = 120.0

#: Slash commands whose handler streams a provider completion for tens of
#: seconds. They run off the read loop (see ``_command_request``): a manual
#: ``/compact`` on a 400k-token transcript otherwise froze every other request
#: — status, transcript, session switch — for the whole summary.
SLOW_COMMANDS = frozenset({"compact", "handoff"})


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


class RpcServer(
    FilesOps, SessionOps, PluginsOps, ConfigOps, SecretsOps, SkillsOps, GitOps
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
        #: Slow commands (``/compact``, ``/handoff``) run as tasks so the read
        #: loop keeps serving; keyed by command name, one per name at a time.
        self._slow: dict[str, asyncio.Task] = {}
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
    def compacting(self) -> bool:
        """True while a slow command (a compaction) is still in flight."""
        return any(not task.done() for task in self._slow.values())

    def _compaction_in_flight(self) -> bool:
        """True for a manual *or* an automatic compaction."""
        if self.compacting:
            return True
        # ``getattr``: hosts and tests may hand the slot a reduced chat double.
        return bool(getattr(self.chat, "compacting", False))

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

    async def _command_request(self, request: dict, request_id) -> bool:
        """Answer one ``command`` frame.

        Commands that spend their time in a provider call run as tasks: a
        manual ``/compact`` on a 400k-token transcript streams for tens of
        seconds, and awaiting it here held the read loop — every status poll,
        transcript read and session switch queued behind it, so the desktop
        looked frozen for the whole summary. The result frame still carries the
        request id, so the frontend's promise resolves when the work is done;
        everything else keeps being served meanwhile.
        """
        name = request.get("name")
        if not isinstance(name, str) or name not in SLOW_COMMANDS:
            return await self._command(request, request_id)
        running = self._slow.get(name)
        if running is not None and not running.done():
            self._send(
                {
                    "type": "error",
                    "id": request_id,
                    "message": f"{name} is already running",
                }
            )
            return True
        task = asyncio.create_task(self._slow_command(request, request_id))
        self._slow[name] = task

        def _forget(done: asyncio.Task, *, key: str = name) -> None:
            # Only drop our own entry: a newer task for the same command may
            # already have replaced it.
            if self._slow.get(key) is done:
                self._slow.pop(key, None)

        task.add_done_callback(_forget)
        return True

    async def _slow_command(self, request: dict, request_id) -> None:
        """Run a slow command to completion; it answers with its own frame."""
        try:
            await self._command(request, request_id)
        except Exception as exc:  # noqa: BLE001 - a task must not die silently
            self._send(
                failure_frame(
                    request_id,
                    code="command_failed",
                    message="command failed",
                    exc=exc,
                    op="command",
                )
            )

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
            self._send(
                {
                    "type": "result",
                    "id": request_id,
                    "ok": True,
                    "protocol_version": PROTOCOL_VERSION,
                }
            )
            if self.chat is not None:
                self.chat.on_frontend_ready()
            return True
        if kind == "prompt":
            try:
                req = protocol.PromptRequest.from_payload(request)
                text = req.text
            except protocol.WireError as exc:
                message = (
                    "prompt needs text"
                    if exc.field == "text"
                    else "images must be a list of file paths"
                )
                self._send({"type": "error", "id": request_id, "message": message})
                return True
            if not isinstance(text, str) or not text.strip():
                self._send(
                    {"type": "error", "id": request_id, "message": "prompt needs text"}
                )
                return True
            images, image_error = self._read_prompt_images(req.images, request_id)
            if image_error is not None:
                self._send(image_error)
                return True
            if self.busy:
                self._send({"type": "error", "id": request_id, "message": "busy"})
                return True
            self._text = []
            self._task = asyncio.create_task(self._run_prompt(text, request_id, images))
            return True
        if kind == "cancel":
            # A run may have been started by a retry session op or a queued
            # follow-up, in which case ``_task`` is None but the agent is busy.
            # A compaction is neither: it owns its own token, and aborting the
            # agent would not stop it.
            cancel_compaction = getattr(self.chat, "cancel_compaction", None)
            compacting = bool(cancel_compaction is not None and cancel_compaction())
            if compacting:
                self._send(
                    {"type": "result", "id": request_id, "ok": True, "cancelled": True}
                )
            elif self.busy:
                self.agent.abort()
                self._send(
                    {"type": "result", "id": request_id, "ok": True, "cancelled": True}
                )
            else:
                self._send(
                    {"type": "result", "id": request_id, "ok": True, "cancelled": False}
                )
            return True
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
        if kind == "subagent_transcript":
            call_id = request.get("call_id")
            if not isinstance(call_id, str) or not call_id.strip():
                self._send(
                    {
                        "type": "error",
                        "id": request_id,
                        "message": "subagent_transcript needs call_id",
                    }
                )
                return True
            self._send(self._subagent_transcript_result(request_id, call_id, request))
            return True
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
        if kind == "fs_list":
            return self._fs_request(request, request_id, "list")
        if kind == "fs_read":
            return self._fs_request(request, request_id, "read")
        if kind == "fs_exists":
            return self._fs_request(request, request_id, "exists")
        if kind == "fs_index":
            await self._fs_index(request_id)
            return True
        if kind == "memory":
            self._memory_request(request, request_id)
            return True
        if kind == "memory_state":
            self._memory_switch(request, request_id, "memory_state")
            return True
        if kind == "memory_set":
            self._memory_switch(request, request_id, "memory_set")
            return True
        if kind == "git_worktrees":
            return self._git_worktrees(request_id)
        if kind == "git_changes":
            return await self._git_changes(request, request_id, kind)
        if kind == "git_log":
            return await self._git_log(request, request_id, kind)
        if kind == "git_show":
            return await self._git_show(request, request_id, kind)
        if kind == "git_diff":
            return await self._git_diff(request, request_id, kind)
        if kind == "secrets":
            await self._secrets(request, request_id)
            return True
        if kind == "skills":
            await self._skills(request, request_id)
            return True
        if kind in ("prefs", "set_pref"):
            self._prefs(request, request_id)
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
        payload = {
            "type": "result",
            "id": request_id,
            "ok": True,
            "running": self.busy,
            "messages": len(self.agent.messages),
            "model": self.agent.model.id,
            # The provider-qualified reference is what a client stores and
            # replays; a bare id is ambiguous across mirroring providers.
            "model_ref": model_ref(self.agent.model),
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
        """Queue text that extends the live run when it would otherwise stop."""
        try:
            text = protocol.TextRequest.from_payload(request).text
        except protocol.WireError:
            text = None
        if not isinstance(text, str) or not text.strip():
            self._send(
                {"type": "error", "id": request_id, "message": "follow_up needs text"}
            )
            return True
        if self.chat is not None:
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
        if raw is None:
            return None, None
        if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
            return None, {
                "type": "error",
                "id": request_id,
                "message": "images must be a list of file paths",
            }
        from zenagent.attachments import read_image_argument

        if not self.agent.model.supports_vision:
            return None, {
                "type": "error",
                "id": request_id,
                "message": f"{self.agent.model.id} does not accept images",
            }
        blocks = []
        for path in raw:
            try:
                blocks.append(read_image_argument(Path(path)))
            except ValueError as exc:
                return None, failure_frame(
                    request_id,
                    code="image_read_failed",
                    message="image read failed",
                    exc=exc,
                    op="read",
                    path=path,
                )
        return blocks, None

    async def _run_prompt(self, text: str, request_id, images=None) -> None:
        try:
            if self.chat is not None:
                # Speaking in an automation run session claims it: the claim
                # record lands before the prompt, so the session is a
                # conversation from here on (sidebar shows it again).
                from zenagent.app import records as records_module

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
        if self._slow:
            # A compaction is a provider call, not a run: abort its token so
            # the task settles, then collect it (its writer may be gone).
            if self.chat is not None:
                self.chat.cancel_compaction()
            pending = [task for task in self._slow.values() if not task.done()]
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            self._slow.clear()
        if self.chat is not None:
            await self.chat.wait_for_idle()
        # The slot is going away: stop forwarding child patches into a writer
        # that may already be closed.
        self._close_subagent_stream()
