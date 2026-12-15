"""The ACP ``Agent`` implementation: method dispatch and session lifecycle."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

from zenagent import __version__
from zenagent.acp.connection import method_not_found
from zenagent.acp.jsonrpc import INVALID_PARAMS, RESOURCE_NOT_FOUND, RpcError
from zenagent.agent import session as session_store
from zenagent.app.runtime.bootstrap import PreparedFrontend
from zenagent.app.sessions import records
from zenagent.app.sessions.manager import fork_saved_session
from zenagent.cli.acp.mcp_bridge import attach_session_mcp
from zenagent.cli.acp.replay import replay_updates
from zenagent.cli.acp.session import AcpSession
from zenagent.types import AssistantMessage, ImageContent, UserMessage

SessionFactory = Callable[[Path, Path | None], Awaitable[PreparedFrontend]]

_MODES = [
    {"id": "plan", "name": "Plan", "description": "Read-only exploration"},
    {"id": "ask", "name": "Ask", "description": "Confirm writes and commands"},
    {"id": "auto", "name": "Auto", "description": "Run without confirmations"},
]


class AcpAgent:
    def __init__(
        self,
        connection,
        session_factory: SessionFactory,
        *,
        default_mode: str | None = None,
    ) -> None:
        self.connection = connection
        self._session_factory = session_factory
        self._default_mode = default_mode
        self._client_capabilities: dict = {}
        self.sessions: dict[str, AcpSession] = {}

    async def handle_request(self, method: str, params: dict) -> object:
        if method == "initialize":
            return self._initialize(params)
        if method == "authenticate":
            return {}
        if method == "session/new":
            return await self._new_session(params)
        if method == "session/load":
            return await self._load_session(params)
        if method == "session/resume":
            return await self._resume_session(params)
        if method == "session/fork":
            return await self._fork_session(params)
        if method == "session/list":
            return self._list_sessions(params)
        if method == "session/prompt":
            return await self._prompt(params)
        if method == "session/set_mode":
            return self._set_mode(params)
        if method == "session/set_config_option":
            return self._set_config_option(params)
        if method == "session/close":
            return await self._close_session(params)
        raise method_not_found(method)

    async def handle_notification(self, method: str, params: dict) -> None:
        if method == "session/cancel":
            session = self.sessions.get(str(params.get("sessionId", "")))
            if session is not None:
                session.cancel()

    async def close(self) -> None:
        for session in list(self.sessions.values()):
            await session.close()
        self.sessions.clear()

    # -- handlers -----------------------------------------------------------

    def _initialize(self, params: dict | None = None) -> dict:
        if isinstance(params, dict) and isinstance(params.get("clientCapabilities"), dict):
            self._client_capabilities = dict(params["clientCapabilities"])
        return {
            "protocolVersion": 1,
            "agentCapabilities": {
                # session/load replays a stored transcript and continues it.
                "loadSession": True,
                "promptCapabilities": {"image": True},
                "mcpCapabilities": {"http": True, "sse": False},
                # `options` is what tells the client that configOptions will be
                # sent and can be changed; without it a client may not render
                # the selectors even when the values arrive.
                "sessionCapabilities": {
                    "close": {},
                    "options": {},
                    "list": {},
                    "resume": {},
                    "fork": {},
                },
            },
            "agentInfo": {
                "name": "zen",
                "title": "ZenAgent",
                "version": __version__,
            },
            "authMethods": [],
        }

    def _require_cwd(self, params: dict) -> Path:
        raw_cwd = params.get("cwd")
        if not isinstance(raw_cwd, str) or not Path(raw_cwd).is_absolute():
            raise RpcError(INVALID_PARAMS, "cwd must be an absolute path")
        cwd = Path(raw_cwd).resolve()
        if not cwd.is_dir():
            raise RpcError(INVALID_PARAMS, f"cwd is not a directory: {cwd}")
        return cwd

    def _schedule_commands(self, session: AcpSession) -> None:
        try:
            loop = asyncio.get_running_loop()
            loop.call_soon(session.emit_available_commands)
        except RuntimeError:
            session.emit_available_commands()

    async def _new_session(self, params: dict) -> dict:
        cwd = self._require_cwd(params)
        prepared = await self._session_factory(cwd, None)
        if self._default_mode is not None:
            prepared.runtime.set_mode(self._default_mode)
        await attach_session_mcp(prepared.runtime, params.get("mcpServers"))
        # The transcript's own name is the ACP session id: a later load names it
        # without a side table, and the terminal surface resumes the same file.
        session_id = prepared.runtime.session.path.stem
        session = AcpSession(
            session_id,
            cwd,
            prepared,
            self.connection,
            client_capabilities=self._client_capabilities,
        )
        self.sessions[session_id] = session
        self._schedule_commands(session)
        return {
            "sessionId": session_id,
            "modes": {
                "currentModeId": prepared.runtime.mode,
                "availableModes": _MODES,
            },
            # Clients build their model / thinking pickers only from
            # configOptions — the old session/new `models` field is gone from
            # the v1 schema — so omitting this leaves no selector at all.
            "configOptions": session.config_options(),
        }

    async def _load_session(self, params: dict) -> dict:
        """Reopen a stored transcript, replay it, and continue it in place."""
        cwd = self._require_cwd(params)
        session_id = params.get("sessionId")
        if not isinstance(session_id, str) or not session_id:
            raise RpcError(INVALID_PARAMS, "sessionId must be a non-empty string")
        path = find_session_file(cwd, session_id)
        if path is None:
            raise RpcError(RESOURCE_NOT_FOUND, f"unknown session: {session_id}")
        prepared = await self._session_factory(cwd, path)
        await attach_session_mcp(prepared.runtime, params.get("mcpServers"))
        session = AcpSession(
            session_id,
            cwd,
            prepared,
            self.connection,
            client_capabilities=self._client_capabilities,
        )
        self.sessions[session_id] = session
        # ACP replay: the client rebuilds its transcript from these updates before
        # the load answers; it is not a turn, so no stopReason follows.
        for update in replay_updates(path, cwd):
            session.emit_replay_update(update)
        self._schedule_commands(session)
        return {
            "modes": {
                "currentModeId": prepared.runtime.mode,
                "availableModes": _MODES,
            },
            "configOptions": session.config_options(),
        }

    async def _resume_session(self, params: dict) -> dict:
        """Reopen a stored transcript without replaying history."""
        cwd = self._require_cwd(params)
        session_id = params.get("sessionId")
        if not isinstance(session_id, str) or not session_id:
            raise RpcError(INVALID_PARAMS, "sessionId must be a non-empty string")
        path = find_session_file(cwd, session_id)
        if path is None:
            raise RpcError(RESOURCE_NOT_FOUND, f"unknown session: {session_id}")
        prepared = await self._session_factory(cwd, path)
        await attach_session_mcp(prepared.runtime, params.get("mcpServers"))
        session = AcpSession(
            session_id,
            cwd,
            prepared,
            self.connection,
            client_capabilities=self._client_capabilities,
        )
        self.sessions[session_id] = session
        self._schedule_commands(session)
        return {
            "modes": {
                "currentModeId": prepared.runtime.mode,
                "availableModes": _MODES,
            },
            "configOptions": session.config_options(),
        }

    async def _fork_session(self, params: dict) -> dict:
        """Fork a stored transcript into a new session without modifying the original."""
        cwd = self._require_cwd(params)
        session_id = params.get("sessionId")
        if not isinstance(session_id, str) or not session_id:
            raise RpcError(INVALID_PARAMS, "sessionId must be a non-empty string")
        source_path = find_session_file(cwd, session_id)
        if source_path is None:
            raise RpcError(RESOURCE_NOT_FOUND, f"unknown session: {session_id}")
        try:
            forked_path = fork_saved_session(source_path, root=cwd)
        except ValueError as exc:
            raise RpcError(INVALID_PARAMS, str(exc)) from exc
        prepared = await self._session_factory(cwd, forked_path)
        await attach_session_mcp(prepared.runtime, params.get("mcpServers"))
        new_id = forked_path.stem
        session = AcpSession(
            new_id,
            cwd,
            prepared,
            self.connection,
            client_capabilities=self._client_capabilities,
        )
        self.sessions[new_id] = session
        self._schedule_commands(session)
        return {
            "sessionId": new_id,
            "modes": {
                "currentModeId": prepared.runtime.mode,
                "availableModes": _MODES,
            },
            "configOptions": session.config_options(),
        }

    def _list_sessions(self, params: dict) -> dict:
        """List stored sessions for ``cwd`` (or all projects when omitted)."""
        raw_cwd = params.get("cwd")
        if raw_cwd is not None:
            cwd = self._require_cwd(params)
            infos = session_store.list_sessions(
                limit=None, scope="project", root=cwd, cache=False
            )
            fallback_cwd = str(cwd)
        else:
            infos = session_store.list_sessions(limit=None, scope="all", cache=False)
            fallback_cwd = ""
        entries = [
            {
                "sessionId": info.path.stem,
                "cwd": str(getattr(info, "root", None) or fallback_cwd or info.path.parent),
                "title": info.title or info.path.stem,
                "updatedAt": datetime.fromtimestamp(
                    info.mtime, tz=UTC
                ).isoformat(),
            }
            for info in infos
        ]
        raw_cursor = params.get("cursor")
        offset = int(raw_cursor) if isinstance(raw_cursor, str) and raw_cursor.isdigit() else 0
        page_size = 50
        page = entries[offset : offset + page_size]
        result: dict = {"sessions": page}
        if offset + page_size < len(entries):
            result["nextCursor"] = str(offset + page_size)
        return result

    async def _prompt(self, params: dict) -> dict:
        session = self._get_session(params)
        blocks = params.get("prompt")
        if not isinstance(blocks, list):
            raise RpcError(INVALID_PARAMS, "prompt must be a content block list")
        text, images = _convert_prompt(blocks)
        if not text and not images:
            raise RpcError(INVALID_PARAMS, "prompt is empty")
        return await session.prompt(text, images=images or None)

    def _set_mode(self, params: dict) -> dict:
        session = self._get_session(params)
        mode_id = params.get("modeId")
        if not isinstance(mode_id, str):
            raise RpcError(INVALID_PARAMS, "modeId must be a string")
        session.set_mode(mode_id)
        return {}

    def _set_config_option(self, params: dict) -> dict:
        session = self._get_session(params)
        config_id = params.get("configId")
        if not isinstance(config_id, str):
            raise RpcError(INVALID_PARAMS, "configId must be a string")
        value = params.get("value")
        if not isinstance(value, str):
            raise RpcError(INVALID_PARAMS, "value must be a string")
        return {"configOptions": session.set_config_option(config_id, value)}

    async def _close_session(self, params: dict) -> dict:
        session = self.sessions.pop(str(params.get("sessionId", "")), None)
        if session is not None:
            await session.close()
        return {}

    def _get_session(self, params: dict) -> AcpSession:
        session_id = params.get("sessionId")
        session = self.sessions.get(str(session_id)) if session_id else None
        if session is None:
            raise RpcError(INVALID_PARAMS, f"unknown session: {session_id}")
        return session


def _convert_prompt(blocks: list) -> tuple[str, list[ImageContent]]:
    text_parts: list[str] = []
    images: list[ImageContent] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type == "text":
            text = block.get("text")
            if isinstance(text, str):
                text_parts.append(text)
        elif block_type == "image":
            data = block.get("data")
            mime_type = block.get("mimeType")
            if isinstance(data, str) and isinstance(mime_type, str):
                images.append(ImageContent(data=data, mime_type=mime_type))
        elif block_type == "resource_link":
            uri = block.get("uri")
            if isinstance(uri, str):
                text_parts.append(_resource_text(uri))
        elif block_type == "resource":
            resource = block.get("resource")
            if isinstance(resource, dict):
                uri = resource.get("uri")
                content = resource.get("text")
                if isinstance(content, str):
                    text_parts.append(content)
                elif isinstance(uri, str):
                    text_parts.append(_resource_text(uri))
    return "\n".join(part for part in text_parts if part), images


_SESSION_ID_SAFE = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")


def find_session_file(cwd: Path, session_id: str) -> Path | None:
    """Resolve a session id to its transcript, never outside the session stores.

    Ids are transcript file stems, so the path is derived rather than accepted;
    the character guard keeps a crafted id from walking out of the store.
    """
    if not session_id or any(char not in _SESSION_ID_SAFE for char in session_id):
        return None
    name = f"{session_id}.jsonl"
    # Same resolution the runtime writes with, so a root and a discovered project
    # can never disagree about which file this chat is.
    candidate = session_store.sessions_dir(root=cwd) / name
    if candidate.is_file():
        return candidate
    # A chat reopened from another folder still finds its own transcript.
    for directory in session_store.all_session_dirs():
        other = directory / name
        if other.is_file():
            return other
    return None


def replay_messages(path: Path) -> list[tuple[str, str]]:
    """The stored conversation as (role, text), skipping tools and system rows."""
    try:
        history = records.open_session(path).load()
    except OSError:
        return []
    replayed: list[tuple[str, str]] = []
    for message in history:
        if isinstance(message, UserMessage):
            text = _flatten_text(message.content)
            if text:
                replayed.append(("user", text))
        elif isinstance(message, AssistantMessage):
            text = _flatten_text(message.content)
            if text:
                replayed.append(("assistant", text))
    return replayed


def _flatten_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, (list, tuple)):
        return ""
    parts: list[str] = []
    for block in content:
        text = getattr(block, "text", None)
        if isinstance(text, str):
            parts.append(text)
    return "\n".join(parts)


def _resource_text(uri: str) -> str:
    """Render a resource link as something the local tools can open."""
    if uri.startswith("file://"):
        parsed = urlparse(uri)
        return f"[resource: {unquote(parsed.path)}]"
    return f"[resource: {uri}]"


__all__ = ["AcpAgent"]
