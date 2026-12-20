"""Host-level Swarm RPC handlers, live event streaming bridge, and graceful shutdown."""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path
from typing import Any
from weakref import WeakKeyDictionary

from zenagent.app.views import TranscriptBuilder
from zenagent.cli.rpc import protocol
from zenagent.cli.rpc.errors import error_frame
from zenagent.swarm.board import BoardStore
from zenagent.swarm.store import SwarmStore, swarm_dir
from zenagent.swarm.types import SwarmSnapshot
from zenagent.swarm.workspace import DirtyWorkspaceError

__all__ = [
    "SWARM_RPC_OPS",
    "attach_host_swarm_listener",
    "detach_slot_swarm_listeners",
    "dispatch_swarm_op",
    "shutdown_host_swarms",
]

logger = logging.getLogger(__name__)

SWARM_RPC_OPS: frozenset[str] = frozenset(
    {
        "swarm_snapshot",
        "swarm_post",
        "swarm_member_transcript",
        "swarm_action",
    }
)

# Per-host mapping of slot instance -> unsubscribe callback so listeners attach
# once per slot object (even when slot keys are reused) and tear down cleanly
# on slot.close() or host.close().
_HOST_UNSUBS: WeakKeyDictionary[Any, WeakKeyDictionary[Any, Callable[[], None]]] = (
    WeakKeyDictionary()
)


def attach_host_swarm_listener(host: Any, slot: Any) -> None:
    """Subscribe ``host._send`` to ``slot.runtime.swarm`` events (idempotent)."""
    if slot is None:
        return
    runtime = getattr(slot, "runtime", None)
    bridge = getattr(runtime, "swarm", None)
    subscribe = getattr(bridge, "subscribe", None)
    if not callable(subscribe):
        return

    unsubs = _HOST_UNSUBS.get(host)
    if unsubs is None:
        unsubs = WeakKeyDictionary()
        _HOST_UNSUBS[host] = unsubs
    if slot in unsubs:
        return

    def _on_swarm_event(event_type: str, payload: dict[str, Any]) -> None:
        if getattr(host, "_closed", False):
            return
        session_path = slot.session_path
        project = getattr(getattr(slot, "server", None), "project", "") or str(
            slot.root
        )
        host._send(
            {
                "type": "event",
                "project": project,
                "session": session_path,
                "event": {
                    **payload,
                    "type": event_type,
                    "session_path": session_path,
                },
            }
        )

    unsub = subscribe(_on_swarm_event)
    if callable(unsub):
        unsubs[slot] = unsub


def detach_slot_swarm_listeners(slot: Any) -> None:
    """Detach any host Swarm event listeners registered for ``slot``."""
    if slot is None:
        return
    for unsubs in list(_HOST_UNSUBS.values()):
        unsub = unsubs.pop(slot, None)
        if callable(unsub):
            with suppress(Exception):
                unsub()


async def shutdown_host_swarms(host: Any) -> None:
    """Gracefully shut down active Swarms across all resident slots and detach listeners."""
    unsubs = _HOST_UNSUBS.pop(host, None)
    if unsubs is not None:
        for unsub in list(unsubs.values()):
            with suppress(Exception):
                unsub()

    for slot in list(host.slots.values()):
        bridge = getattr(getattr(slot, "runtime", None), "swarm", None)
        shutdown = getattr(bridge, "shutdown", None)
        if callable(shutdown):
            try:
                await shutdown()
            except Exception:
                logger.exception("swarm shutdown failed for slot %s", slot.key)


def _resolve_target(host: Any, request: dict[str, Any]) -> tuple[Any | None, Path | None]:
    """Resolve ``(slot, session_path)`` from ``session_path`` / ``session`` / active slot."""
    raw = request.get("session_path")
    if not isinstance(raw, str) or not raw.strip():
        raw = request.get("session")
    if isinstance(raw, str) and raw.strip():
        path = Path(raw.strip()).expanduser().resolve()
        holder = host._session_holder(str(path), host._project_tag(request))
        return holder, path
    slot = host._slot_for(request)
    if slot is None:
        return None, None
    return slot, Path(slot.session_path)


def _disk_snapshot(session_path: Path) -> dict[str, Any] | None:
    store = SwarmStore(swarm_dir(session_path))
    state = store.load_state()
    if state is None:
        return None
    board = BoardStore(store.board_path)
    messages = tuple(board.read(since=0, limit=1000))
    snap = SwarmSnapshot(
        swarm_id=state.swarm_id,
        title=state.title,
        status=state.status,
        created_at=state.created_at,
        updated_at=state.updated_at,
        coordinator_model=state.coordinator_model,
        members=tuple(state.members.values()),
        messages=messages,
        head_seq=board.head_seq(),
    )
    return snap.to_json()


def _render_transcript(messages: list[Any]) -> list[dict[str, Any]]:
    builder = TranscriptBuilder()
    builder.load(messages, [])
    return [asdict(view) for view in builder.views]


def _dirty_result(
    request_id: Any,
    *,
    session_path: str,
    action: str,
    exc: DirtyWorkspaceError,
) -> dict[str, Any]:
    return {
        "type": "result",
        "id": request_id,
        "ok": False,
        "session_path": session_path,
        "action": action,
        "message": str(exc),
        "dirty": True,
        "diff_stat": exc.diff_stat,
        "changed_files": list(exc.changed_files),
        "unmerged_commits": exc.unmerged_commits,
    }


def _handle_snapshot(host: Any, request: dict[str, Any], request_id: Any) -> None:
    try:
        protocol.SwarmSnapshotRequest.from_payload(request)
    except protocol.WireError as exc:
        host._send({"type": "error", "id": request_id, "message": str(exc)})
        return

    slot, session_path = _resolve_target(host, request)
    if slot is None and session_path is None:
        host._send(error_frame(request_id, "no project: open one first", "no_project"))
        return

    snap_json: dict[str, Any] | None = None
    if slot is not None:
        attach_host_swarm_listener(host, slot)
        bridge = getattr(slot.runtime, "swarm", None)
        if bridge is not None:
            if bridge.session is None:
                bridge.restore_if_present()
            if bridge.session is not None:
                snap_json = bridge.session.snapshot().to_json()
    elif session_path is not None:
        snap_json = _disk_snapshot(session_path)

    host._send(
        {
            "type": "result",
            "id": request_id,
            "ok": True,
            "session_path": str(session_path),
            "snapshot": snap_json,
        }
    )


async def _handle_post(host: Any, request: dict[str, Any], request_id: Any) -> None:
    try:
        req = protocol.SwarmPostRequest.from_payload(request)
    except protocol.WireError as exc:
        host._send({"type": "error", "id": request_id, "message": str(exc)})
        return

    text = req.text.strip()
    if not text:
        host._send({"type": "error", "id": request_id, "message": "swarm_post needs text"})
        return

    slot, session_path = _resolve_target(host, request)
    if slot is None:
        if session_path is not None:
            host._send(
                error_frame(request_id, "no resident slot for session", "session_invalid")
            )
        else:
            host._send(error_frame(request_id, "no project: open one first", "no_project"))
        return

    attach_host_swarm_listener(host, slot)
    bridge = getattr(slot.runtime, "swarm", None)
    if bridge is not None and bridge.session is None:
        bridge.restore_if_present()
    if bridge is None or bridge.session is None or bridge.session.state.status != "active":
        host._send(
            {
                "type": "error",
                "id": request_id,
                "message": "no active swarm in this session",
            }
        )
        return

    msg = await bridge.session.post("user", text)
    host._send(
        {
            "type": "result",
            "id": request_id,
            "ok": True,
            "session_path": str(session_path),
            "message": msg.to_json(),
        }
    )


def _handle_member_transcript(
    host: Any, request: dict[str, Any], request_id: Any
) -> None:
    try:
        req = protocol.SwarmMemberTranscriptRequest.from_payload(request)
    except protocol.WireError as exc:
        host._send({"type": "error", "id": request_id, "message": str(exc)})
        return

    name = req.name.strip()
    if not name:
        host._send(
            {
                "type": "error",
                "id": request_id,
                "message": "swarm_member_transcript needs name",
            }
        )
        return

    slot, session_path = _resolve_target(host, request)
    if slot is None and session_path is None:
        host._send(error_frame(request_id, "no project: open one first", "no_project"))
        return

    available = False
    messages: list[Any] = []
    if slot is not None:
        attach_host_swarm_listener(host, slot)
        bridge = getattr(slot.runtime, "swarm", None)
        if bridge is not None:
            if bridge.session is None:
                bridge.restore_if_present()
            if bridge.session is not None:
                if name == "coordinator":
                    available = True
                    messages = bridge.get_coordinator_messages()
                elif name in bridge.session.state.members:
                    available = True
                    live_agent = bridge.session._agents.get(name)
                    if live_agent is not None:
                        messages = list(live_agent.messages)
                    else:
                        messages = bridge.session.store.load_member_messages(name)
    elif session_path is not None:
        store = SwarmStore(swarm_dir(session_path))
        state = store.load_state()
        if state is not None and name in state.members:
            available = True
            messages = store.load_member_messages(name)

    views = _render_transcript(messages) if available else []
    host._send(
        {
            "type": "result",
            "id": request_id,
            "ok": True,
            "session_path": str(session_path),
            "name": name,
            "available": available,
            "transcript": views,
            "total": len(views),
        }
    )


async def _handle_action(host: Any, request: dict[str, Any], request_id: Any) -> None:
    try:
        req = protocol.SwarmActionRequest.from_payload(request)
    except protocol.WireError as exc:
        host._send({"type": "error", "id": request_id, "message": str(exc)})
        return

    slot, session_path = _resolve_target(host, request)
    if slot is None:
        if session_path is not None:
            host._send(
                error_frame(request_id, "no resident slot for session", "session_invalid")
            )
        else:
            host._send(error_frame(request_id, "no project: open one first", "no_project"))
        return

    attach_host_swarm_listener(host, slot)
    bridge = getattr(slot.runtime, "swarm", None)
    if bridge is not None and bridge.session is None:
        bridge.restore_if_present()
    if bridge is None or bridge.session is None:
        host._send(
            {
                "type": "error",
                "id": request_id,
                "message": "no swarm in this session",
            }
        )
        return

    action = str(req.action)
    force = req.force is True
    session_str = str(session_path)

    if action == "stop_all":
        message = await bridge.stop_all()
        host._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "session_path": session_str,
                "action": action,
                "message": message,
            }
        )
        return

    if action == "kill_member":
        raw_name = req.name
        if not isinstance(raw_name, str) or not raw_name.strip():
            host._send(
                {
                    "type": "error",
                    "id": request_id,
                    "message": "kill_member needs name",
                }
            )
            return
        try:
            summary = await bridge.session.kill_member(
                "coordinator", name=raw_name.strip(), force=force
            )
        except DirtyWorkspaceError as exc:
            host._send(
                _dirty_result(
                    request_id, session_path=session_str, action=action, exc=exc
                )
            )
            return
        except (ValueError, PermissionError) as exc:
            host._send({"type": "error", "id": request_id, "message": str(exc)})
            return
        host._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "session_path": session_str,
                "action": action,
                "message": summary,
            }
        )
        return

    if action == "close":
        try:
            message = await bridge.close(force=force)
        except DirtyWorkspaceError as exc:
            host._send(
                _dirty_result(
                    request_id, session_path=session_str, action=action, exc=exc
                )
            )
            return
        host._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "session_path": session_str,
                "action": action,
                "message": message,
            }
        )
        return

    host._send(
        {
            "type": "error",
            "id": request_id,
            "message": f"unknown swarm action: {action}",
        }
    )


async def dispatch_swarm_op(
    host: Any, kind: str, request: dict[str, Any], request_id: Any
) -> bool:
    """Dispatch one host-level Swarm RPC request."""
    if kind == "swarm_snapshot":
        _handle_snapshot(host, request, request_id)
        return True
    if kind == "swarm_post":
        await _handle_post(host, request, request_id)
        return True
    if kind == "swarm_member_transcript":
        _handle_member_transcript(host, request, request_id)
        return True
    if kind == "swarm_action":
        await _handle_action(host, request, request_id)
        return True
    host._send({"type": "error", "id": request_id, "message": f"unknown type: {kind}"})
    return True
