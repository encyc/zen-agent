"""Native Coding Space Swarm subsystem."""

from __future__ import annotations

from zenagent.swarm.board import BoardStore
from zenagent.swarm.prompts import build_coordinator_prompt, build_worker_prompt
from zenagent.swarm.runtime import (
    MAX_ALIVE_MEMBERS,
    MAX_HELPER_DEPTH,
    SwarmHostCallbacks,
    SwarmSession,
    SwarmWorkerAgent,
)
from zenagent.swarm.store import (
    SWARMS_DIRNAME,
    SwarmStore,
    swarm_dir,
    trash_swarm_dir,
)
from zenagent.swarm.tools import SwarmToolHost, build_swarm_tools
from zenagent.swarm.types import (
    BoardMessage,
    MemberRecord,
    MemberState,
    SwarmSnapshot,
    SwarmState,
    SwarmStatus,
    WorkspaceMode,
    parse_mentions,
    validate_member_name,
)
from zenagent.swarm.workspace import (
    DirtyWorkspaceError,
    SwarmWorkspaceManager,
    WorkspaceLeaseInfo,
)

__all__ = [
    "MAX_ALIVE_MEMBERS",
    "MAX_HELPER_DEPTH",
    "SWARMS_DIRNAME",
    "BoardMessage",
    "BoardStore",
    "DirtyWorkspaceError",
    "MemberRecord",
    "MemberState",
    "SwarmHostCallbacks",
    "SwarmSession",
    "SwarmSnapshot",
    "SwarmState",
    "SwarmStatus",
    "SwarmStore",
    "SwarmToolHost",
    "SwarmWorkerAgent",
    "SwarmWorkspaceManager",
    "WorkspaceLeaseInfo",
    "WorkspaceMode",
    "build_coordinator_prompt",
    "build_swarm_tools",
    "build_worker_prompt",
    "parse_mentions",
    "swarm_dir",
    "trash_swarm_dir",
    "validate_member_name",
]
