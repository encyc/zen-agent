"""The RPC host: one stdio loop over a registry of resident slots.

A request may name its project root. Without one, the active slot serves it,
so a v2 client that never learns about slots keeps working exactly as before.
A project may hold several slots while different sessions run in parallel:
the registry is keyed per slot, and each project remembers which of its
slots its requests should land on. ``SlotRegistry`` (``zenagent.app``) owns
capacity, LRU order, active routing and teardown; this host parses requests,
formats frames, builds slots and translates the registry's refusals into
wire errors. Every other request is forwarded verbatim to the target slot's
server.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from zenagent.app.approval_router import ApprovalRouter
from zenagent.app.runtime.bootstrap import prepare
from zenagent.app.runtime.slot_registry import SlotRegistry
from zenagent.app.sessions.lease import SessionLeaseBusy
from zenagent.cli.rpc import reqlog
from zenagent.cli.rpc.bot_host import boot_bot_host, stop_bot_host
from zenagent.cli.rpc.codec import PROTOCOL_VERSION
from zenagent.cli.rpc.errors import Refusal, error_frame, failure_frame
from zenagent.cli.rpc.ops_automations import AutomationsOps
from zenagent.cli.rpc.ops_browser import (
    BROWSER_OPS,
    close_host_browsers,
    register_host_slots,
)
from zenagent.cli.rpc.ops_ext import (
    dispatch_host_async_op,
    hello_app_extra,
    host_provider_overrides,
    prepare_new_slot,
)
from zenagent.cli.rpc.ops_project import ProjectOps
from zenagent.cli.rpc.ops_runs import RunsOps
from zenagent.cli.rpc.ops_session import (
    HostSessionOps,
    _optional_count,
    disk_transcript,
)
from zenagent.cli.rpc.ops_swarm import (
    attach_host_swarm_listener,
    shutdown_host_swarms,
)
from zenagent.cli.rpc.slot import RuntimeSlot
from zenagent.cli.rpc.slot_pool import reap_idle_loop
from zenagent.cli.rpc.terminal import TerminalError, TerminalSession, clamp_dim
from zenagent.project import all_session_dirs, find_project_root, project_key

if TYPE_CHECKING:
    from zenagent.app.runtime.core import RuntimeOptions

#: Kinds whose ``session`` tag *addresses* one live session. A tag naming no
#: resident slot is refused for these — serving the active session instead
#: would answer the wrong conversation. Other kinds (project-level ops) fall
#: through to the project/active rules as before.
SESSION_ADDRESSED_KINDS = frozenset(
    {
        "prompt",
        "steer",
        "follow_up",
        "cancel",
        "command",
        "transcript",
        "status",
        "usage",
        "model",
        "mode",
        *BROWSER_OPS,
    }
)


def _session_file_readable(path: Path) -> bool:
    """True only when ``path`` exists inside a known session directory."""
    if path.suffix != ".jsonl":
        return False
    try:
        resolved = path.resolve()
    except OSError:
        return False
    for directory in all_session_dirs():
        try:
            if resolved.parent == directory.resolve():
                return path.exists()
        except OSError:
            continue
    return False


def _collect_usage_stats(days: int) -> dict:
    """Aggregate the local usage ledger (blocking; run via ``to_thread``)."""
    from zenagent.usage_ledger import JsonlUsageLedger

    ledger = JsonlUsageLedger()
    ledger.backfill_if_needed()
    return ledger.summarize(days=days)


def note_missing_key(prepared, fallback_model: str | None = None) -> None:
    """Surface a gentle banner on keyless RPC boot instead of aborting startup."""
    missing = getattr(prepared.runtime, "missing_api_key", None)
    if not missing or prepared.chat is None:
        return
    from zenagent.i18n import t

    model = getattr(prepared.runtime, "model", None)
    model_id = model.id if model is not None else (fallback_model or "")
    prepared.chat.set_last_error(
        t("runtime.missing_key", model=model_id, env=missing)
    )


class RpcHost(ProjectOps, HostSessionOps, RunsOps, AutomationsOps):
    """Reads requests, routes them to a project slot, and frames the answers."""

    def __init__(
        self,
        *,
        initial: RuntimeSlot | None,
        options: RuntimeOptions,
        read_line,
        write_line,
        assume_yes: bool = False,
        stream_fn=None,
        approval_timeout_s: float = 120.0,
        warn: Callable[[str], None] | None = None,
    ) -> None:
        self._options = options
        self._read_line = read_line
        self._write_line = write_line
        self._assume_yes = assume_yes
        self._stream_fn = stream_fn
        self._approval_timeout_s = approval_timeout_s
        self._warn = warn
        self.slots: SlotRegistry[RuntimeSlot] = SlotRegistry(initial=initial)
        self._closed = False
        #: Typed approval correlation for every resident slot.
        self._approvals = ApprovalRouter()
        self._terminal = TerminalSession(self._send)
        attach_host_swarm_listener(self, initial)

    # -- introspection ------------------------------------------------------

    @property
    def active(self) -> RuntimeSlot | None:
        return self.slots.active

    @property
    def resident(self) -> list[dict]:
        return [
            {
                "key": key,
                "root": slot.server.project,
                "session": str(slot.runtime.session.path),
            }
            for key, slot in self.slots.items()
        ]

    # -- loop ---------------------------------------------------------------

    async def run(self) -> int:
        reaper = asyncio.create_task(reap_idle_loop(self))
        bot_boot = asyncio.create_task(boot_bot_host(self))
        try:
            while True:
                line = await self._read_line()
                if line is None:
                    break
                line = line.strip()
                if not line:
                    continue
                started = time.perf_counter()
                ok = await self._handle_line(line)
                reqlog.record("host", line, started)
                if not ok:
                    break
        finally:
            bot_boot.cancel()
            reaper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.gather(bot_boot, reaper, return_exceptions=True)
        await self.close()
        return 0

    async def _handle_line(self, line: str) -> bool:
        """Handle one request line; False means shutdown."""
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError(  # noqa: TRY004 - bad wire data is an error
                    "request must be a JSON object"
                )
        except ValueError as exc:
            self._send({"type": "error", "id": None, "message": f"bad request: {exc}"})
            return True

        kind = request.get("type")
        request_id = request.get("id")
        if kind == "hello":
            self._send(
                {
                    "type": "result",
                    "id": request_id,
                    "ok": True,
                    "protocol_version": PROTOCOL_VERSION,
                    "active": self.slots.active.server.project if self.slots.active else "",
                    "projects": self.resident,
                    **hello_app_extra(self),
                }
            )
            return True
        if kind == "shutdown":
            self._send({"type": "result", "id": request_id, "ok": True})
            return False
        if kind == "usage_stats":
            # Host-level: global ledger statistics, no resident session needed.
            days_raw = request.get("days")
            days = days_raw if isinstance(days_raw, int) and days_raw > 0 else 30
            stats = await asyncio.to_thread(_collect_usage_stats, days)
            self._send({"type": "result", "id": request_id, "ok": True, **stats})
            return True
        if kind == "project":
            await self._project(request, request_id)
            return True
        if kind == "terminal":
            self._terminal_op(request, request_id)
            return True
        if kind == "session" and request.get("op") == "resume":
            await self._session_resume(request, request_id)
            return True
        if kind == "session" and request.get("op") == "archive":
            await self._session_archive(request, request_id)
            return True
        if kind == "session" and request.get("op") == "list":
            holder = self._slot_for(request)
            if holder is not None and holder.server.sessions is not None:
                await self._session_list(holder, request, request_id)
                return True
        if kind in ("runs", "automations", "bot", "ext", "swarm_snapshot", "swarm_post", "swarm_member_transcript", "swarm_action"):
            return await dispatch_host_async_op(self, kind, request, request_id)
        if kind == "approval":
            decision = request.get("decision")
            if decision in ("allow", "always", "deny") and self._approvals.resolve(
                str(request.get("request_id") or ""), str(decision)
            ):
                self._send({"type": "result", "id": request.get("id"), "ok": True})
                return True
        if kind == "transcript" and self._session_unserved(request, kind):
            await self._disk_transcript(request, request_id)
            return True
        if self._session_unserved(request, kind):
            self._send(
                error_frame(
                    request_id,
                    "no resident slot for session",
                    "session_invalid",
                )
            )
            return True
        if kind == "session" and request.get("op") in ("new", "fork", "import"):
            await self._session_switch(request, request_id)
            return True
        if kind in ("memory_state", "memory_set"):
            slot = self._slot_for(request)
            if slot is not None:
                return await slot.server._handle_line(line)
            self._memory_switch_op(request, request_id, kind)
            return True
        slot = self._slot_for(request, prefer_id=kind in ("approval", "ask"))
        if slot is None:
            self._send(
                error_frame(
                    request_id,
                    "no project: open one first",
                    "no_project",
                )
            )
            return True
        if kind == "approval":
            return slot.server._resolve_approval(request)
        if kind == "ask":
            return slot.server._resolve_ask(request)
        return await slot.server._handle_line(line)

    # -- the memory switch --------------------------------------------------

    def _memory_switch_op(self, request: dict, request_id, kind: str) -> None:
        """Serve the memory switch for a project no slot holds.

        The settings page lists every known project, and most of them are not
        open. The switch is a preference, not session state, so the host answers
        it directly instead of refusing for want of a slot: read resolves the
        project the same way a cold boot would, write stores the local pref.
        """
        from zenagent.app.runtime import memory_switch

        raw = request.get("project")
        target = (
            find_project_root(raw.strip()).resolve()
            if isinstance(raw, str) and raw.strip()
            else Path.cwd()
        )
        if kind == "memory_set":
            enabled = request.get("enabled")
            if not isinstance(enabled, bool):
                self._send(
                    {
                        "type": "error",
                        "id": request_id,
                        "message": "memory_set needs a boolean enabled",
                    }
                )
                return
            try:
                memory_switch.set_project_enabled(target, enabled)
            except OSError as exc:
                self._send(
                    failure_frame(
                        request_id,
                        code="memory_failed",
                        message="could not save the memory switch",
                        exc=exc,
                        op="memory_set",
                    )
                )
                return
        self._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "root": str(target),
                **memory_switch.describe(target),
            }
        )

    # -- terminal -----------------------------------------------------------

    def _terminal_op(self, request: dict, request_id) -> None:
        """Serve one terminal op. The shell lives at host level: opening a
        project neither creates nor stops it, and the client token keeps a
        replaced shell's late frames out of its successor's pane."""
        op = request.get("op")
        label = str(op or "")
        token = request.get("session")
        try:
            if not isinstance(token, str) or token == "":
                raise Refusal("terminal needs a session token")
            if op == "start":
                cwd = request.get("cwd")
                if cwd is not None and not isinstance(cwd, str):
                    raise Refusal("terminal cwd must be a string")
                info = self._terminal.start(
                    token,
                    cwd or None,
                    clamp_dim(request.get("cols"), 80),
                    clamp_dim(request.get("rows"), 24),
                )
                self._send({"type": "result", "id": request_id, "ok": True, **info})
                return
            if op == "write":
                data = request.get("data")
                if not isinstance(data, str):
                    raise Refusal("terminal write needs data")
                self._terminal.write(token, data)
            elif op == "resize":
                self._terminal.resize(
                    token,
                    clamp_dim(request.get("cols"), 80),
                    clamp_dim(request.get("rows"), 24),
                )
            elif op == "close":
                self._terminal.close(token)
            else:
                raise Refusal(f"unknown terminal op: {op}")
            self._send({"type": "result", "id": request_id, "ok": True})
        except Refusal as exc:
            self._send(
                error_frame(
                    request_id,
                    str(exc),
                    exc.code or "terminal_invalid",
                    {"op": label},
                )
            )
        except TerminalError as exc:
            self._send(
                error_frame(request_id, str(exc), "terminal_failed", {"op": label})
            )
        except Exception as exc:  # noqa: BLE001 - a bad op is a result, not a crash
            self._send(
                failure_frame(
                    request_id,
                    code="terminal_failed",
                    message="terminal failed",
                    exc=exc,
                    op=label,
                )
            )

    # -- slot registry ------------------------------------------------------

    def _slot_for(
        self, request: dict, *, prefer_id: bool = False
    ) -> RuntimeSlot | None:
        """The slot a request targets.

        A named project never falls back to the active slot: running a prompt
        in the wrong project is worse than a ``no_project`` refusal. An
        approval/ask id prefix (which names one slot, not just its project)
        outranks the project field so a pending run in a background slot still
        resolves after the person switched away.
        """
        register_host_slots(self)
        id_key = self._id_key(request)
        if prefer_id and id_key is not None:
            return self.slots.get(id_key)
        session_tag = request.get("session")
        if isinstance(session_tag, str) and session_tag.strip():
            holder = self._session_holder(
                session_tag.strip(), self._project_tag(request)
            )
            if holder is not None:
                self.slots.touch(holder.key)
                return holder
        project = request.get("project")
        if isinstance(project, str) and project.strip():
            key = project_key(find_project_root(project))
            slot = self.slots.active_for(key)
            if slot is not None and slot.key in self.slots:
                self.slots.touch(slot.key)
                return slot
            return None
        if id_key is not None:
            slot = self.slots.get(id_key)
            if slot is not None:
                return slot
        return self.slots.active

    @staticmethod
    def _project_tag(request: dict) -> str | None:
        """The request's project root, when it names one."""
        project = request.get("project")
        if isinstance(project, str) and project.strip():
            return project.strip()
        return None

    async def _disk_transcript(self, request: dict, request_id) -> None:
        """Answer ``transcript`` for a session no slot holds, from its file.

        A side pane may show any session of the project without making it the
        foreground one. Only a resident slot can stream frames and take
        submits, which the ``resident: false`` flag tells the client.
        """
        raw = request.get("session")
        path = Path(str(raw or "")).expanduser()
        if not _session_file_readable(path):
            self._send(
                error_frame(
                    request_id,
                    f"no such session: {path.name}",
                    "session_invalid",
                )
            )
            return
        try:
            payload = await asyncio.to_thread(
                disk_transcript,
                path,
                limit=_optional_count(request.get("limit"), minimum=1),
                before=_optional_count(request.get("before"), minimum=0),
            )
        except Exception as exc:  # noqa: BLE001 - a bad file is a result
            self._send(
                failure_frame(
                    request_id,
                    code="session_invalid",
                    message="could not read the session",
                    exc=exc,
                )
            )
            return
        self._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "session": str(path),
                **payload,
            }
        )

    def _session_unserved(self, request: dict, kind: object) -> bool:
        """True when a session-addressed kind names a session nobody holds.

        Approval/ask keep their id-prefix escape: the request id names one slot
        even when the tag is stale, so the id path decides instead of this.
        """
        if kind not in SESSION_ADDRESSED_KINDS:
            return False
        session_tag = request.get("session")
        if not isinstance(session_tag, str) or not session_tag.strip():
            return False
        if kind in ("approval", "ask") and self._id_key(request) is not None:
            return False
        return (
            self._session_holder(session_tag.strip(), self._project_tag(request))
            is None
        )

    def _session_holder(self, session: str, project: str | None) -> RuntimeSlot | None:
        """The resident slot holding ``session`` (project-matched when tagged)."""
        try:
            required = project_key(find_project_root(project)) if project else None
        except Exception:  # noqa: BLE001 - a bad tag is simply unroutable
            return None
        return self.slots.session_holder(session, required)

    @staticmethod
    def _id_key(request: dict) -> str | None:
        for field in ("request_id", "id"):
            value = request.get(field)
            if isinstance(value, str) and ":" in value:
                return value.split(":", 1)[0]
        return None

    async def _open_project_slot(
        self, root: str, *, resume=None, background: bool = False
    ) -> RuntimeSlot:
        """The slot a project open should land on.

        An exact holder of the requested session is activated untouched (its
        run keeps going), a busy slot on another session gets a sibling slot,
        and an idle slot is reused in place — that last case is what the
        desktop follows up with an explicit ``session resume``.
        """
        target = find_project_root(root)
        base = project_key(target)
        resume_path = (
            str(Path(resume).expanduser().resolve()) if resume is not None else None
        )
        if resume_path is not None:
            holder = self.slots.holder(target, resume_path)
            if holder is not None:
                self.slots.activate(holder, background=background)
                return holder
        current = self.slots.active_for(base)
        if current is not None and current.key in self.slots:
            same = resume_path is None or resume_path == current.session_path
            if same or not current.busy:
                self.slots.activate(current, background=background)
                return current
        slot = await self._spawn(target, resume=resume_path, base=base)
        self.slots.activate(slot, background=background)
        return slot

    async def _session_resume(self, request: dict, request_id) -> None:
        """Resume without ever aborting a run that belongs to another session.

        A resume into the session a slot already holds is a no-op; one into an
        idle slot loads in place; one into a busy slot opens a sibling slot.
        A zen router slot never loads in place either: its session is the
        fleet's identity, so browsing away from the router opens a sibling.
        Only the in-place case reaches the server, where ``switch_session``
        would abort — and there it has nothing to abort.
        """
        slot = self._slot_for(request)
        target = request.get("path")
        if slot is None:
            self._send(
                error_frame(request_id, "no project: open one first", "no_project")
            )
            return
        if not isinstance(target, str) or not target.strip():
            # Malformed: let the slot answer with its usual refusal.
            await slot.server._handle_line(json.dumps(request))
            return
        root = Path(slot.runtime.root).resolve()
        resume_path = str(Path(target).expanduser().resolve())
        try:
            holder = self.slots.holder(root, resume_path)
            if holder is not None:
                if holder is not slot:
                    self.slots.activate(holder)
                self._send(
                    {
                        "type": "result",
                        "id": request_id,
                        "ok": True,
                        "path": resume_path,
                    }
                )
                return
            if slot.busy:
                slot = await self._spawn(
                    root, resume=resume_path, base=slot.project_key
                )
                self.slots.activate(slot)
                self._send(
                    {
                        "type": "result",
                        "id": request_id,
                        "ok": True,
                        "path": resume_path,
                    }
                )
                return
        except Refusal as exc:
            self._send(
                error_frame(
                    request_id,
                    str(exc),
                    exc.code or "session_invalid",
                    {"op": "resume"},
                )
            )
            return
        except Exception as exc:  # noqa: BLE001 - a bad session op is a result
            self._send(
                failure_frame(
                    request_id,
                    code="session_failed",
                    message="session failed",
                    exc=exc,
                    op="resume",
                )
            )
            return
        await slot.server._handle_line(json.dumps(request))

    async def _session_switch(self, request: dict, request_id) -> None:
        """Session-switching ops never abort a running conversation.

        A session-tagged request (v3 GUI) whose holder is busy gets a sibling
        slot instead of the kernel's ``session_lease_busy`` refusal: ``new``
        opens a fresh session in the sibling, ``import`` loads the file there
        (``resume=<file>`` would fight the busy holder's lease, so the
        sibling starts fresh). The sibling is activated, so ``session list``
        reports it current and the GUI follows while the busy run keeps
        running. ``fork`` and every untagged request keep the old path
        verbatim — forwarded, refused by the kernel when busy — so v2
        clients and the TUI see no behavior change.
        """
        slot = self._slot_for(request)
        session_tag = request.get("session")
        tagged = isinstance(session_tag, str) and session_tag.strip() != ""
        op = request.get("op")
        if slot is None:
            self._send(error_frame(request_id, "no project: open one first", "no_project"))
            return
        if not tagged or not slot.busy or op == "fork":
            await slot.server._handle_line(json.dumps(request))
            return
        try:
            root = Path(slot.runtime.root).resolve()
            sibling = await self._spawn(
                root, resume=None, base=slot.project_key
            )
            self.slots.activate(sibling)
            if op == "new":
                self._send(
                    {
                        "type": "result",
                        "id": request_id,
                        "ok": True,
                        "path": sibling.session_path,
                    }
                )
                return
            await sibling.server._handle_line(json.dumps(request))
        except Refusal as exc:
            self._send(
                error_frame(
                    request_id,
                    str(exc),
                    exc.code or "session_invalid",
                    {"op": str(op)},
                )
            )
        except Exception as exc:  # noqa: BLE001 - a bad switch is a result
            self._send(
                failure_frame(
                    request_id,
                    code="session_failed",
                    message="session failed",
                    exc=exc,
                    op=str(op),
                )
            )

    async def _spawn(
        self, root: Path, *, resume, base: str
    ) -> RuntimeSlot:
        """Prepare and register one slot for ``root``.

        Key allocation is the registry's; only the build half (runtime
        preparation, slot adoption, approval wiring) is ours.
        """

        async def build(key: str) -> RuntimeSlot:
            return await self._build_slot(key, root=root, resume=resume)

        return await self.slots.spawn(base=base, build=build)

    async def _build_slot(self, key: str, *, root: Path, resume) -> RuntimeSlot:
        """The transport half of a spawn: prepare the runtime, adopt its slot."""
        options = replace(self._options, root=root, resume=resume)
        try:
            prepared = await prepare(
                options,
                stream_fn=self._stream_fn,
                assume_yes=self._assume_yes,
                allow_missing_key=True,
                provider_overrides=host_provider_overrides(self),
            )
        except SessionLeaseBusy as exc:
            raise Refusal(str(exc), code="session_lease_busy") from exc
        note_missing_key(prepared, options.model_id)
        if self._warn is not None:
            for warning in prepared.runtime.warnings:
                self._warn(warning)
        slot = RuntimeSlot.adopt(
            prepared,
            write_line=self._write_line,
            approval_timeout_s=self._approval_timeout_s,
            key=key,
        )
        slot.server.approval_router = self._approvals
        attach_host_swarm_listener(self, slot)
        await prepare_new_slot(self, slot)
        return slot

    # -- project ops --------------------------------------------------------

    async def _project(self, request: dict, request_id) -> None:
        op = request.get("op")
        label = str(op or "")
        try:
            if op in ("open", "switch"):
                await self._project_open(request, request_id)
                return
            if op == "close":
                await self._project_close(request, request_id)
                return
            if op == "delete":
                await self._project_delete(request, request_id)
                return
            if op == "relocate":
                await self._project_relocate(request, request_id)
                return
            raise Refusal(f"unknown project op: {op}")
        except Refusal as exc:
            self._send(
                error_frame(
                    request_id,
                    str(exc),
                    exc.code or "project_invalid",
                    {"op": label},
                )
            )
        except Exception as exc:  # noqa: BLE001 - a bad op is a result, not a crash
            self._send(
                failure_frame(
                    request_id,
                    code="project_failed",
                    message="project failed",
                    exc=exc,
                    op=label,
                )
            )

    async def _project_open(self, request: dict, request_id) -> None:
        root = request.get("root")
        if not isinstance(root, str) or not root.strip():
            raise Refusal("open needs root")
        slot = await self._open_project_slot(
            root,
            resume=request.get("resume"),
            background=bool(request.get("background")),
        )
        self._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "root": slot.server.project,
                "key": slot.key,
                "session": str(slot.runtime.session.path),
                "active": self.slots.active.server.project if self.slots.active else "",
                "resident": self.resident,
            }
        )

    async def _project_close(self, request: dict, request_id) -> None:
        root = request.get("root")
        if not isinstance(root, str) or not root.strip():
            raise Refusal("close needs root")
        key = project_key(root)
        targets = [slot for slot in self.slots.values() if slot.project_key == key]
        if any(slot.pinned for slot in targets):
            raise Refusal("project is busy", code="project_busy")
        for slot in targets:
            await self.slots.drop(slot.key)
        self._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "root": str(find_project_root(root).resolve()),
                "closed": bool(targets),
                "active": self.slots.active.server.project if self.slots.active else "",
                "resident": self.resident,
            }
        )

    async def _project_relocate(self, request: dict, request_id) -> None:
        old_root = request.get("from")
        new_root = request.get("to")
        if not isinstance(old_root, str) or not old_root.strip():
            raise Refusal("relocate needs from")
        if not isinstance(new_root, str) or not new_root.strip():
            raise Refusal("relocate needs to")
        if any(
            slot.project_key == project_key(old_root) for slot in self.slots.values()
        ):
            raise Refusal(
                "cannot relocate an open project; close it first",
                code="project_busy",
            )
        slot = self.slots.active
        if slot is None:
            raise Refusal("no project to serve the relocate", code="no_project")
        await slot.server._project(request, request_id)

    # -- teardown -----------------------------------------------------------

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._terminal.close()
        await stop_bot_host(self)
        await close_host_browsers(self)
        await shutdown_host_swarms(self)
        await self.slots.close_all()
        self._approvals.clear()

    def _send(self, payload: dict) -> None:
        if self._write_line is not None:
            self._write_line(json.dumps(payload, ensure_ascii=False, default=str))
