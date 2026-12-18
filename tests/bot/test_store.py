"""Tests for ``zenagent.bot.store``."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

from zenagent.bot.store import BotStore, ticket_state_to_permission_decision


def test_sqlite_file_enables_wal_mode(tmp_path: Path) -> None:
    db_path = tmp_path / "state" / "bot.db"
    with BotStore(db_path):
        pass
    conn = sqlite3.connect(db_path)
    try:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    finally:
        conn.close()
    assert str(mode).lower() == "wal"


def test_event_dedup_idempotency_and_expiry() -> None:
    t0 = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    with BotStore(":memory:") as store:
        assert store.record_event_if_new("feishu", "acc1", "evt_1", ttl_sec=60, now=t0) is True
        assert store.record_event_if_new("feishu", "acc1", "evt_1", ttl_sec=60, now=t0) is False
        # Different account or event id is treated as new
        assert store.record_event_if_new("feishu", "acc2", "evt_1", ttl_sec=60, now=t0) is True

        # After TTL expires, the same event_id is accepted again
        t1 = t0 + timedelta(seconds=61)
        assert store.record_event_if_new("feishu", "acc1", "evt_1", ttl_sec=60, now=t1) is True

        # Purge removes expired rows only
        removed = store.purge_expired_events(now=t1)
        assert removed == 1  # acc2/evt_1 expired at t0 + 60s


def test_session_routes_upsert_and_query() -> None:
    t0 = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    with BotStore(":memory:") as store:
        route = store.upsert_session_route(
            session_key="default:core:ops:feishu-ops:thread:oc_1:th_1",
            tenant_id="default",
            project_id="core",
            bot_id="ops",
            channel_id="feishu-ops",
            chat_id="oc_1",
            thread_id="th_1",
            session_path="/tmp/s1.jsonl",
            updated_at=t0,
        )
        assert store.get_session_route(route.session_key) == route

        store.upsert_session_route(
            session_key=route.session_key,
            tenant_id="default",
            project_id="core",
            bot_id="ops",
            channel_id="feishu-ops",
            chat_id="oc_1",
            thread_id="th_1",
            session_path="/tmp/s1_v2.jsonl",
            updated_at=t0 + timedelta(seconds=5),
        )
        updated = store.get_session_route(route.session_key)
        assert updated is not None and updated.session_path == "/tmp/s1_v2.jsonl"
        assert len(store.list_session_routes(bot_id="ops")) == 1


def test_approval_ticket_auth_nonce_replay_and_decision_mapping() -> None:
    t0 = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    with BotStore(":memory:") as store:
        ticket = store.create_ticket(
            trace_id="tr_1",
            session_key="s_key",
            bot_id="ops",
            request_id="req_1",
            tool_name="bash",
            args_preview="rm -rf build",
            risk_level="destructive",
            allowed_approvers={"users": ["u_owner"], "roles": ["admin", "oncall"]},
            channel_target={"channel_id": "feishu-ops", "chat_id": "oc_1"},
            ttl_sec=600,
            now=t0,
        )
        assert store.set_ticket_card_message_id(ticket.ticket_id, "om_card_1") is True

        # Wrong nonce does not mutate state
        bad_nonce = store.decide_ticket(
            ticket.ticket_id, "wrong", "u_owner", [], "approved", now=t0
        )
        assert bad_nonce.ok is False and bad_nonce.reason == "invalid_nonce"

        # Unauthorized actor does not mutate state
        unauth = store.decide_ticket(
            ticket.ticket_id, ticket.nonce, "u_guest", ["member"], "approved", now=t0
        )
        assert unauth.ok is False and unauth.reason == "unauthorized"
        still_pending = store.get_ticket(ticket.ticket_id)
        assert still_pending is not None and still_pending.state == "pending"

        # Role-authorized actor succeeds
        ok = store.decide_ticket(
            ticket.ticket_id,
            ticket.nonce,
            "u_alice",
            ["oncall"],
            "approved_session",
            now=t0 + timedelta(seconds=10),
        )
        assert ok.ok is True and ok.reason == "ok"
        assert ok.ticket is not None
        assert ok.ticket.state == "approved_session"
        assert ok.ticket.decided_by == "u_alice"
        assert ok.ticket.card_message_id == "om_card_1"

        # Replay fails with already_decided
        replay = store.decide_ticket(
            ticket.ticket_id,
            ticket.nonce,
            "u_owner",
            ["admin"],
            "denied",
            now=t0 + timedelta(seconds=11),
        )
        assert replay.ok is False and replay.reason == "already_decided"

    assert ticket_state_to_permission_decision("approved") == "allow"
    assert ticket_state_to_permission_decision("approved_session") == "always"
    assert ticket_state_to_permission_decision("denied") == "deny"
    assert ticket_state_to_permission_decision("expired") == "deny"
    assert ticket_state_to_permission_decision("orphaned") == "deny"


def test_approval_ticket_expiry_and_restart_orphaning() -> None:
    t0 = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    with BotStore(":memory:") as store:
        t_expire = store.create_ticket(
            trace_id="tr_e",
            session_key="s1",
            bot_id="ops",
            request_id="req_e",
            tool_name="write_file",
            args_preview="a.txt",
            risk_level="write",
            allowed_approvers={"roles": ["admin"]},
            channel_target={"channel_id": "feishu-ops", "chat_id": "oc_1"},
            ttl_sec=60,
            now=t0,
        )
        t_decide_late = store.create_ticket(
            trace_id="tr_l",
            session_key="s1",
            bot_id="ops",
            request_id="req_l",
            tool_name="write_file",
            args_preview="b.txt",
            risk_level="write",
            allowed_approvers={"roles": ["admin"]},
            channel_target={"channel_id": "feishu-ops", "chat_id": "oc_1"},
            ttl_sec=30,
            now=t0,
        )
        t_orphan = store.create_ticket(
            trace_id="tr_o",
            session_key="s2",
            bot_id="ops",
            request_id="req_o",
            tool_name="bash",
            args_preview="echo hi",
            risk_level="write",
            allowed_approvers={"roles": ["admin"]},
            channel_target={"channel_id": "feishu-ops", "chat_id": "oc_2"},
            ttl_sec=600,
            now=t0,
        )

        # Late decision triggers expiry
        late = store.decide_ticket(
            t_decide_late.ticket_id,
            t_decide_late.nonce,
            "u_admin",
            ["admin"],
            "approved",
            now=t0 + timedelta(seconds=31),
        )
        assert late.ok is False and late.reason == "expired"
        assert late.ticket is not None and late.ticket.state == "expired"

        # Sweep expires t_expire but leaves t_orphan pending
        expired = store.expire_pending_tickets(now=t0 + timedelta(seconds=61))
        assert [t.ticket_id for t in expired] == [t_expire.ticket_id]

        # Restart marks remaining pending tickets as orphaned
        orphaned = store.mark_pending_as_orphaned(now=t0 + timedelta(seconds=62))
        assert [t.ticket_id for t in orphaned] == [t_orphan.ticket_id]
        assert orphaned[0].state == "orphaned"

        assert len(store.list_tickets(state="expired")) == 2
        assert len(store.list_tickets(state="orphaned")) == 1
        assert len(store.list_tickets(state="pending")) == 0


def test_approval_ticket_concurrent_cas_only_one_wins(tmp_path: Path) -> None:
    db_path = tmp_path / "cas.db"
    t0 = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    with BotStore(db_path) as store:
        ticket = store.create_ticket(
            trace_id="tr_cas",
            session_key="s_cas",
            bot_id="ops",
            request_id="req_cas",
            tool_name="bash",
            args_preview="deploy",
            risk_level="destructive",
            allowed_approvers={"roles": ["admin"]},
            channel_target={"channel_id": "feishu-ops", "chat_id": "oc_1"},
            ttl_sec=600,
            now=t0,
        )

        def _worker(idx: int):
            return store.decide_ticket(
                ticket.ticket_id,
                ticket.nonce,
                f"admin_{idx}",
                ["admin"],
                "approved",
                now=t0 + timedelta(seconds=1),
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(_worker, range(8)))

        winners = [r for r in results if r.ok]
        losers = [r for r in results if not r.ok]
        assert len(winners) == 1
        assert len(losers) == 7
        assert all(r.reason == "already_decided" for r in losers)


def test_audit_logs_append_and_trace_query() -> None:
    with BotStore(":memory:") as store:
        e1 = store.append_audit_log(
            trace_id="tr_100",
            session_key="s1",
            bot_id="ops",
            event_type="ingress",
            summary="received message",
            detail={"chat_id": "oc_1"},
        )
        e2 = store.append_audit_log(
            trace_id="tr_100",
            session_key="s1",
            bot_id="ops",
            event_type="delivery",
            summary="sent card",
            detail={"message_id": "om_9"},
        )
        store.append_audit_log(
            trace_id="tr_200",
            session_key="s2",
            bot_id="other",
            event_type="ingress",
            summary="other bot",
        )

        logs = store.query_audit_logs(trace_id="tr_100")
        assert [e.id for e in logs] == [e1.id, e2.id]
        assert logs[0].detail == {"chat_id": "oc_1"}
        assert len(store.query_audit_logs(bot_id="other")) == 1


def test_trigger_run_queries_can_scope_by_bot() -> None:
    t0 = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    t1 = t0 + timedelta(seconds=60)
    with BotStore(":memory:") as store:
        assert store.record_trigger_run_if_new(
            trigger_id="daily",
            bot_id="bot-a",
            idempotency_key="k-a",
            scheduled_at=t0,
            started_at=t0,
        )
        assert store.record_trigger_run_if_new(
            trigger_id="daily",
            bot_id="bot-b",
            idempotency_key="k-b",
            scheduled_at=t1,
            started_at=t1,
        )

        active_a = store.get_active_trigger_run("daily", bot_id="bot-a")
        active_b = store.get_active_trigger_run("daily", bot_id="bot-b")
        assert active_a is not None and active_a.idempotency_key == "k-a"
        assert active_b is not None and active_b.idempotency_key == "k-b"
        assert store.get_last_trigger_run("daily", bot_id="bot-a").idempotency_key == "k-a"
        assert store.get_last_trigger_run("daily", bot_id="bot-b").idempotency_key == "k-b"
        assert store.get_last_trigger_run("daily").idempotency_key == "k-b"


def test_fail_running_trigger_runs_only_touches_running() -> None:
    t0 = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    with BotStore(":memory:") as store:
        assert store.record_trigger_run_if_new(
            trigger_id="daily",
            bot_id="bot-a",
            idempotency_key="running",
            scheduled_at=t0,
            started_at=t0,
        )
        assert store.record_trigger_run_if_new(
            trigger_id="daily",
            bot_id="bot-a",
            idempotency_key="completed",
            scheduled_at=t0,
            state="completed",
        )
        assert store.fail_running_trigger_runs(now=t0) == 1
        failed = store.get_trigger_run_by_key("running")
        completed = store.get_trigger_run_by_key("completed")
        assert failed is not None and failed.state == "failed"
        assert failed.ended_at is not None
        assert failed.summary
        assert completed is not None and completed.state == "completed"
