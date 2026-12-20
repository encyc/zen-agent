"""Host-surface (RpcHost) declarations: shapes, HOST_OPS, HOST_PARTIAL.

Request-id routing (prefixes) and the host-initiated push frames are
transport facts, not op declarations.
"""

from __future__ import annotations

from typing import ClassVar

from zenagent.cli.rpc.protocol._core import (
    ANY,
    BOOL,
    BOOL_LAX,
    FLOAT,
    INT,
    STRING,
    STRING_LAX,
    Field,
    NoFields,
    OpSpec,
    WireRequest,
    list_of,
    record,
    ref,
    shape,
)

# --- host (RpcHost) surface --------------------------------------------------
#: The host multiplexes every session slot of one checkout. Its families are
#: declared here with the same machinery as the chat surface; the frontier
#: test scans host.py the same way. Request-id routing (prefixes) and the
#: host-initiated push frames are transport facts, not op declarations.

class BotRequest(WireRequest):
    """One ``bot`` op: the local Bot Gateway bridge (design spec §4.2).

    Deliberately loose like ``AutomationsRequest``: the bridge's ops share the
    envelope, and each op reads only the fields it needs.
    """

    FIELDS: ClassVar[dict[str, Field]] = {
        "db": Field(STRING_LAX),
        "socket": Field(STRING_LAX),
        "session_key": Field(STRING_LAX),
        "state": Field(STRING_LAX),
        "limit": Field(INT, required=False),
        "before_id": Field(INT, required=False),
        "ticket_id": Field(STRING_LAX),
        "decision": Field(STRING_LAX),
        "actor_id": Field(STRING_LAX),
        "bot_id": Field(STRING_LAX),
        "trigger_id": Field(STRING_LAX),
        "enabled": Field(BOOL_LAX),
        "grace_sec": Field(FLOAT, required=False),
        "spec": Field(record(ANY), required=False),
        "key": Field(STRING_LAX),
        "value": Field(STRING_LAX),
        "directory": Field(STRING_LAX),
        "use_llm": Field(BOOL_LAX),
        "timeout_sec": Field(FLOAT, required=False),
        "drafts": Field(list_of(record(ANY)), required=False),
        "model": Field(STRING_LAX),
        "text": Field(STRING_LAX),
        "mentions": Field(list_of(STRING), required=False),
        "default_bot_id": Field(STRING_LAX),
        "sender_uid": Field(STRING_LAX),
        "sender_name": Field(STRING_LAX),
        "trace_id": Field(STRING_LAX),
    }


class BotSessionsReadRequest(BotRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        **BotRequest.FIELDS,
        "session_key": Field(STRING, required=True),
    }


class BotDecideRequest(BotRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        **BotRequest.FIELDS,
        "ticket_id": Field(STRING, required=True),
    }


class HostRunsListRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "project": Field(STRING_LAX),
        "kind": Field(STRING_LAX),
        "agent": Field(STRING_LAX),
        "workItem": Field(STRING_LAX),
        "session": Field(STRING_LAX),
        "status": Field(STRING_LAX),
        "since": Field(INT),
        "limit": Field(INT),
    }


class AutomationsRequest(WireRequest):
    """One ``automations`` op: the task it names plus the fields it changes.

    Deliberately loose: the sub-ops share one frame shape, and a required
    field per op would need nine classes for no gain on the wire. Which
    fields each op needs is validated in the op body, in human words.
    """

    FIELDS: ClassVar[dict[str, Field]] = {
        "task_id": Field(STRING_LAX),
        "title": Field(STRING_LAX),
        "prompt": Field(STRING_LAX),
        "project": Field(STRING_LAX),
        "schedule": Field(STRING_LAX),
        "permission": Field(STRING_LAX),
        "model": Field(STRING_LAX),
        "thinking": Field(STRING_LAX),
        "timeout_minutes": Field(INT, required=False),
        "max_runs": Field(INT, required=False),
        "keep_runs": Field(INT, required=False),
        "enabled": Field(BOOL_LAX),
    }


class HostRunsGetRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "project": Field(STRING_LAX),
        "runId": Field(STRING, required=True),
    }


class HostProjectField(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"project": Field(STRING_LAX)}


class HostProjectRootRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {"root": Field(STRING, required=True)}


class HostMemoryStateRequest(WireRequest):
    """``memory_state``: the switch for one project, which need not be open."""

    FIELDS: ClassVar[dict[str, Field]] = {"project": Field(STRING)}


class HostMemorySetRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "project": Field(STRING),
        "enabled": Field(BOOL, required=True),
    }


class HostProjectOpenRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "root": Field(STRING, required=True),
        "resume": Field(STRING_LAX),
        "background": Field(BOOL_LAX),
    }


class HostExtRequest(WireRequest):
    FIELDS: ClassVar[dict[str, Field]] = {
        "ns": Field(STRING, required=True),
        "op": Field(STRING, required=True),
        "params": Field(record(ANY)),
    }


class HostUsageStatsRequest(WireRequest):
    """``usage_stats``: global token statistics, no resident session needed."""

    FIELDS: ClassVar[dict[str, Field]] = {"days": Field(INT, required=False)}


def _host_shapes() -> list[tuple[str, dict]]:
    return [
        shape("UsageStatsOverview", {
            "total_tokens": Field(INT),
            "peak_day_tokens": Field(INT),
            "peak_day_date": Field(STRING, nullable=True),
            "current_streak_days": Field(INT),
            "longest_streak_days": Field(INT),
        }, doc="Top-of-page usage counters over the whole ledger."),
        shape("UsageDailyActivity", {
            "date": Field(STRING),
            "tokens": Field(INT),
            "calls": Field(INT),
        }, doc="One local calendar day of the 53-week activity heatmap."),
        shape("UsageDailyModelRow", {
            "date": Field(STRING),
            "model": Field(STRING),
            "input": Field(INT),
            "output": Field(INT),
            "cache_read": Field(INT),
            "cache_write": Field(INT),
            "total": Field(INT),
            "calls": Field(INT),
        }, doc="One (day, model) cell of the recent per-day per-model detail."),
        shape("UsageModelSummary", {
            "model": Field(STRING),
            "calls": Field(INT),
            "input": Field(INT),
            "output": Field(INT),
            "cache_read": Field(INT),
            "cache_write": Field(INT),
            "total": Field(INT),
        }, doc="Whole-history totals for one model."),
        shape("RunView", {
            "id": Field(STRING),
            "kind": Field(STRING),
            "status": Field(STRING),
            "startedAt": Field(INT),
            "updatedAt": Field(INT),
            "endedAt": Field(INT, nullable=True),
            "durationMs": Field(INT, nullable=True),
            "agentId": Field(STRING),
            "session": Field(STRING),
            "workItemId": Field(STRING, nullable=True),
            "parentRunId": Field(STRING, nullable=True),
            "taskId": Field(STRING, nullable=True),
            "label": Field(STRING),
            "termination": Field(STRING, nullable=True),
            "turns": Field(INT, nullable=True),
            "cost": Field(FLOAT),
            "error": Field(STRING, nullable=True),
        }, doc="One ledger run (RunRecord.to_json minus the storage envelope)."),
        shape("ResidentSlot", {
            "key": Field(STRING),
            "root": Field(STRING),
            "session": Field(STRING),
        }, doc="One resident session slot of the host's hello/project answers."),
        shape("AutomationRunView", {
            "runId": Field(STRING),
            "taskId": Field(STRING),
            "title": Field(STRING),
            "project": Field(STRING),
            "session": Field(STRING),
            "runNumber": Field(INT),
            "trigger": Field(STRING),
            "missed": Field(INT),
            "anchor": Field(INT),
            "startedAt": Field(INT),
            "endedAt": Field(INT, nullable=True),
            "status": Field(STRING),
            "termination": Field(STRING, nullable=True),
            "error": Field(STRING, nullable=True),
            "summary": Field(STRING, nullable=True),
            "cost": Field(FLOAT),
            "durationMs": Field(INT, nullable=True),
        }, doc="One automation run (RunRecord.to_json)."),
        shape("AutomationCurrent", {
            "run": Field(ref("AutomationRunView"), nullable=True),
            "queued": Field(BOOL),
            "reason": Field(STRING),
        }, doc="What this task is doing right now, if anything."),
        shape("BotTicketView", {
            "ticket_id": Field(STRING),
            "trace_id": Field(STRING),
            "session_key": Field(STRING),
            "bot_id": Field(STRING),
            "request_id": Field(STRING),
            "tool_name": Field(STRING),
            "args_preview": Field(STRING),
            "risk_level": Field(STRING),
            "card_message_id": Field(STRING, optional=True, nullable=True),
            "state": Field(STRING),
            "expires_at": Field(STRING, optional=True),
            "decided_by": Field(STRING, optional=True, nullable=True),
            "decided_at": Field(STRING, optional=True, nullable=True),
            "created_at": Field(STRING, optional=True),
        }, doc="One local approval ticket as the bridge returns it."),
        shape("BotSessionRoute", {
            "session_key": Field(STRING),
            "tenant_id": Field(STRING),
            "project_id": Field(STRING),
            "bot_id": Field(STRING),
            "channel_id": Field(STRING),
            "chat_id": Field(STRING),
            "thread_id": Field(STRING),
            "session_path": Field(STRING),
            "updated_at": Field(STRING),
        }, doc="One Bot Gateway session route (BotStore.session_routes)."),
        shape("AutomationTaskView", {
            "id": Field(STRING),
            "title": Field(STRING),
            "prompt": Field(STRING),
            "project": Field(STRING),
            "schedule": Field(record(ANY)),
            "status": Field(STRING),
            "permission": Field(STRING),
            "model": Field(STRING, nullable=True),
            "thinking": Field(STRING, nullable=True),
            "timeout_minutes": Field(INT),
            "max_runs": Field(INT, nullable=True),
            "keep_runs": Field(INT),
            "run_count": Field(INT),
            "anchor_at": Field(INT),
            "created_at": Field(INT),
            "updated_at": Field(INT),
            "nextDue": Field(FLOAT, nullable=True),
            "lastRun": Field(ref("AutomationRunView"), nullable=True),
            "current": Field(ref("AutomationCurrent"), nullable=True),
        }, doc="One automation task (Task.to_json) plus nextDue/lastRun/current."),
    ]


HOST_SHAPES: dict[str, dict] = dict(_host_shapes())

HOST_OPS: dict[str, OpSpec] = {
    "hello": OpSpec("hello", NoFields, {
        "protocol_version": Field(INT),
        "active": Field(STRING),
        "projects": Field(list_of(ref("ResidentSlot"))),
        "app": Field(STRING, optional=True),
    }),
    "shutdown": OpSpec("shutdown", NoFields, {}),
    "usage_stats": OpSpec("usage_stats", HostUsageStatsRequest, {
        "overview": Field(ref("UsageStatsOverview")),
        "daily_activity": Field(list_of(ref("UsageDailyActivity"))),
        "daily_by_model": Field(list_of(ref("UsageDailyModelRow"))),
        "models": Field(list_of(ref("UsageModelSummary"))),
    }),
    "memory_state": OpSpec("memory_state", HostMemoryStateRequest, {
        "root": Field(STRING),
        "enabled": Field(BOOL),
        "source": Field(STRING),
        "entries": Field(INT),
    }),
    "memory_set": OpSpec("memory_set", HostMemorySetRequest, {
        "root": Field(STRING),
        "enabled": Field(BOOL),
        "source": Field(STRING),
        "entries": Field(INT),
    }),
    "project": OpSpec("project", NoFields, {}, subs={
        "open": OpSpec("project", HostProjectOpenRequest, {
            "root": Field(STRING),
            "key": Field(STRING),
            "session": Field(STRING),
            "active": Field(STRING),
            "resident": Field(list_of(record(ANY))),
        }),
        "close": OpSpec("project", HostProjectRootRequest, {
            "root": Field(STRING),
            "closed": Field(BOOL),
            "active": Field(STRING),
            "resident": Field(list_of(record(ANY))),
        }),
        "delete": OpSpec("project", HostProjectRootRequest, {
            "root": Field(STRING),
            "sessions": Field(INT),
            "closed": Field(BOOL),
            "active": Field(STRING),
            "resident": Field(list_of(record(ANY))),
        }),
        "switch": OpSpec("project", HostProjectOpenRequest, {
            "root": Field(STRING),
            "key": Field(STRING),
            "session": Field(STRING),
            "active": Field(STRING),
            "resident": Field(list_of(record(ANY))),
        }),
        "relocate": OpSpec("project", NoFields, {
            "old_root": Field(STRING),
            "new_root": Field(STRING),
            "old_key": Field(STRING),
            "new_key": Field(STRING),
            "sessions": Field(INT),
            "moved": Field(INT),
        }),
    }),
    "automations": OpSpec("automations", AutomationsRequest, {}, subs={
        "list": OpSpec("automations", AutomationsRequest, {
            "tasks": Field(list_of(ref("AutomationTaskView"))),
            "warnings": Field(list_of(STRING)),
            "schedulerActive": Field(BOOL),
        }),
        "get": OpSpec("automations", AutomationsRequest, {
            "task": Field(ref("AutomationTaskView")),
            "runs": Field(list_of(ref("AutomationRunView"))),
        }),
        "create": OpSpec("automations", AutomationsRequest, {
            "task": Field(ref("AutomationTaskView")),
        }),
        "update": OpSpec("automations", AutomationsRequest, {
            "task": Field(ref("AutomationTaskView")),
        }),
        "delete": OpSpec("automations", AutomationsRequest, {
            "removed": Field(BOOL),
        }),
        "set_enabled": OpSpec("automations", AutomationsRequest, {
            "task": Field(ref("AutomationTaskView")),
        }),
        "run_now": OpSpec("automations", AutomationsRequest, {
            "task": Field(ref("AutomationTaskView")),
        }),
        "stop": OpSpec("automations", AutomationsRequest, {
            "stopped": Field(BOOL),
        }),
        "preview": OpSpec("automations", AutomationsRequest, {
            "valid": Field(BOOL),
            "problem": Field(STRING, nullable=True),
            "next": Field(list_of(FLOAT)),
        }),
    }),
    "bot": OpSpec("bot", BotRequest, {}, subs={
        "status": OpSpec("bot", BotRequest, {
            "running": Field(BOOL),
            "mode": Field(STRING, optional=True),
            "source": Field(STRING, optional=True),
            "bots_dir": Field(STRING, optional=True),
            "data_dir": Field(STRING, optional=True),
            "channels": Field(record(ANY), optional=True),
            "pending_tickets": Field(INT, optional=True),
            "last_error": Field(STRING, optional=True, nullable=True),
        }, ok_mutable=True),
        "engine.start": OpSpec("bot", BotRequest, {
            "running": Field(BOOL),
            "mode": Field(STRING),
            "source": Field(STRING, optional=True),
            "channels": Field(record(ANY), optional=True),
        }, ok_mutable=True),
        "engine.stop": OpSpec("bot", BotRequest, {
            "running": Field(BOOL),
            "mode": Field(STRING),
            "source": Field(STRING, optional=True),
        }, ok_mutable=True),
        "bots.list": OpSpec("bot", BotRequest, {
            "bots": Field(list_of(record(ANY))),
            "bots_dir": Field(STRING),
        }, ok_mutable=True),
        "bots.save": OpSpec("bot", BotRequest, {
            "bot": Field(record(ANY)),
            "path": Field(STRING),
        }, ok_mutable=True),
        "bots.delete": OpSpec("bot", BotRequest, {
            "bot_id": Field(STRING),
            "deleted": Field(BOOL),
        }, ok_mutable=True),
        "bots.toggle": OpSpec("bot", BotRequest, {
            "bot": Field(record(ANY)),
            "path": Field(STRING),
        }, ok_mutable=True),
        "secrets.set": OpSpec("bot", BotRequest, {
            "ref": Field(STRING),
        }, ok_mutable=True),
        "import.scan_directory": OpSpec("bot", BotRequest, {
            "directory": Field(STRING),
            "mode": Field(STRING),
            "warning": Field(STRING, optional=True, nullable=True),
            "shared_skills": Field(list_of(STRING)),
            "skills": Field(list_of(record(ANY))),
            "drafts": Field(list_of(record(ANY))),
        }, ok_mutable=True),
        "import.apply": OpSpec("bot", BotRequest, {
            "saved": Field(list_of(STRING)),
            "count": Field(INT),
            "bots_dir": Field(STRING),
        }, ok_mutable=True),
        "room.send": OpSpec("bot", BotRequest, {
            "message_id": Field(INT, optional=True),
            "envelope_id": Field(STRING, optional=True),
            "trace_id": Field(STRING, optional=True),
            "mentions": Field(list_of(STRING), optional=True),
            "record": Field(record(ANY), optional=True),
            "error": Field(STRING, optional=True),
        }, ok_mutable=True),
        "room.history": OpSpec("bot", BotRequest, {
            "messages": Field(list_of(record(ANY))),
        }, ok_mutable=True),
        "triggers.list": OpSpec("bot", BotRequest, {
            "triggers": Field(list_of(record(ANY))),
            "source": Field(STRING),
        }, ok_mutable=True),
        "triggers.run_now": OpSpec("bot", BotRequest, {
            "triggered": Field(BOOL),
            "run_id": Field(STRING, optional=True),
            "bot_id": Field(STRING),
            "trigger_id": Field(STRING),
            "state": Field(STRING, optional=True),
            "trace_id": Field(STRING, optional=True),
        }, ok_mutable=True),
        "sessions.list": OpSpec("bot", BotRequest, {
            "sessions": Field(list_of(ref("BotSessionRoute"))),
        }, ok_mutable=True),
        "sessions.read": OpSpec("bot", BotSessionsReadRequest, {
            "session_key": Field(STRING),
            "bot_id": Field(STRING),
            "session_path": Field(STRING),
            "read_only": Field(BOOL),
            "transcript": Field(list_of(record(ANY))),
            "total": Field(INT, optional=True),
        }, ok_mutable=True),
        "approvals.list": OpSpec("bot", BotRequest, {
            "tickets": Field(list_of(ref("BotTicketView"))),
            "source": Field(STRING),
        }, ok_mutable=True),
        "approvals.decide": OpSpec("bot", BotDecideRequest, {
            "approved": Field(BOOL),
            "status_code": Field(INT),
            "result": Field(record(ANY)),
        }, ok_mutable=True),
    }),
    "runs": OpSpec("runs", NoFields, {}, subs={
        "list": OpSpec("runs", HostRunsListRequest, {
            "runs": Field(list_of(ref("RunView"))),
            "total": Field(INT),
        }),
        "get": OpSpec("runs", HostRunsGetRequest, {
            "run": Field(ref("RunView"), nullable=True),
        }),
    }),
    "ext": OpSpec("ext", HostExtRequest, {
        "data": Field(record(ANY)),
    }),
}

#: Host kinds the dispatch handles that are not fully declared yet — the
#: shrink-me frontier of the second surface.
HOST_PARTIAL: dict[str, str] = {
    "session": "host-side resume with sibling-slot semantics (frames vary by "
               "slot state)",
    "terminal": "PTY lifecycle + streamed frames (start/stop/resize)",
    "approval": "host-side approval routing for resident-slot pendings",
    "ask": "host-side ask routing",
    "transcript": "a session no slot holds is answered from its file (a side "
                  "pane shows a background session without switching); a "
                  "resident one is served by the slot",
}


