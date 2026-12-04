"""JSON-RPC 2.0 envelopes for ACP.

ACP is JSON-RPC with one extra rule: no batches, and request ids are strings or
integers (never null). These helpers only build and validate the envelope; the
connection owns ordering and correlation.
"""

from __future__ import annotations

import json

JSONRPC = "2.0"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
CONNECTION_CLOSED = -32000
#: ACP's ResourceNotFound: session/load names a session this agent no longer holds.
RESOURCE_NOT_FOUND = -32002


class RpcError(Exception):
    """A protocol error that can travel on the wire."""

    def __init__(self, code: int, message: str, data: object = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def ok(request_id: object, result: object) -> dict:
    return {"jsonrpc": JSONRPC, "id": request_id, "result": result}


def err(
    request_id: object, code: int, message: str, data: object = None
) -> dict:
    error: dict = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": JSONRPC, "id": request_id, "error": error}


def notification(method: str, params: dict | None = None) -> dict:
    message: dict = {"jsonrpc": JSONRPC, "method": method}
    if params is not None:
        message["params"] = params
    return message


def request_message(
    request_id: object, method: str, params: dict | None = None
) -> dict:
    message: dict = {"jsonrpc": JSONRPC, "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


def parse(line: str) -> dict:
    """Decode one wire line; raise :class:`RpcError` for anything malformed."""
    try:
        message = json.loads(line)
    except ValueError as exc:
        raise RpcError(PARSE_ERROR, "parse error") from exc
    if not isinstance(message, dict):
        raise RpcError(INVALID_REQUEST, "invalid request")
    if message.get("jsonrpc") != JSONRPC:
        raise RpcError(INVALID_REQUEST, "invalid request")
    if "method" in message:
        if not isinstance(message["method"], str):
            raise RpcError(INVALID_REQUEST, "invalid request")
        params = message.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise RpcError(INVALID_REQUEST, "invalid request")
        message["params"] = params
        return message
    if "id" not in message:
        raise RpcError(INVALID_REQUEST, "invalid request")
    return message


def dump(message: dict) -> str:
    """One compact line: ACP frames must not contain embedded newlines."""
    return json.dumps(message, ensure_ascii=False, separators=(",", ":"))
