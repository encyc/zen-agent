"""SQLite WAL state store for Local Bot Gateway (zero external dependencies).

Provides four core tables aligned with design spec §§6.2 & 12.2:
- ``event_dedup``: idempotent inbound event/callback deduplication with TTL
- ``session_routes``: deterministic SessionKey -> JSONL session_path metadata
- ``approval_tickets``: persistent HITL approval state machine with atomic CAS
- ``audit_logs``: trace-indexed observability records for ``zen bot logs``
"""

from __future__ import annotations

import hmac
import json
import secrets
import sqlite3
import threading
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Self

TicketState = Literal[
    "pending",
    "approved",
    "approved_session",
    "denied",
    "expired",
    "orphaned",
]
TicketDecision = Literal["approved", "approved_session", "denied"]
PermissionDecision = Literal["allow", "always", "deny"]

_VALID_DECISIONS = frozenset({"approved", "approved_session", "denied"})
_MAX_ROOM_MESSAGES = 500

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS event_dedup (
    channel_type TEXT NOT NULL,
    account_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    PRIMARY KEY (channel_type, account_id, event_id)
);
CREATE INDEX IF NOT EXISTS idx_event_dedup_expires ON event_dedup (expires_at);

CREATE TABLE IF NOT EXISTS session_routes (
    session_key TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    bot_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    thread_id TEXT,
    session_path TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_session_routes_bot ON session_routes (bot_id, updated_at);

CREATE TABLE IF NOT EXISTS approval_tickets (
    ticket_id TEXT PRIMARY KEY,
    nonce TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    session_key TEXT NOT NULL,
    bot_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    args_preview TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    allowed_approvers_json TEXT NOT NULL,
    channel_target_json TEXT NOT NULL,
    card_message_id TEXT,
    state TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_approval_tickets_state ON approval_tickets (state, expires_at);
CREATE INDEX IF NOT EXISTS idx_approval_tickets_session ON approval_tickets (session_key, created_at);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id TEXT NOT NULL,
    session_key TEXT NOT NULL,
    bot_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    summary TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_logs_trace ON audit_logs (trace_id, id);
CREATE INDEX IF NOT EXISTS idx_audit_logs_bot ON audit_logs (bot_id, id);

CREATE TABLE IF NOT EXISTS trigger_runs (
    id TEXT PRIMARY KEY,
    trigger_id TEXT NOT NULL,
    bot_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    scheduled_at TEXT NOT NULL,
    started_at TEXT,
    ended_at TEXT,
    state TEXT NOT NULL,
    trace_id TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_trigger_runs_trigger
    ON trigger_runs (trigger_id, scheduled_at DESC);
CREATE INDEX IF NOT EXISTS idx_trigger_runs_state
    ON trigger_runs (trigger_id, state);

CREATE TABLE IF NOT EXISTS usage_daily (
    day TEXT NOT NULL,
    bot_id TEXT NOT NULL,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    runs INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (day, bot_id)
);

CREATE TABLE IF NOT EXISTS room_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL,
    sender_id TEXT NOT NULL DEFAULT '',
    sender_name TEXT NOT NULL DEFAULT '',
    bot_id TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    card_json TEXT,
    parent_message_id INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_room_messages_trace ON room_messages (trace_id, id);
"""


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    if now.tzinfo is None:
        return now.replace(tzinfo=UTC)
    return now.astimezone(UTC)


def _fmt_dt(dt: datetime) -> str:
    return _utc_now(dt).strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def _parse_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    return datetime.fromisoformat(raw).astimezone(UTC)


def ticket_state_to_permission_decision(state: TicketState) -> PermissionDecision:
    """Map ``ApprovalTicket.state`` to ``PermissionBroker`` / ``ApprovalRouter`` decision."""
    if state == "approved":
        return "allow"
    if state == "approved_session":
        return "always"
    return "deny"


# --------------------------------------------------------------- record types


@dataclass(frozen=True)
class SessionRouteRecord:
    session_key: str
    tenant_id: str
    project_id: str
    bot_id: str
    channel_id: str
    chat_id: str
    thread_id: str | None
    session_path: str
    updated_at: datetime


@dataclass(frozen=True)
class ApprovalTicket:
    ticket_id: str
    nonce: str
    trace_id: str
    session_key: str
    bot_id: str
    request_id: str
    tool_name: str
    args_preview: str
    risk_level: str
    allowed_approvers_json: str
    channel_target_json: str
    card_message_id: str | None
    state: TicketState
    expires_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    created_at: datetime

    @property
    def allowed_approvers(self) -> dict[str, list[str]]:
        return _parse_allowed_approvers(self.allowed_approvers_json)

    @property
    def channel_target(self) -> dict[str, Any]:
        return json.loads(self.channel_target_json) if self.channel_target_json else {}


@dataclass(frozen=True)
class TicketDecisionResult:
    ok: bool
    reason: Literal[
        "ok",
        "not_found",
        "invalid_state",
        "invalid_nonce",
        "expired",
        "unauthorized",
        "already_decided",
    ]
    ticket: ApprovalTicket | None = None


TriggerRunState = Literal[
    "running",
    "completed",
    "failed",
    "skipped_quiet_hours",
    "skipped_busy",
    "cancelled",
]


@dataclass(frozen=True)
class TriggerRunRecord:
    """One persisted trigger execution slot (idempotency anchor)."""

    id: str
    trigger_id: str
    bot_id: str
    idempotency_key: str
    scheduled_at: datetime
    started_at: datetime | None
    ended_at: datetime | None
    state: TriggerRunState
    trace_id: str
    summary: str
    error: str | None


@dataclass(frozen=True)
class UsageDailyRecord:
    """Per-day per-bot usage ledger row."""

    day: str
    bot_id: str
    tokens_in: int
    tokens_out: int
    cost_usd: float
    runs: int
    updated_at: datetime


@dataclass(frozen=True)
class AuditLogEntry:
    id: int
    trace_id: str
    session_key: str
    bot_id: str
    event_type: str
    summary: str
    detail_json: str
    created_at: datetime

    @property
    def detail(self) -> dict[str, Any]:
        return json.loads(self.detail_json) if self.detail_json else {}


@dataclass(frozen=True)
class RoomMessageRecord:
    """One persisted message in the Desktop Collaboration Room timeline."""

    id: int
    trace_id: str
    source: str
    sender_id: str
    sender_name: str
    bot_id: str
    text: str
    card_json: str | None
    parent_message_id: int | None
    created_at: datetime

    @property
    def card(self) -> dict[str, Any] | None:
        return json.loads(self.card_json) if self.card_json else None


# ------------------------------------------------------------- helper parsers


def _serialize_allowed_approvers(
    allowed_approvers: Mapping[str, Sequence[str]] | Sequence[str] | str,
) -> str:
    if isinstance(allowed_approvers, str):
        return allowed_approvers
    if isinstance(allowed_approvers, Mapping):
        payload = {
            "users": [str(u) for u in allowed_approvers.get("users", ())],
            "roles": [str(r) for r in allowed_approvers.get("roles", ())],
        }
        return json.dumps(payload, ensure_ascii=False)
    return json.dumps(
        {"users": [str(u) for u in allowed_approvers], "roles": []},
        ensure_ascii=False,
    )


def _parse_allowed_approvers(raw: str) -> dict[str, list[str]]:
    if not raw:
        return {"users": [], "roles": []}
    data = json.loads(raw)
    if isinstance(data, list):
        return {"users": [str(x) for x in data], "roles": []}
    if isinstance(data, dict):
        return {
            "users": [str(x) for x in data.get("users", [])],
            "roles": [str(x) for x in data.get("roles", [])],
        }
    return {"users": [], "roles": []}


def _is_authorized_actor(
    allowed_approvers_json: str,
    actor_id: str,
    actor_roles: Sequence[str],
) -> bool:
    allowed = _parse_allowed_approvers(allowed_approvers_json)
    users = set(allowed["users"])
    roles = set(allowed["roles"])
    if not users and not roles:
        return False
    if actor_id and actor_id in users:
        return True
    return bool(roles.intersection(str(r) for r in actor_roles))


def _row_to_route(row: sqlite3.Row) -> SessionRouteRecord:
    return SessionRouteRecord(
        session_key=row["session_key"],
        tenant_id=row["tenant_id"],
        project_id=row["project_id"],
        bot_id=row["bot_id"],
        channel_id=row["channel_id"],
        chat_id=row["chat_id"],
        thread_id=row["thread_id"],
        session_path=row["session_path"],
        updated_at=_parse_dt(row["updated_at"]) or _utc_now(),
    )


def _row_to_ticket(row: sqlite3.Row) -> ApprovalTicket:
    return ApprovalTicket(
        ticket_id=row["ticket_id"],
        nonce=row["nonce"],
        trace_id=row["trace_id"],
        session_key=row["session_key"],
        bot_id=row["bot_id"],
        request_id=row["request_id"],
        tool_name=row["tool_name"],
        args_preview=row["args_preview"],
        risk_level=row["risk_level"],
        allowed_approvers_json=row["allowed_approvers_json"],
        channel_target_json=row["channel_target_json"],
        card_message_id=row["card_message_id"],
        state=row["state"],
        expires_at=_parse_dt(row["expires_at"]) or _utc_now(),
        decided_by=row["decided_by"],
        decided_at=_parse_dt(row["decided_at"]),
        created_at=_parse_dt(row["created_at"]) or _utc_now(),
    )


def _row_to_trigger_run(row: sqlite3.Row) -> TriggerRunRecord:
    return TriggerRunRecord(
        id=row["id"],
        trigger_id=row["trigger_id"],
        bot_id=row["bot_id"],
        idempotency_key=row["idempotency_key"],
        scheduled_at=_parse_dt(row["scheduled_at"]) or _utc_now(),
        started_at=_parse_dt(row["started_at"]),
        ended_at=_parse_dt(row["ended_at"]),
        state=row["state"],
        trace_id=row["trace_id"],
        summary=row["summary"],
        error=row["error"],
    )


def _row_to_usage_daily(row: sqlite3.Row) -> UsageDailyRecord:
    return UsageDailyRecord(
        day=row["day"],
        bot_id=row["bot_id"],
        tokens_in=int(row["tokens_in"]),
        tokens_out=int(row["tokens_out"]),
        cost_usd=float(row["cost_usd"]),
        runs=int(row["runs"]),
        updated_at=_parse_dt(row["updated_at"]) or _utc_now(),
    )


def _row_to_audit(row: sqlite3.Row) -> AuditLogEntry:
    return AuditLogEntry(
        id=int(row["id"]),
        trace_id=row["trace_id"],
        session_key=row["session_key"],
        bot_id=row["bot_id"],
        event_type=row["event_type"],
        summary=row["summary"],
        detail_json=row["detail_json"],
        created_at=_parse_dt(row["created_at"]) or _utc_now(),
    )


def _row_to_room_message(row: sqlite3.Row) -> RoomMessageRecord:
    parent_raw = row["parent_message_id"]
    return RoomMessageRecord(
        id=int(row["id"]),
        trace_id=row["trace_id"],
        source=row["source"],
        sender_id=row["sender_id"],
        sender_name=row["sender_name"],
        bot_id=row["bot_id"],
        text=row["text"],
        card_json=row["card_json"],
        parent_message_id=int(parent_raw) if parent_raw is not None else None,
        created_at=_parse_dt(row["created_at"]) or _utc_now(),
    )


# ------------------------------------------------------------------ BotStore


class BotStore:
    """Thread-safe SQLite WAL state store for ``zenagent.bot``."""

    def __init__(self, db_path: Path | str = ":memory:") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self._db_path,
            check_same_thread=False,
            isolation_level=None,
            timeout=10.0,
        )
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            if self._db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(_SCHEMA_SQL)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # ----------------------------------------------------------- event_dedup

    def record_event_if_new(
        self,
        channel_type: str,
        account_id: str,
        event_id: str,
        *,
        ttl_sec: int = 86400,
        now: datetime | None = None,
    ) -> bool:
        """Record an event key if unseen or expired; return ``True`` iff new."""
        ts = _utc_now(now)
        now_s = _fmt_dt(ts)
        exp_s = _fmt_dt(ts + timedelta(seconds=ttl_sec))
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    "DELETE FROM event_dedup "
                    "WHERE channel_type = ? AND account_id = ? AND event_id = ? "
                    "AND expires_at <= ?",
                    (channel_type, account_id, event_id, now_s),
                )
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO event_dedup "
                    "(channel_type, account_id, event_id, expires_at) "
                    "VALUES (?, ?, ?, ?)",
                    (channel_type, account_id, event_id, exp_s),
                )
                self._conn.execute("COMMIT")
                return cur.rowcount == 1
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def purge_expired_events(self, *, now: datetime | None = None) -> int:
        """Delete expired rows from ``event_dedup`` and return the count removed."""
        now_s = _fmt_dt(_utc_now(now))
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM event_dedup WHERE expires_at <= ?",
                (now_s,),
            )
            return cur.rowcount

    # -------------------------------------------------------- session_routes

    def upsert_session_route(
        self,
        *,
        session_key: str,
        tenant_id: str,
        project_id: str,
        bot_id: str,
        channel_id: str,
        chat_id: str,
        thread_id: str | None,
        session_path: str,
        updated_at: datetime | None = None,
    ) -> SessionRouteRecord:
        """Insert or update a ``session_routes`` row."""
        ts = _utc_now(updated_at)
        ts_s = _fmt_dt(ts)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO session_routes (
                    session_key, tenant_id, project_id, bot_id,
                    channel_id, chat_id, thread_id, session_path, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_key) DO UPDATE SET
                    tenant_id = excluded.tenant_id,
                    project_id = excluded.project_id,
                    bot_id = excluded.bot_id,
                    channel_id = excluded.channel_id,
                    chat_id = excluded.chat_id,
                    thread_id = excluded.thread_id,
                    session_path = excluded.session_path,
                    updated_at = excluded.updated_at
                """,
                (
                    session_key,
                    tenant_id,
                    project_id,
                    bot_id,
                    channel_id,
                    chat_id,
                    thread_id,
                    session_path,
                    ts_s,
                ),
            )
        return SessionRouteRecord(
            session_key=session_key,
            tenant_id=tenant_id,
            project_id=project_id,
            bot_id=bot_id,
            channel_id=channel_id,
            chat_id=chat_id,
            thread_id=thread_id,
            session_path=session_path,
            updated_at=ts,
        )

    def get_session_route(self, session_key: str) -> SessionRouteRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM session_routes WHERE session_key = ?",
                (session_key,),
            ).fetchone()
        return _row_to_route(row) if row is not None else None

    def list_session_routes(
        self,
        *,
        bot_id: str | None = None,
        limit: int = 100,
    ) -> list[SessionRouteRecord]:
        with self._lock:
            if bot_id is not None:
                rows = self._conn.execute(
                    "SELECT * FROM session_routes WHERE bot_id = ? "
                    "ORDER BY updated_at DESC LIMIT ?",
                    (bot_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM session_routes ORDER BY updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [_row_to_route(r) for r in rows]

    # ------------------------------------------------------ approval_tickets

    def create_ticket(
        self,
        *,
        trace_id: str,
        session_key: str,
        bot_id: str,
        request_id: str,
        tool_name: str,
        args_preview: str,
        risk_level: str,
        allowed_approvers: Mapping[str, Sequence[str]] | Sequence[str] | str,
        channel_target: Mapping[str, Any] | str,
        ttl_sec: int = 600,
        ticket_id: str | None = None,
        nonce: str | None = None,
        card_message_id: str | None = None,
        now: datetime | None = None,
    ) -> ApprovalTicket:
        """Create and persist a new ``pending`` approval ticket."""
        ts = _utc_now(now)
        exp = ts + timedelta(seconds=ttl_sec)
        tid = ticket_id or f"tkt_{uuid.uuid4().hex[:16]}"
        tok = nonce or secrets.token_urlsafe(18)
        approvers_json = _serialize_allowed_approvers(allowed_approvers)
        target_json = (
            channel_target
            if isinstance(channel_target, str)
            else json.dumps(dict(channel_target), ensure_ascii=False)
        )
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO approval_tickets (
                    ticket_id, nonce, trace_id, session_key, bot_id, request_id,
                    tool_name, args_preview, risk_level, allowed_approvers_json,
                    channel_target_json, card_message_id, state, expires_at,
                    decided_by, decided_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, NULL, NULL, ?)
                """,
                (
                    tid,
                    tok,
                    trace_id,
                    session_key,
                    bot_id,
                    request_id,
                    tool_name,
                    args_preview,
                    risk_level,
                    approvers_json,
                    target_json,
                    card_message_id,
                    _fmt_dt(exp),
                    _fmt_dt(ts),
                ),
            )
        return ApprovalTicket(
            ticket_id=tid,
            nonce=tok,
            trace_id=trace_id,
            session_key=session_key,
            bot_id=bot_id,
            request_id=request_id,
            tool_name=tool_name,
            args_preview=args_preview,
            risk_level=risk_level,
            allowed_approvers_json=approvers_json,
            channel_target_json=target_json,
            card_message_id=card_message_id,
            state="pending",
            expires_at=exp,
            decided_by=None,
            decided_at=None,
            created_at=ts,
        )

    def set_ticket_card_message_id(self, ticket_id: str, card_message_id: str) -> bool:
        """Attach the sent IM card message id to a ticket."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE approval_tickets SET card_message_id = ? WHERE ticket_id = ?",
                (card_message_id, ticket_id),
            )
            return cur.rowcount == 1

    def get_ticket(self, ticket_id: str) -> ApprovalTicket | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM approval_tickets WHERE ticket_id = ?",
                (ticket_id,),
            ).fetchone()
        return _row_to_ticket(row) if row is not None else None

    def decide_ticket(
        self,
        ticket_id: str,
        nonce: str,
        actor_id: str,
        actor_roles: Sequence[str],
        new_state: TicketDecision,
        *,
        now: datetime | None = None,
    ) -> TicketDecisionResult:
        """Atomically validate and transition a ``pending`` approval ticket."""
        if new_state not in _VALID_DECISIONS:
            return TicketDecisionResult(ok=False, reason="invalid_state")
        ts = _utc_now(now)
        ts_s = _fmt_dt(ts)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    "SELECT * FROM approval_tickets WHERE ticket_id = ?",
                    (ticket_id,),
                ).fetchone()
                if row is None:
                    self._conn.execute("ROLLBACK")
                    return TicketDecisionResult(ok=False, reason="not_found")
                ticket = _row_to_ticket(row)
                if ticket.state != "pending":
                    self._conn.execute("ROLLBACK")
                    return TicketDecisionResult(
                        ok=False, reason="already_decided", ticket=ticket
                    )
                if not hmac.compare_digest(ticket.nonce, nonce):
                    self._conn.execute("ROLLBACK")
                    return TicketDecisionResult(
                        ok=False, reason="invalid_nonce", ticket=ticket
                    )
                if ticket.expires_at <= ts:
                    self._conn.execute(
                        "UPDATE approval_tickets SET state = 'expired', decided_at = ? "
                        "WHERE ticket_id = ? AND state = 'pending'",
                        (ts_s, ticket_id),
                    )
                    updated = self._conn.execute(
                        "SELECT * FROM approval_tickets WHERE ticket_id = ?",
                        (ticket_id,),
                    ).fetchone()
                    self._conn.execute("COMMIT")
                    return TicketDecisionResult(
                        ok=False,
                        reason="expired",
                        ticket=_row_to_ticket(updated) if updated else ticket,
                    )
                if not _is_authorized_actor(
                    ticket.allowed_approvers_json, actor_id, actor_roles
                ):
                    self._conn.execute("ROLLBACK")
                    return TicketDecisionResult(
                        ok=False, reason="unauthorized", ticket=ticket
                    )
                cur = self._conn.execute(
                    "UPDATE approval_tickets "
                    "SET state = ?, decided_by = ?, decided_at = ? "
                    "WHERE ticket_id = ? AND state = 'pending' AND nonce = ?",
                    (new_state, actor_id, ts_s, ticket_id, nonce),
                )
                updated_row = self._conn.execute(
                    "SELECT * FROM approval_tickets WHERE ticket_id = ?",
                    (ticket_id,),
                ).fetchone()
                self._conn.execute("COMMIT")
                updated_ticket = _row_to_ticket(updated_row) if updated_row else ticket
                if cur.rowcount != 1:
                    return TicketDecisionResult(
                        ok=False, reason="already_decided", ticket=updated_ticket
                    )
                return TicketDecisionResult(ok=True, reason="ok", ticket=updated_ticket)
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def expire_pending_tickets(self, *, now: datetime | None = None) -> list[ApprovalTicket]:
        """Mark all overdue ``pending`` tickets as ``expired`` and return them."""
        ts_s = _fmt_dt(_utc_now(now))
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                rows = self._conn.execute(
                    "SELECT ticket_id FROM approval_tickets "
                    "WHERE state = 'pending' AND expires_at <= ?",
                    (ts_s,),
                ).fetchall()
                if not rows:
                    self._conn.execute("COMMIT")
                    return []
                ids = [r["ticket_id"] for r in rows]
                placeholders = ",".join("?" for _ in ids)
                self._conn.execute(
                    f"UPDATE approval_tickets SET state = 'expired', decided_at = ? "
                    f"WHERE state = 'pending' AND ticket_id IN ({placeholders})",
                    (ts_s, *ids),
                )
                updated = self._conn.execute(
                    f"SELECT * FROM approval_tickets WHERE ticket_id IN ({placeholders}) "
                    "ORDER BY created_at ASC",
                    ids,
                ).fetchall()
                self._conn.execute("COMMIT")
                return [_row_to_ticket(r) for r in updated]
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def mark_pending_as_orphaned(self, *, now: datetime | None = None) -> list[ApprovalTicket]:
        """Mark all ``pending`` tickets as ``orphaned`` after a gateway restart."""
        ts_s = _fmt_dt(_utc_now(now))
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                rows = self._conn.execute(
                    "SELECT ticket_id FROM approval_tickets WHERE state = 'pending'"
                ).fetchall()
                if not rows:
                    self._conn.execute("COMMIT")
                    return []
                ids = [r["ticket_id"] for r in rows]
                placeholders = ",".join("?" for _ in ids)
                self._conn.execute(
                    f"UPDATE approval_tickets SET state = 'orphaned', decided_at = ? "
                    f"WHERE state = 'pending' AND ticket_id IN ({placeholders})",
                    (ts_s, *ids),
                )
                updated = self._conn.execute(
                    f"SELECT * FROM approval_tickets WHERE ticket_id IN ({placeholders}) "
                    "ORDER BY created_at ASC",
                    ids,
                ).fetchall()
                self._conn.execute("COMMIT")
                return [_row_to_ticket(r) for r in updated]
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def list_tickets(
        self,
        *,
        state: TicketState | None = None,
        bot_id: str | None = None,
        session_key: str | None = None,
        limit: int = 100,
    ) -> list[ApprovalTicket]:
        """List approval tickets filtered by optional state, bot_id, or session_key."""
        clauses: list[str] = []
        params: list[Any] = []
        if state is not None:
            clauses.append("state = ?")
            params.append(state)
        if bot_id is not None:
            clauses.append("bot_id = ?")
            params.append(bot_id)
        if session_key is not None:
            clauses.append("session_key = ?")
            params.append(session_key)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM approval_tickets{where} ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_ticket(r) for r in rows]

    # ------------------------------------------------------------ audit_logs

    def append_audit_log(
        self,
        *,
        trace_id: str,
        session_key: str,
        bot_id: str,
        event_type: str,
        summary: str,
        detail: Mapping[str, Any] | str | None = None,
        created_at: datetime | None = None,
    ) -> AuditLogEntry:
        """Append an observability audit record."""
        ts = _utc_now(created_at)
        detail_json = (
            detail
            if isinstance(detail, str)
            else json.dumps(dict(detail) if detail is not None else {}, ensure_ascii=False)
        )
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO audit_logs (
                    trace_id, session_key, bot_id, event_type,
                    summary, detail_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (trace_id, session_key, bot_id, event_type, summary, detail_json, _fmt_dt(ts)),
            )
            row_id = int(cur.lastrowid or 0)
        return AuditLogEntry(
            id=row_id,
            trace_id=trace_id,
            session_key=session_key,
            bot_id=bot_id,
            event_type=event_type,
            summary=summary,
            detail_json=detail_json,
            created_at=ts,
        )

    def query_audit_logs(
        self,
        *,
        trace_id: str | None = None,
        bot_id: str | None = None,
        session_key: str | None = None,
        event_type: str | None = None,
        limit: int = 100,
    ) -> list[AuditLogEntry]:
        """Query audit logs ordered chronologically (for ``zen bot logs --trace``)."""
        clauses: list[str] = []
        params: list[Any] = []
        if trace_id is not None:
            clauses.append("trace_id = ?")
            params.append(trace_id)
        if bot_id is not None:
            clauses.append("bot_id = ?")
            params.append(bot_id)
        if session_key is not None:
            clauses.append("session_key = ?")
            params.append(session_key)
        if event_type is not None:
            clauses.append("event_type = ?")
            params.append(event_type)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM audit_logs{where} ORDER BY id ASC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_audit(r) for r in rows]

    # --------------------------------------------------------- trigger_runs

    def record_trigger_run_if_new(
        self,
        *,
        trigger_id: str,
        bot_id: str,
        idempotency_key: str,
        scheduled_at: datetime | None = None,
        started_at: datetime | None = None,
        state: TriggerRunState = "running",
        trace_id: str = "",
        summary: str = "",
        error: str | None = None,
        run_id: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Insert a trigger run unless its ``idempotency_key`` already exists."""
        ts = _utc_now(now)
        scheduled = _utc_now(scheduled_at if scheduled_at is not None else ts)
        started = _fmt_dt(started_at if started_at is not None else ts)
        rid = run_id or f"tr_{uuid.uuid4().hex[:16]}"
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO trigger_runs (
                    id, trigger_id, bot_id, idempotency_key, scheduled_at,
                    started_at, ended_at, state, trace_id, summary, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    trigger_id,
                    bot_id,
                    idempotency_key,
                    _fmt_dt(scheduled),
                    started,
                    _fmt_dt(ts) if state != "running" else None,
                    state,
                    trace_id,
                    summary,
                    error,
                ),
            )
            return cur.rowcount == 1

    def record_terminal_trigger_run(
        self,
        *,
        trigger_id: str,
        bot_id: str,
        idempotency_key: str,
        state: TriggerRunState,
        scheduled_at: datetime | None = None,
        trace_id: str = "",
        summary: str = "",
        error: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Insert a non-running audit row (skipped/cancelled) idempotently."""
        ts = _utc_now(now)
        scheduled = _utc_now(scheduled_at if scheduled_at is not None else ts)
        rid = f"tr_{uuid.uuid4().hex[:16]}"
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO trigger_runs (
                    id, trigger_id, bot_id, idempotency_key, scheduled_at,
                    started_at, ended_at, state, trace_id, summary, error
                ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    trigger_id,
                    bot_id,
                    idempotency_key,
                    _fmt_dt(scheduled),
                    _fmt_dt(ts),
                    state,
                    trace_id,
                    summary,
                    error,
                ),
            )
            return cur.rowcount == 1

    def finish_trigger_run(
        self,
        run_id: str,
        *,
        state: TriggerRunState = "completed",
        summary: str | None = None,
        error: str | None = None,
        ended_at: datetime | None = None,
    ) -> bool:
        """Transition a ``running`` trigger run to a terminal state."""
        ts_s = _fmt_dt(ended_at or _utc_now())
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE trigger_runs
                   SET state = ?, ended_at = ?,
                       summary = COALESCE(?, summary),
                       error = ?
                 WHERE id = ? AND state = 'running'
                """,
                (state, ts_s, summary, error, run_id),
            )
            return cur.rowcount == 1

    def fail_running_trigger_runs(
        self,
        *,
        summary: str = "interrupted before completion",
        now: datetime | None = None,
        older_than_sec: float | None = None,
        scopes: list[tuple[str, str]] | None = None,
    ) -> int:
        """Mark orphaned running runs failed.

        ``older_than_sec`` restricts recovery to old rows; ``scopes`` limits it
        to the scheduler's configured ``(bot_id, trigger_id)`` pairs so a
        filtered scheduler cannot fail another bot's live run.
        """
        ts = _utc_now(now)
        ts_s = _fmt_dt(ts)
        conditions = ["state = 'running'"]
        params: list[Any] = [ts_s, summary, summary]
        if older_than_sec is not None:
            conditions.append("started_at IS NOT NULL AND started_at < ?")
            params.append(_fmt_dt(ts - timedelta(seconds=older_than_sec)))
        if scopes is not None:
            if not scopes:
                return 0
            conditions.append(
                "("
                + " OR ".join("(bot_id = ? AND trigger_id = ?)" for _ in scopes)
                + ")"
            )
            for bot_id, trigger_id in scopes:
                params.extend((bot_id, trigger_id))
        query = (
            "UPDATE trigger_runs SET state = 'failed', ended_at = ?, "
            "summary = ?, error = ? WHERE " + " AND ".join(conditions)
        )
        with self._lock:
            cur = self._conn.execute(query, params)
            return cur.rowcount

    def get_trigger_run(self, run_id: str) -> TriggerRunRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM trigger_runs WHERE id = ?", (run_id,)
            ).fetchone()
        return _row_to_trigger_run(row) if row is not None else None

    def get_trigger_run_by_key(self, idempotency_key: str) -> TriggerRunRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM trigger_runs WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
        return _row_to_trigger_run(row) if row is not None else None

    def get_active_trigger_run(
        self, trigger_id: str, *, bot_id: str | None = None
    ) -> TriggerRunRecord | None:
        """The running row for a trigger (optionally scoped to one bot)."""
        query = (
            "SELECT * FROM trigger_runs "
            "WHERE trigger_id = ? AND state = 'running'"
        )
        params: list[Any] = [trigger_id]
        if bot_id is not None:
            query += " AND bot_id = ?"
            params.append(bot_id)
        query += " ORDER BY scheduled_at DESC LIMIT 1"
        with self._lock:
            row = self._conn.execute(query, params).fetchone()
        return _row_to_trigger_run(row) if row is not None else None

    def get_last_trigger_run(
        self, trigger_id: str, *, bot_id: str | None = None
    ) -> TriggerRunRecord | None:
        """Most recent trigger run by scheduled slot (any state)."""
        query = "SELECT * FROM trigger_runs WHERE trigger_id = ?"
        params: list[Any] = [trigger_id]
        if bot_id is not None:
            query += " AND bot_id = ?"
            params.append(bot_id)
        query += " ORDER BY scheduled_at DESC, rowid DESC LIMIT 1"
        with self._lock:
            row = self._conn.execute(query, params).fetchone()
        return _row_to_trigger_run(row) if row is not None else None

    def list_trigger_runs(
        self,
        *,
        trigger_id: str | None = None,
        bot_id: str | None = None,
        state: TriggerRunState | None = None,
        limit: int = 100,
    ) -> list[TriggerRunRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if trigger_id is not None:
            clauses.append("trigger_id = ?")
            params.append(trigger_id)
        if bot_id is not None:
            clauses.append("bot_id = ?")
            params.append(bot_id)
        if state is not None:
            clauses.append("state = ?")
            params.append(state)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM trigger_runs{where} "
                "ORDER BY scheduled_at DESC, rowid DESC LIMIT ?",
                params,
            ).fetchall()
        return [_row_to_trigger_run(r) for r in rows]

    # ---------------------------------------------------------- usage_daily

    def add_usage_daily(
        self,
        *,
        bot_id: str,
        day: str,
        tokens_in: int = 0,
        tokens_out: int = 0,
        cost_usd: float = 0.0,
        runs: int = 1,
        now: datetime | None = None,
    ) -> UsageDailyRecord:
        """Accumulate one run's usage into the per-day per-bot ledger."""
        ts = _utc_now(now)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO usage_daily (
                    day, bot_id, tokens_in, tokens_out, cost_usd, runs, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(day, bot_id) DO UPDATE SET
                    tokens_in = usage_daily.tokens_in + excluded.tokens_in,
                    tokens_out = usage_daily.tokens_out + excluded.tokens_out,
                    cost_usd = usage_daily.cost_usd + excluded.cost_usd,
                    runs = usage_daily.runs + excluded.runs,
                    updated_at = excluded.updated_at
                """,
                (day, bot_id, int(tokens_in), int(tokens_out), float(cost_usd), int(runs), _fmt_dt(ts)),
            )
        return self.get_usage_daily(bot_id, day) or UsageDailyRecord(
            day=day,
            bot_id=bot_id,
            tokens_in=int(tokens_in),
            tokens_out=int(tokens_out),
            cost_usd=float(cost_usd),
            runs=int(runs),
            updated_at=ts,
        )

    def get_usage_daily(self, bot_id: str, day: str) -> UsageDailyRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM usage_daily WHERE day = ? AND bot_id = ?",
                (day, bot_id),
            ).fetchone()
        return _row_to_usage_daily(row) if row is not None else None

    # -------------------------------------------------------- room_messages

    def append_room_message(
        self,
        *,
        source: str,
        text: str,
        sender_id: str = "",
        sender_name: str = "",
        bot_id: str = "",
        trace_id: str = "",
        card_json: str | None = None,
        parent_message_id: int | None = None,
        created_at: datetime | None = None,
        max_rows: int = _MAX_ROOM_MESSAGES,
    ) -> RoomMessageRecord:
        """Append a message to the Collaboration Room timeline and cap stored rows."""
        ts = _utc_now(created_at)
        ts_s = _fmt_dt(ts)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                cur = self._conn.execute(
                    """
                    INSERT INTO room_messages (
                        trace_id, source, sender_id, sender_name, bot_id,
                        text, card_json, parent_message_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        trace_id,
                        source,
                        sender_id,
                        sender_name,
                        bot_id,
                        text,
                        card_json,
                        parent_message_id,
                        ts_s,
                    ),
                )
                row_id = int(cur.lastrowid or 0)
                if max_rows > 0:
                    self._conn.execute(
                        "DELETE FROM room_messages WHERE id NOT IN ("
                        "SELECT id FROM room_messages ORDER BY id DESC LIMIT ?"
                        ")",
                        (int(max_rows),),
                    )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        return RoomMessageRecord(
            id=row_id,
            trace_id=trace_id,
            source=source,
            sender_id=sender_id,
            sender_name=sender_name,
            bot_id=bot_id,
            text=text,
            card_json=card_json,
            parent_message_id=parent_message_id,
            created_at=ts,
        )

    def list_room_messages(self, limit: int = 100) -> list[RoomMessageRecord]:
        """Return the most recent ``limit`` room messages in chronological order."""
        if limit <= 0:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM ("
                "SELECT * FROM room_messages ORDER BY id DESC LIMIT ?"
                ") ORDER BY id ASC",
                (int(limit),),
            ).fetchall()
        return [_row_to_room_message(r) for r in rows]


__all__ = [
    "ApprovalTicket",
    "AuditLogEntry",
    "BotStore",
    "PermissionDecision",
    "RoomMessageRecord",
    "SessionRouteRecord",
    "TicketDecision",
    "TicketDecisionResult",
    "TicketState",
    "TriggerRunRecord",
    "TriggerRunState",
    "UsageDailyRecord",
    "ticket_state_to_permission_decision",
]
