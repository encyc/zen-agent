"""Domain types, name validation, and @mention parsing for Coding Swarm."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal, cast

__all__ = [
    "BoardMessage",
    "MemberRecord",
    "MemberState",
    "SwarmSnapshot",
    "SwarmState",
    "SwarmStatus",
    "WorkspaceMode",
    "parse_mentions",
    "validate_member_name",
]

MemberState = Literal["working", "waiting", "stopped", "killed"]
WorkspaceMode = Literal["inherit", "share", "branch"]
SwarmStatus = Literal["active", "closed"]

_VALID_MEMBER_STATES: frozenset[str] = frozenset(
    {"working", "waiting", "stopped", "killed"}
)
_VALID_WORKSPACE_MODES: frozenset[str] = frozenset({"inherit", "share", "branch"})
_VALID_SWARM_STATUSES: frozenset[str] = frozenset({"active", "closed"})

_MEMBER_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,23}")
_RESERVED_NAMES: frozenset[str] = frozenset({"all", "coordinator", "user"})

# Strip fenced code blocks (```...``` or ~~~...~~~) before inline code (`...`).
_FENCED_CODE_RE = re.compile(r"(`{3,}|~{3,})[\s\S]*?\1")
_INLINE_CODE_RE = re.compile(r"(`+)[^`\n]*?\1")
_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@([a-z0-9][a-z0-9_-]{0,23})(?![a-z0-9_-])")


def validate_member_name(name: str) -> str:
    """Validate a swarm roster name and return it unchanged, or raise ValueError."""
    if not isinstance(name, str) or not name:
        raise ValueError("Member name must be a non-empty string.")
    if not _MEMBER_NAME_RE.fullmatch(name):
        raise ValueError(
            f"Invalid member name {name!r}: must match ^[a-z0-9][a-z0-9_-]{{0,23}}$."
        )
    if name in _RESERVED_NAMES or name.startswith("coordinator-"):
        raise ValueError(
            f"Reserved member name {name!r}: cannot use 'all', 'user', "
            "'coordinator', or 'coordinator-*'."
        )
    return name


def parse_mentions(text: str) -> tuple[str, ...]:
    """Extract deduplicated @mentions in appearance order, ignoring code blocks."""
    if not text:
        return ()
    stripped = _FENCED_CODE_RE.sub(" ", text)
    stripped = _INLINE_CODE_RE.sub(" ", stripped)
    seen: set[str] = set()
    ordered: list[str] = []
    for match in _MENTION_RE.finditer(stripped):
        target = match.group(1)
        if target not in seen:
            seen.add(target)
            ordered.append(target)
    return tuple(ordered)


@dataclass(frozen=True)
class BoardMessage:
    """One immutable post on the shared swarm message board."""

    seq: int
    ts: float
    author: str
    text: str
    mentions: tuple[str, ...] = ()
    kind: str = "message"

    def to_json(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "ts": self.ts,
            "author": self.author,
            "text": self.text,
            "mentions": list(self.mentions),
            "kind": self.kind,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> BoardMessage:
        raw_mentions = data.get("mentions", ())
        mentions = (
            tuple(str(item) for item in raw_mentions)
            if isinstance(raw_mentions, (list, tuple))
            else ()
        )
        return cls(
            seq=int(data["seq"]),
            ts=float(data.get("ts", 0.0)),
            author=str(data["author"]),
            text=str(data.get("text", "")),
            mentions=mentions,
            kind=str(data.get("kind", "message")),
        )


@dataclass
class MemberRecord:
    """Persisted metadata and runtime state of one swarm member."""

    name: str
    owner: str
    model: str
    workspace: WorkspaceMode = "inherit"
    state: MemberState = "stopped"
    worktree_path: str = ""
    branch: str = ""
    base_sha: str = ""
    depth: int = 1
    parked_since: int = 0
    mentions_only: bool = True
    last_post_seq: int = 0
    created_at: float = 0.0
    updated_at: float = 0.0
    forked_from: str = ""
    brief_seq: int = 0
    tier: str = ""
    route_fallback: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "owner": self.owner,
            "model": self.model,
            "tier": self.tier,
            "route_fallback": self.route_fallback,
            "workspace": self.workspace,
            "state": self.state,
            "worktree_path": self.worktree_path,
            "branch": self.branch,
            "base_sha": self.base_sha,
            "depth": self.depth,
            "parked_since": self.parked_since,
            "mentions_only": self.mentions_only,
            "last_post_seq": self.last_post_seq,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "forked_from": self.forked_from,
            "brief_seq": self.brief_seq,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> MemberRecord:
        raw_workspace = str(data.get("workspace", "inherit"))
        workspace: WorkspaceMode = (
            cast(WorkspaceMode, raw_workspace)
            if raw_workspace in _VALID_WORKSPACE_MODES
            else "inherit"
        )
        raw_state = str(data.get("state", "stopped"))
        state: MemberState = (
            cast(MemberState, raw_state)
            if raw_state in _VALID_MEMBER_STATES
            else "stopped"
        )
        return cls(
            name=str(data["name"]),
            owner=str(data.get("owner", "coordinator")),
            model=str(data.get("model", "")),
            workspace=workspace,
            state=state,
            worktree_path=str(data.get("worktree_path", "")),
            branch=str(data.get("branch", "")),
            base_sha=str(data.get("base_sha", "")),
            depth=int(data.get("depth", 1)),
            parked_since=int(data.get("parked_since", 0)),
            mentions_only=bool(data.get("mentions_only", True)),
            last_post_seq=int(data.get("last_post_seq", 0)),
            created_at=float(data.get("created_at", 0.0)),
            updated_at=float(data.get("updated_at", 0.0)),
            forked_from=str(data.get("forked_from", "")),
            brief_seq=int(data.get("brief_seq", 0)),
            tier=str(data.get("tier", "")),
            route_fallback=str(data.get("route_fallback", "")),
        )


@dataclass
class SwarmState:
    """Persisted metadata for one session-scoped swarm."""

    swarm_id: str
    title: str = ""
    status: SwarmStatus = "active"
    created_at: float = 0.0
    updated_at: float = 0.0
    coordinator_model: str = ""
    members: dict[str, MemberRecord] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "swarm_id": self.swarm_id,
            "title": self.title,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "coordinator_model": self.coordinator_model,
            "members": {
                name: record.to_json() for name, record in self.members.items()
            },
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> SwarmState:
        raw_status = str(data.get("status", "active"))
        status: SwarmStatus = (
            cast(SwarmStatus, raw_status)
            if raw_status in _VALID_SWARM_STATUSES
            else "active"
        )
        raw_members = data.get("members", {})
        members: dict[str, MemberRecord] = {}
        if isinstance(raw_members, dict):
            for name, rec in raw_members.items():
                if isinstance(rec, dict):
                    members[str(name)] = MemberRecord.from_json(rec)
        return cls(
            swarm_id=str(data["swarm_id"]),
            title=str(data.get("title", "")),
            status=status,
            created_at=float(data.get("created_at", 0.0)),
            updated_at=float(data.get("updated_at", 0.0)),
            coordinator_model=str(data.get("coordinator_model", "")),
            members=members,
        )


@dataclass(frozen=True)
class SwarmSnapshot:
    """Read-only point-in-time snapshot of a swarm for RPC / UI / status."""

    swarm_id: str
    title: str
    status: SwarmStatus
    created_at: float
    updated_at: float
    coordinator_model: str
    members: tuple[MemberRecord, ...] = ()
    messages: tuple[BoardMessage, ...] = ()
    head_seq: int = 0

    def to_json(self) -> dict[str, Any]:
        return {
            "swarm_id": self.swarm_id,
            "title": self.title,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "coordinator_model": self.coordinator_model,
            "members": [member.to_json() for member in self.members],
            "messages": [msg.to_json() for msg in self.messages],
            "head_seq": self.head_seq,
        }
