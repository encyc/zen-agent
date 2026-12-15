"""The ``project delete`` op: close its slots and trash its local history."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, cast

from zenagent.app.projects import trash_project_sessions
from zenagent.cli.rpc.errors import Refusal
from zenagent.project import find_project_root, project_key

if TYPE_CHECKING:
    from zenagent.app.runtime.slot_registry import SlotRegistry


class _ProjectHost(Protocol):
    slots: SlotRegistry
    resident: list[dict]

    def _send(self, payload: dict) -> None: ...

__all__ = ["ProjectOps"]


class ProjectOps:
    """Mixin of :class:`RpcHost`: ``self`` is the host, never a slot."""

    async def _project_delete(self, request: dict, request_id: object) -> None:
        """Close a project's slots and move its transcripts to the trash.

        The canonical root decides which slots belong to the project and keys
        the state directory: a registered subfolder and a ``/var`` symlink
        both resolve to the project that recorded the sessions. A busy slot
        refuses the delete rather than dropping a run.
        """
        host = cast("_ProjectHost", self)
        raw = request.get("root")
        if not isinstance(raw, str) or not raw.strip():
            raise Refusal("delete needs root")
        canonical = find_project_root(raw).resolve()
        key = project_key(canonical)
        targets = [slot for slot in host.slots.values() if slot.project_key == key]
        if any(slot.pinned for slot in targets):
            raise Refusal("project is running", code="project_running")
        for slot in targets:
            await host.slots.drop(slot.key)
        sessions = trash_project_sessions(canonical)
        host._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "root": str(canonical),
                "sessions": sessions,
                "closed": bool(targets),
                "active": host.slots.active.server.project if host.slots.active else "",
                "resident": host.resident,
            }
        )
