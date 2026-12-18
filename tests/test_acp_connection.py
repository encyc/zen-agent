"""The ACP transport: JSON-RPC framing, dispatch, and request correlation."""

import asyncio
import json

import pytest

from zenagent.acp.connection import Connection
from zenagent.acp.jsonrpc import METHOD_NOT_FOUND, RpcError, parse


class Harness:
    def __init__(self, lines):
        self.lines = list(lines)
        self.written = []
        self.requests = []
        self.notifications = []

    async def read(self):
        await asyncio.sleep(0)
        return self.lines.pop(0) if self.lines else None

    def write(self, line):
        self.written.append(json.loads(line))

    async def on_request(self, method, params):
        self.requests.append((method, params))
        if method == "boom":
            raise RuntimeError("secret")
        if method == "nope":
            raise RpcError(METHOD_NOT_FOUND, "method not found: nope")
        return {"method": method}

    async def on_notification(self, method, params):
        self.notifications.append((method, params))


async def test_request_round_trip():
    h = Harness(['{"jsonrpc":"2.0","id":7,"method":"ping","params":{"x":1}}'])
    conn = Connection(
        h.read, h.write, on_request=h.on_request, on_notification=h.on_notification
    )
    await conn.run()
    assert h.written[0]["id"] == 7
    assert h.written[0]["result"] == {"method": "ping"}


async def test_notification_gets_no_response():
    h = Harness(['{"jsonrpc":"2.0","method":"session/cancel","params":{}}'])
    conn = Connection(
        h.read, h.write, on_request=h.on_request, on_notification=h.on_notification
    )
    await conn.run()
    assert h.notifications == [("session/cancel", {})]
    assert h.written == []


async def test_agent_to_client_request_correlates():
    h = Harness([])
    conn = Connection(h.read, h.write, on_request=h.on_request)
    task = asyncio.create_task(
        conn.request("session/request_permission", {"sessionId": "s"})
    )
    await asyncio.sleep(0.05)
    sent = h.written[0]
    assert sent["method"] == "session/request_permission"
    h.lines.append(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": sent["id"],
                "result": {"outcome": {"outcome": "selected"}},
            }
        )
    )
    await conn.run()
    assert (await task)["outcome"]["outcome"] == "selected"


async def test_cancel_pending_rejects_agent_request():
    h = Harness([])
    conn = Connection(h.read, h.write, on_request=h.on_request)
    task = asyncio.create_task(conn.request("session/request_permission", {}))
    await asyncio.sleep(0.05)
    conn.cancel_pending()
    with pytest.raises(RpcError):
        await task


async def test_cancel_pending_with_scope_leaves_other_session_alone():
    h = Harness([])
    conn = Connection(h.read, h.write, on_request=h.on_request)
    a = asyncio.create_task(conn.request("session/request_permission", {}, scope="a"))
    b = asyncio.create_task(conn.request("session/request_permission", {}, scope="b"))
    await asyncio.sleep(0.05)
    sent = [f for f in h.written if f.get("method") == "session/request_permission"]
    assert len(sent) == 2
    conn.cancel_pending(scope="a")
    with pytest.raises(RpcError):
        await a
    assert not b.done()
    h.lines.append(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": sent[1]["id"],
                "result": {"outcome": {"outcome": "selected"}},
            }
        )
    )
    await conn.run()
    assert (await b)["outcome"]["outcome"] == "selected"


async def test_parse_error_keeps_loop_alive():
    h = Harness(["not json", '{"jsonrpc":"2.0","id":1,"method":"ok"}'])
    conn = Connection(h.read, h.write, on_request=h.on_request)
    await conn.run()
    assert h.written[0]["error"]["code"] == -32700
    assert h.written[1]["result"] == {"method": "ok"}


async def test_unknown_method_is_32601():
    h = Harness(['{"jsonrpc":"2.0","id":1,"method":"nope"}'])
    conn = Connection(h.read, h.write, on_request=h.on_request)
    await conn.run()
    assert h.written[0]["error"]["code"] == METHOD_NOT_FOUND


async def test_handler_bug_is_internal_error_without_leaking_text():
    h = Harness(['{"jsonrpc":"2.0","id":1,"method":"boom"}'])
    conn = Connection(h.read, h.write, on_request=h.on_request)
    await conn.run()
    assert h.written[0]["error"]["code"] == -32603
    assert "secret" not in json.dumps(h.written[0])


def test_parse_rejects_non_object():
    with pytest.raises(RpcError):
        parse("[]")
