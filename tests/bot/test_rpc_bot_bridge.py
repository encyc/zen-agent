"""Tests for the host-level ``bot`` RPC bridge (design §4.2).

Covers status (offline + with a live control plane), sessions.list/read over
the BotStore, approvals.list from both the control plane and the SQLite
fallback, and approvals.decide's decision mapping and refusals.
"""

from __future__ import annotations

import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from zenagent.bot.approvals import ApprovalService, LocalControlPlane
from zenagent.bot.store import BotStore
from zenagent.cli.rpc.bot_bridge import bot_dispatch


@contextmanager
def _short_socket_dir() -> Iterator[Path]:
    """AF_UNIX caps path length (~104 bytes); pytest's tmp_path can exceed it."""
    with tempfile.TemporaryDirectory(prefix="zbb-") as name:
        yield Path(name)


class _FakeHost:
    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    def _send(self, payload: dict) -> None:
        self.frames.append(payload)


async def _call(request: dict[str, Any]) -> dict[str, Any]:
    host = _FakeHost()
    await bot_dispatch(host, request, request.get("id", "r1"))
    assert len(host.frames) == 1
    return host.frames[0]


def _store_with_session(tmp_path: Path) -> tuple[BotStore, Path]:
    store = BotStore(tmp_path / "gateway.db")
    session_path = tmp_path / "session.jsonl"
    session_path.write_text("", encoding="utf-8")
    store.upsert_session_route(
        session_key="t1:p1:bot-1:dingtalk:c1:",
        tenant_id="t1",
        project_id="p1",
        bot_id="bot-1",
        channel_id="dingtalk",
        chat_id="c1",
        thread_id="",
        session_path=str(session_path),
    )
    return store, session_path


@pytest.mark.asyncio
async def test_status_offline_when_no_control_socket(tmp_path: Path) -> None:
    frame = await _call(
        {
            "type": "bot",
            "id": "r1",
            "op": "status",
            "socket": str(tmp_path / "nope.sock"),
        }
    )
    assert frame["ok"] is True
    assert frame["running"] is False
    assert frame["source"] == "offline"


@pytest.mark.asyncio
async def test_status_running_with_live_control_plane(tmp_path: Path) -> None:
    store = BotStore(tmp_path / "gateway.db")
    with _short_socket_dir() as sock_dir:
        socket_path = sock_dir / "ctl.sock"
        cp = LocalControlPlane(ApprovalService(store), socket_path=socket_path)
        await cp.start()
        try:
            frame = await _call(
                {"type": "bot", "id": "r1", "op": "status", "socket": str(socket_path)}
            )
            assert frame["ok"] is True
            assert frame["running"] is True
        finally:
            await cp.stop()
            store.close()


@pytest.mark.asyncio
async def test_sessions_list_and_read(tmp_path: Path) -> None:
    store, session_path = _store_with_session(tmp_path)
    db = str(tmp_path / "gateway.db")
    try:
        listed = await _call(
            {"type": "bot", "id": "r1", "op": "sessions.list", "db": db}
        )
        assert listed["ok"] is True
        sessions = listed["sessions"]
        assert len(sessions) == 1
        assert sessions[0]["session_key"] == "t1:p1:bot-1:dingtalk:c1:"
        assert sessions[0]["bot_id"] == "bot-1"

        read = await _call(
            {
                "type": "bot",
                "id": "r2",
                "op": "sessions.read",
                "db": db,
                "session_key": sessions[0]["session_key"],
            }
        )
        assert read["ok"] is True
        assert read["read_only"] is True
        assert read["session_path"] == str(session_path)
        assert read["transcript"] == []

        missing = await _call(
            {
                "type": "bot",
                "id": "r3",
                "op": "sessions.read",
                "db": db,
                "session_key": "unknown",
            }
        )
        assert missing["ok"] is False
        assert missing["error"]["code"] == "session_not_found"
    finally:
        store.close()


@pytest.mark.asyncio
async def test_sessions_list_empty_without_a_store(tmp_path: Path) -> None:
    frame = await _call(
        {
            "type": "bot",
            "id": "r1",
            "op": "sessions.list",
            "db": str(tmp_path / "absent.db"),
        }
    )
    assert frame == {"type": "result", "id": "r1", "ok": True, "sessions": []}


@pytest.mark.asyncio
async def test_approvals_list_sqlite_fallback_and_control_plane(tmp_path: Path) -> None:
    store = BotStore(tmp_path / "gateway.db")
    db = str(tmp_path / "gateway.db")
    sock_dir = _short_socket_dir()
    socket = sock_dir.__enter__() / "ctl.sock"
    ticket = store.create_ticket(
        trace_id="trace_1",
        session_key="t1:p1:bot-1:dingtalk:c1:",
        bot_id="bot-1",
        request_id="req_1",
        tool_name="bash",
        args_preview='{"cmd":"ls"}',
        risk_level="high",
        allowed_approvers={"roles": ["admin"]},
        channel_target={"channel_id": "mock", "chat_id": "1"},
        ttl_sec=120,
    )
    try:
        fallback = await _call(
            {
                "type": "bot",
                "id": "r1",
                "op": "approvals.list",
                "db": db,
                "socket": str(socket),
                "state": "pending",
            }
        )
        assert fallback["ok"] is True
        assert fallback["source"] == "sqlite"
        assert [t["ticket_id"] for t in fallback["tickets"]] == [ticket.ticket_id]

        cp = LocalControlPlane(ApprovalService(store), socket_path=socket)
        await cp.start()
        try:
            live = await _call(
                {
                    "type": "bot",
                    "id": "r2",
                    "op": "approvals.list",
                    "db": db,
                    "socket": str(socket),
                    "state": "pending",
                }
            )
            assert live["ok"] is True
            assert live["source"] == "control_plane"
        finally:
            await cp.stop()
    finally:
        store.close()
        sock_dir.__exit__(None, None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("decision", "expected_state"),
    [("allow", "approved"), ("always", "approved_session"), ("deny", "denied")],
)
async def test_approvals_decide_maps_decisions(
    tmp_path: Path, decision: str, expected_state: str
) -> None:
    store = BotStore(tmp_path / "gateway.db")
    with _short_socket_dir() as sock_dir:
        socket = sock_dir / "ctl.sock"
        cp = LocalControlPlane(ApprovalService(store), socket_path=socket)
        await cp.start()
        try:
            ticket = store.create_ticket(
                trace_id="trace_d",
                session_key="t1:p1:bot-1:dingtalk:c1:",
                bot_id="bot-1",
                request_id="req_d",
                tool_name="bash",
                args_preview='{"cmd":"ls"}',
                risk_level="high",
                allowed_approvers={"roles": ["admin"], "users": ["u_admin"]},
                channel_target={"channel_id": "mock", "chat_id": "1"},
                ttl_sec=120,
            )
            frame = await _call(
                {
                    "type": "bot",
                    "id": "r1",
                    "op": "approvals.decide",
                    "socket": str(socket),
                    "ticket_id": ticket.ticket_id,
                    "decision": decision,
                    "actor_id": "u_admin",
                }
            )
            assert frame["ok"] is True
            row = store.get_ticket(ticket.ticket_id)
            assert row is not None and row.state == expected_state
        finally:
            await cp.stop()
            store.close()


@pytest.mark.asyncio
async def test_approvals_decide_refusals(tmp_path: Path) -> None:
    missing_id = await _call(
        {
            "type": "bot",
            "id": "r1",
            "op": "approvals.decide",
            "ticket_id": "",
            "decision": "allow",
        }
    )
    assert missing_id["ok"] is False
    assert missing_id["error"]["code"] == "missing_ticket_id"

    bad_decision = await _call(
        {
            "type": "bot",
            "id": "r2",
            "op": "approvals.decide",
            "ticket_id": "t-1",
            "decision": "maybe",
            "socket": str(tmp_path / "ctl.sock"),
        }
    )
    assert bad_decision["ok"] is False
    assert bad_decision["error"]["code"] == "invalid_decision"

    offline = await _call(
        {
            "type": "bot",
            "id": "r3",
            "op": "approvals.decide",
            "ticket_id": "t-1",
            "decision": "allow",
            "socket": str(tmp_path / "offline.sock"),
        }
    )
    assert offline["ok"] is False
    assert offline["error"]["code"] == "gateway_offline"

    unknown = await _call({"type": "bot", "id": "r4", "op": "bogus"})
    assert unknown["ok"] is False
    assert unknown["error"]["code"] == "unknown_op"


@pytest.mark.asyncio
async def test_bot_kind_is_dispatched_by_ops_ext(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``dispatch_host_async_op`` routes kind=bot to the bridge."""
    from zenagent.cli.rpc.ops_ext import dispatch_host_async_op

    host = _FakeHost()
    handled = await dispatch_host_async_op(
        host,
        "bot",
        {
            "type": "bot",
            "id": "r9",
            "op": "sessions.list",
            "db": "/nonexistent/gateway.db",
        },
        "r9",
    )
    assert handled is True
    assert host.frames[0]["ok"] is True
    assert host.frames[0]["sessions"] == []
