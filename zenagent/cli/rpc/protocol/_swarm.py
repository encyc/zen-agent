"""Swarm RPC declarations: shapes, request models, ops, and event types."""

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
    OpSpec,
    WireRequest,
    list_of,
    one_of,
    record,
    ref,
    shape,
)

SWARM_EVENT_TYPES: tuple[str, ...] = (
    "swarm_state",
    "swarm_member_update",
    "swarm_board_message",
    "swarm_member_stream",
)


class SwarmSnapshotRequest(WireRequest):
    """Fetch the current (or persisted) Swarm snapshot for a session."""

    FIELDS: ClassVar[dict[str, Field]] = {
        "session_path": Field(STRING_LAX),
    }


class SwarmPostRequest(WireRequest):
    """Post a user message to the active Swarm board."""

    FIELDS: ClassVar[dict[str, Field]] = {
        "text": Field(STRING, required=True),
        "session_path": Field(STRING_LAX),
    }


class SwarmMemberTranscriptRequest(WireRequest):
    """Fetch a Swarm member's rendered transcript views."""

    FIELDS: ClassVar[dict[str, Field]] = {
        "name": Field(STRING, required=True),
        "session_path": Field(STRING_LAX),
    }


class SwarmActionRequest(WireRequest):
    """Perform a Swarm lifecycle action (stop_all, kill_member, or close)."""

    FIELDS: ClassVar[dict[str, Field]] = {
        "action": Field(one_of("stop_all", "kill_member", "close"), required=True),
        "name": Field(STRING_LAX),
        "force": Field(BOOL_LAX),
        "session_path": Field(STRING_LAX),
    }


def _swarm_shapes() -> list[tuple[str, dict]]:
    return [
        shape(
            "SwarmBoardMessage",
            {
                "seq": Field(INT),
                "ts": Field(FLOAT),
                "author": Field(STRING),
                "text": Field(STRING),
                "mentions": Field(list_of(STRING)),
                "kind": Field(STRING),
            },
            doc="One immutable post on the shared Swarm message board.",
        ),
        shape(
            "SwarmMemberRecord",
            {
                "name": Field(STRING),
                "owner": Field(STRING),
                "model": Field(STRING),
                "workspace": Field(one_of("inherit", "share", "branch")),
                "state": Field(one_of("working", "waiting", "stopped", "killed")),
                "worktree_path": Field(STRING),
                "branch": Field(STRING),
                "base_sha": Field(STRING),
                "depth": Field(INT),
                "parked_since": Field(INT),
                "mentions_only": Field(BOOL),
                "last_post_seq": Field(INT),
                "created_at": Field(FLOAT),
                "updated_at": Field(FLOAT),
                "forked_from": Field(STRING),
                "brief_seq": Field(INT),
                "tier": Field(STRING),
                "route_fallback": Field(STRING),
            },
            doc="Metadata and runtime state of one Swarm member.",
        ),
        shape(
            "SwarmSnapshotView",
            {
                "swarm_id": Field(STRING),
                "title": Field(STRING),
                "status": Field(one_of("active", "closed")),
                "created_at": Field(FLOAT),
                "updated_at": Field(FLOAT),
                "coordinator_model": Field(STRING),
                "members": Field(list_of(ref("SwarmMemberRecord"))),
                "messages": Field(list_of(ref("SwarmBoardMessage"))),
                "head_seq": Field(INT),
            },
            doc="Point-in-time snapshot of a session's Coding Swarm.",
        ),
    ]


SWARM_SHAPES: dict[str, dict] = dict(_swarm_shapes())

SWARM_OPS: dict[str, OpSpec] = {
    "swarm_snapshot": OpSpec(
        "swarm_snapshot",
        SwarmSnapshotRequest,
        {
            "session_path": Field(STRING),
            "snapshot": Field(ref("SwarmSnapshotView"), nullable=True),
        },
    ),
    "swarm_post": OpSpec(
        "swarm_post",
        SwarmPostRequest,
        {
            "session_path": Field(STRING),
            "message": Field(ref("SwarmBoardMessage")),
        },
    ),
    "swarm_member_transcript": OpSpec(
        "swarm_member_transcript",
        SwarmMemberTranscriptRequest,
        {
            "session_path": Field(STRING),
            "name": Field(STRING),
            "available": Field(BOOL),
            "transcript": Field(list_of(record(ANY))),
            "total": Field(INT),
        },
    ),
    "swarm_action": OpSpec(
        "swarm_action",
        SwarmActionRequest,
        {
            "session_path": Field(STRING),
            "action": Field(STRING),
            "message": Field(STRING),
            "dirty": Field(BOOL, optional=True),
            "diff_stat": Field(STRING, optional=True),
            "changed_files": Field(list_of(STRING), optional=True),
            "unmerged_commits": Field(INT, optional=True),
        },
        ok_mutable=True,
    ),
}
