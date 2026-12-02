"""The ACP ``Agent`` implementation: method dispatch and session lifecycle."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import unquote, urlparse

from zenagent import __version__
from zenagent.acp.connection import method_not_found
from zenagent.acp.jsonrpc import INVALID_PARAMS, RpcError
from zenagent.app.bootstrap import PreparedFrontend
from zenagent.cli.acp.session import AcpSession
from zenagent.types import ImageContent

SessionFactory = Callable[[Path], Awaitable[PreparedFrontend]]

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
        self.sessions: dict[str, AcpSession] = {}

    async def handle_request(self, method: str, params: dict) -> object:
        if method == "initialize":
            return self._initialize()
        if method == "authenticate":
            return {}
        if method == "session/new":
            return await self._new_session(params)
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

    def _initialize(self) -> dict:
        return {
            "protocolVersion": 1,
            "agentCapabilities": {
                "loadSession": False,
                "promptCapabilities": {"image": True},
                # `options` is what tells the client that configOptions will be
                # sent and can be changed; without it a client may not render
                # the selectors even when the values arrive.
                "sessionCapabilities": {"close": {}, "options": {}},
            },
            "agentInfo": {
                "name": "zen",
                "title": "ZenAgent",
                "version": __version__,
            },
            "authMethods": [],
        }

    async def _new_session(self, params: dict) -> dict:
        raw_cwd = params.get("cwd")
        if not isinstance(raw_cwd, str) or not Path(raw_cwd).is_absolute():
            raise RpcError(INVALID_PARAMS, "cwd must be an absolute path")
        cwd = Path(raw_cwd).resolve()
        if not cwd.is_dir():
            raise RpcError(INVALID_PARAMS, f"cwd is not a directory: {cwd}")
        prepared = await self._session_factory(cwd)
        if self._default_mode is not None:
            prepared.runtime.set_mode(self._default_mode)
        session_id = uuid.uuid4().hex
        session = AcpSession(session_id, cwd, prepared, self.connection)
        self.sessions[session_id] = session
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


def _resource_text(uri: str) -> str:
    """Render a resource link as something the local tools can open."""
    if uri.startswith("file://"):
        parsed = urlparse(uri)
        return f"[resource: {unquote(parsed.path)}]"
    return f"[resource: {uri}]"


__all__ = ["AcpAgent"]
