"""session / transcript wire handlers (mixin of RpcServer)."""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import asdict
from pathlib import Path

from zenagent.app.compaction_chat import CompactionRefused
from zenagent.app.sessions.lease import SessionLeaseBusy
from zenagent.cli.rpc.errors import Refusal, error_frame, failure_frame

#: Session ops that rewrite or replace the live conversation. Refused while a
#: compaction streams, because the summary and its kept tail are appended to
#: the session the agent held when the summarizer started.
_LIVE_CONVERSATION_OPS = frozenset({"new", "fork", "resume", "import"})

#: Server-side diagnostics; raw exception detail never crosses the wire.
logger = logging.getLogger(__name__)

#: Subagent transcripts a client may watch at once (tabs, mostly closed ones).
_MAX_WATCHED_SUBAGENTS = 16
#: Patch counters kept for unwatched children (a re-opened panel reads one).
_MAX_SUBAGENT_SEQ = 256


def _pending_drop(chat, request: dict) -> dict:
    """Remove one pending row without returning its text to the composer."""
    if chat is None:
        raise Refusal("pending_drop needs a runtime")
    pending_id = request.get("pending_id")
    if not isinstance(pending_id, int):
        raise Refusal("pending_drop needs pending_id")
    # A drop returns no text by design, so existence is read off the queue
    # before it is taken; the response says whether a row actually went.
    found = any(item.id == pending_id for item in chat.status.pending)
    chat.dequeue_pending(pending_id, keep_text=False)
    return {"dropped": found}


async def session_list_frame(
    sessions, *, scope: str, live: Iterable[Path] = (), archived: str = "exclude"
) -> dict:
    """The ``session list`` answer, shared by a slot's server and the host.

    ``live`` names sessions other runtimes hold right now: a run streaming in
    a sibling slot has no transcript yet, so a listing that reads only files
    would drop it the moment the person switches away. The host knows its
    slots; a lone runtime passes nothing. ``archived`` filters by the archive
    sidecar — ``"exclude"`` is the sidebar, ``"only"`` the settings view.
    """
    # Listing parses every transcript in every project; off the loop it
    # cannot stall streaming events or the next request behind it.
    entries = await asyncio.to_thread(
        sessions.entries, scope=scope, live=live, archived=archived
    )
    return {"scope": scope, "sessions": [entry.as_wire() for entry in entries]}


def dispatch_session_snapshot(ops, kind: str, request: dict, request_id) -> bool:
    """The two per-id snapshot ops: one child's transcript, one job's output.

    Both take a single id and answer with a snapshot, so they share one
    dispatch arm; the id each needs is the only difference. Module level, not
    a method: the shape budget counts the dispatch arms a class carries.
    """
    field = "call_id" if kind == "subagent_transcript" else "job_id"
    value = request.get(field)
    if not isinstance(value, str) or not value.strip():
        ops._send(
            {
                "type": "error",
                "id": request_id,
                "message": f"{kind} needs {field}",
            }
        )
        return True
    if kind == "subagent_transcript":
        ops._send(ops._subagent_transcript_result(request_id, value, request))
    else:
        ops._send(ops._job_output_result(request_id, value))
    return True


class MissingSessionFile(Refusal):
    """``session op=import`` named a file that is not there (path kept here so
    only its basename crosses the wire)."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"no such session: {path}")
        self.path = path


_ARCHIVE_MODES = ("exclude", "include", "only")


def _archived_mode(request: dict) -> str:
    """The listing's archive filter; junk keeps the sidebar default."""
    mode = request.get("archived")
    return mode if mode in _ARCHIVE_MODES else "exclude"


def _optional_count(value: object, *, minimum: int) -> int | None:
    """One optional wire count; a malformed value is ignored, not an error.

    Paging is an optimization: a client that sends a bad cursor still gets
    the full snapshot instead of a broken page. Bools are rejected on
    purpose — ``True`` is an ``int`` in Python but never a cursor.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= minimum else None


def _page_views(
    views: list, *, limit: int | None, before: int | None
) -> tuple[list, bool]:
    """Slice one page of views; ``(page, has_more_before)``.

    ``before`` is the exclusive end cursor, so a client that already holds
    the tail asks for ``before=<first loaded index>``. Appends at the tail
    (the live turn) never shift an older page; a cursor past the end clamps
    to the snapshot.
    """
    end = len(views) if before is None else min(before, len(views))
    start = 0 if limit is None else max(0, end - limit)
    return views[start:end], start > 0


def trace_payload(rows: list[dict]) -> dict:
    """The ledger's skeleton: run boundaries, retries, rewind branches.

    Deliberately not paged with the transcript. These records are the grouping
    bones, so slicing them would misalign groups against every row; they are
    also low-frequency (one run_start/run_end per run), so the whole set stays
    small. Timestamps are normalized to milliseconds because an older session
    wrote whole seconds.
    """
    from zenagent.app.sessions import records as rec
    from zenagent.clock import normalize_ms

    runs: list[dict] = []
    retries: list[dict] = []
    branches: list[dict] = []
    started_at: int | None = None
    for record in rows:
        kind = rec.record_type(record)
        stamp = normalize_ms(record.get("timestamp"))
        if kind == rec.RUN_START:
            started_at = stamp
        elif kind == rec.RUN_END:
            runs.append(
                {
                    "started_at": started_at if started_at is not None else (stamp or 0),
                    "ended_at": stamp,
                    "duration_ms": record.get("duration_ms"),
                    "termination": record.get("termination"),
                    "turns": record.get("turns"),
                    "detail": record.get("detail"),
                }
            )
            started_at = None
        elif kind == rec.RETRY:
            retries.append(
                {
                    "timestamp": stamp or 0,
                    "attempt": int(record.get("attempt") or 0),
                    "max_retries": int(record.get("max_retries") or 0),
                    "delay_ms": int(record.get("delay_ms") or 0),
                    "error": str(record.get("error") or ""),
                    "model": str(record.get("model") or ""),
                }
            )
        elif kind == rec.BRANCH:
            branches.append(
                {
                    "timestamp": stamp or 0,
                    "cut": int(record.get("cut") or 0),
                    "skip": record.get("skip"),
                }
            )
    return {"runs": runs, "retries": retries, "branches": branches}


def disk_transcript(
    path: Path, *, limit: int | None, before: int | None
) -> dict:
    """One session file's transcript, read straight from disk.

    A session nobody holds a slot for still has a file, and a GUI showing it in
    a side pane must not switch the foreground conversation just to read it.
    Same view models and paging as the resident snapshot; ``resident`` is false
    so the client knows frames will not stream and only a resume makes it live.
    """

    from zenagent.agent.session import Session
    from zenagent.app.views import TranscriptBuilder

    session = Session(path)
    messages = session.load()
    builder = TranscriptBuilder()
    builder.load(messages, list(session.records))
    views = [asdict(view) for view in builder.views]
    page, has_more_before = _page_views(views, limit=limit, before=before)
    return {
        "transcript": page,
        "notices": [],
        "compactions": [],
        "trace": trace_payload(list(session.records)),
        "hasMoreBefore": has_more_before,
        "total": len(views),
        "resident": False,
    }


async def _compact_session(ops) -> dict:
    """``session op=compact``: a refusal is an answer, not a failure.

    ``compact_now`` raises :class:`CompactionRefused` for a manual refusal
    since the reason became user-visible; this op keeps its historical wire
    answer (``compacted: false``) so a client that never asks why sees no
    change.
    """
    if ops.chat is None:
        raise Refusal("compaction needs a runtime")
    try:
        notice = await ops.chat.compact_now()
    except CompactionRefused:
        return {"compacted": False}
    if notice is None:
        return {"compacted": False}
    return {"compacted": True, "path": str(ops.runtime.session.path)}


class HostSessionOps:
    """Host-side session ops: the ones that need no resident runtime.

    ``list`` answers with every slot's live session merged in; ``archive``
    writes the archive sidecar straight to disk, so the settings page can
    put away (and restore) a project's history without opening it.
    """

    async def _session_list(self, slot, request: dict, request_id) -> None:
        """Answer the list with every resident slot's live session.

        A transcript lands only when the turn ends, so a run streaming in a
        sibling slot is in no file the slot's own listing reads: switch away
        and the sidebar loses it. The host owns the slots; merge them here.
        """
        scope = "all" if request.get("scope") == "all" else "project"
        archived = (
            request.get("archived")
            if request.get("archived") in ("exclude", "include", "only")
            else "exclude"
        )
        live = [
            other.runtime.session.path
            for other in self.slots.values()
            if other is not slot and (scope == "all" or other.root == slot.root)
        ]
        try:
            frame = await session_list_frame(
                slot.server.sessions, scope=scope, live=live, archived=archived
            )
        except Exception as exc:  # noqa: BLE001 - a bad listing is a result
            self._send(
                failure_frame(
                    request_id,
                    code="session_failed",
                    message="session failed",
                    exc=exc,
                    op="list",
                )
            )
            return
        self._send({"type": "result", "id": request_id, "ok": True, **frame})


    async def _session_archive(self, request: dict, request_id) -> None:
        """Archive/restore a session straight on the sidecar — no slot needed.

        A session nobody holds is exactly the settings-page case (its project
        may not even be open). Only *archiving* a session a busy slot holds as
        current is refused: the run owns that conversation. Restoring touches
        nothing a run could own, so it is never refused.
        """
        try:
            target = request.get("path")
            if not isinstance(target, str) or not target.strip():
                raise Refusal("archive needs path")
            archived = request.get("archived")
            if not isinstance(archived, bool):
                raise Refusal("archive needs archived: true or false")
            path = Path(target).expanduser()
            holder = self._session_holder(str(path), self._project_tag(request))
            if archived and holder is not None and holder.busy:
                raise Refusal(
                    "busy: cancel the run before archiving a session",
                    code="session_busy",
                )
            from zenagent.agent.session import set_session_archived

            stamp = await asyncio.to_thread(set_session_archived, path, archived)
        except Refusal as exc:
            self._send(
                error_frame(
                    request_id,
                    str(exc),
                    exc.code or "session_invalid",
                    {"op": "archive"},
                )
            )
            return
        except Exception as exc:  # noqa: BLE001 - a bad session op is a result
            self._send(
                failure_frame(
                    request_id,
                    code="session_invalid",
                    message="session archive failed",
                    exc=exc,
                    op="archive",
                )
            )
            return
        self._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "path": str(path),
                "archived": archived,
                "archived_at": stamp,
            }
        )


class SessionOps:
    """Mixin: see server.py for the composed RpcServer."""

    # -- live subagent rows -------------------------------------------------

    def _init_subagent_stream(self) -> None:
        #: Call ids a client is painting: only those get live row patches, so
        #: an unopened child costs a watcher nothing. Bounded, oldest evicted.
        self._watched_subagents: OrderedDict[str, None] = OrderedDict()
        #: Patch counter per call id. It survives an unwatch so a re-opened
        #: panel can tell which buffered patches its snapshot already has.
        self._subagent_seq: OrderedDict[str, int] = OrderedDict()

    def on_subagent_event(self, call_id: str, kind: str, payload: dict) -> None:
        """Forward one child row patch to the clients watching that call id.

        Installed as the runtime's subagent observer, so it runs on the child's
        event loop for every forwarded event; a failure here would surface as a
        broken child, hence the guard.
        """
        if self.chat is None:
            return
        try:
            patch = self.chat.on_subagent_event(call_id, kind, payload)
        except Exception:  # observability must not break a run
            logger.debug("subagent observer failed", exc_info=True)
            return
        if patch is None or call_id not in self._watched_subagents:
            return
        self._send(
            {
                "type": "subagent_event",
                "call_id": call_id,
                "seq": self._bump_subagent_seq(call_id),
                "patch": patch,
            }
        )

    def _bump_subagent_seq(self, call_id: str) -> int:
        seq = self._subagent_seq.get(call_id, 0) + 1
        self._subagent_seq[call_id] = seq
        self._subagent_seq.move_to_end(call_id)
        while len(self._subagent_seq) > _MAX_SUBAGENT_SEQ:
            self._subagent_seq.popitem(last=False)
        return seq

    def _watch_subagent(self, call_id: str) -> None:
        """Remember that a client paints this child; the oldest watch evicts."""
        self._watched_subagents[call_id] = None
        self._watched_subagents.move_to_end(call_id)
        while len(self._watched_subagents) > _MAX_WATCHED_SUBAGENTS:
            self._watched_subagents.popitem(last=False)

    def _unwatch_subagent(self, call_id: str) -> None:
        self._watched_subagents.pop(call_id, None)

    def _close_subagent_stream(self) -> None:
        """Slot teardown: stop forwarding into a writer that may be closing."""
        runtime = getattr(self, "runtime", None)
        if runtime is not None and runtime.subagent_observer == self.on_subagent_event:
            runtime.subagent_observer = None
        self._watched_subagents.clear()

    def _transcript_result(
        self, request_id, request: dict | None = None
    ) -> dict:
        """The current transcript as view models (the TUI reducer's output).

        A GUI that resumes or switches sessions has no event journal to replay:
        this snapshot is its baseline, and live events then apply on top of it.
        Optional ``limit``/``before`` page it for long sessions.
        """

        from zenagent.app.sessions import records

        views: list = []
        notices: list = []
        compactions: list[dict] = []
        trace: dict = {"runs": [], "retries": [], "branches": []}
        if self.chat is not None:
            session = getattr(self.runtime, "session", None)
            if session is not None:
                session.ensure_loaded()
                compactions = [
                    record
                    for record in session.records
                    if records.is_compaction(record)
                ]
                trace = trace_payload(list(session.records))
            views = [asdict(view) for view in self.chat.transcript]
            notices = [
                asdict(notice)
                for notice in self.chat.notices_snapshot
                if notice.source != "compaction"
            ]
        payload = request or {}
        total = len(views)
        views, has_more_before = _page_views(
            views,
            limit=_optional_count(payload.get("limit"), minimum=1),
            before=_optional_count(payload.get("before"), minimum=0),
        )
        return {
            "type": "result",
            "id": request_id,
            "ok": True,
            "transcript": views,
            "notices": notices,
            "compactions": compactions,
            "trace": trace,
            "hasMoreBefore": has_more_before,
            # The absolute row count: a tail page starts at ``total - len(page)``
            # and that index — not the page length — is the next ``before``.
            "total": total,
            # This slot holds the session, so frames stream and submits go
            # direct; the disk snapshot in ``disk_transcript`` says false.
            "resident": True,
        }


    def _job_output_result(self, request_id, job_id: str) -> dict:
        """One background job's captured output, for the overview's job list.

        The status frame carries the job's identity and state but not its
        output: up to 32 retained jobs of 30 KB each would make every status
        push enormous. The list asks for one job's text only when the reader
        opens it, which is also when it has to be current.
        """
        from zenagent.tools.jobs import get_job_manager

        try:
            job = get_job_manager().snapshot(job_id)
        except RuntimeError:  # no running loop (sync tests)
            job = None
        if job is None:
            return {
                "type": "error",
                "id": request_id,
                "message": f"unknown job: {job_id}",
            }
        return {
            "type": "result",
            "id": request_id,
            "ok": True,
            "job_id": job.id,
            "status": job.status,
            "command": job.command,
            "output": job.output,
            "exit_code": job.exit_code,
            "duration_ms": job.duration_ms,
        }

    def _subagent_transcript_result(
        self, request_id, call_id: str, request: dict | None = None
    ) -> dict:
        """One ``task`` child's conversation, live buffer or persisted sidecar.

        ``available`` is false when neither exists (an old session whose
        sidecar is gone), so the client can say so instead of showing an
        empty conversation. Optional ``after`` returns only the views the
        client does not hold yet; ``total`` is the full count, so a poller
        can prove it did not skip a row. Optional ``watch`` (default true)
        subscribes this call's live row patches; ``false`` releases them when
        the panel closes.
        """

        if (request or {}).get("watch") is False:
            self._unwatch_subagent(call_id)
        else:
            # Watch first, snapshot second — one event-loop step, so no patch
            # can slip between them and be lost.
            self._watch_subagent(call_id)
        transcript = (
            self.chat.subagent_transcript(call_id) if self.chat is not None else None
        )
        views = [asdict(view) for view in transcript or []]
        after = _optional_count((request or {}).get("after"), minimum=0)
        if after is not None:
            # The increment carries non-tail mutations: an earlier card can
            # settle (or keep streaming progress) at its original index long
            # after the cursor moved past it. Re-send those still running;
            # the stale ones are dropped by ``after`` itself, so a client that
            # never sends ``after`` still gets the full snapshot.
            running = [
                view for view in views[:after] if view.get("status") == "running"
            ]
            views = running + views[after:]
        return {
            "type": "result",
            "id": request_id,
            "ok": True,
            "available": transcript is not None,
            "transcript": views,
            "total": len(transcript or []),
            # The client buffers patches while this snapshot is in flight; the
            # ones already folded into it carry a seq at or below this.
            "patch_seq": self._subagent_seq.get(call_id, 0),
        }


    async def _session(self, request: dict, request_id) -> None:
        op = request.get("op")
        label = op if isinstance(op, str) else ""
        try:
            result = await self._session_op(op, request)
        except SessionLeaseBusy as exc:
            self._send(
                error_frame(
                    request_id,
                    str(exc),
                    "session_lease_busy",
                    {"op": label},
                )
            )
            return
        except MissingSessionFile as exc:
            self._send(
                failure_frame(
                    request_id,
                    code="session_import_missing",
                    message="session import failed",
                    exc=exc,
                    op="import",
                    path=exc.path,
                )
            )
            return
        except Refusal as exc:
            # Authored validation text ("resume needs path") is already safe;
            # the code tells the busy refusals (cancel the run first) apart
            # from malformed requests.
            self._send(
                error_frame(
                    request_id,
                    str(exc),
                    exc.code or "session_invalid",
                    {"op": label},
                )
            )
            return
        except Exception as exc:  # noqa: BLE001 - a bad session op is a result, not a crash
            self._send(
                failure_frame(
                    request_id,
                    code="session_failed",
                    message="session failed",
                    exc=exc,
                    op=label,
                )
            )
            return
        self._send({"type": "result", "id": request_id, "ok": True, **(result or {})})


    async def _session_op(self, op: str, request: dict) -> dict:
        if self.runtime is None or self.sessions is None:
            raise Refusal("session requests need a runtime")
        # A compaction is rewriting the live session file and the agent's
        # messages; swapping either one underneath it would append the old
        # conversation's summary into the new file. A tagged desktop request
        # never reaches this slot while busy (the host opens a sibling), so
        # this is the untagged v2 path — refuse instead of corrupting.
        if op in _LIVE_CONVERSATION_OPS and self._compaction_in_flight():
            raise Refusal(
                "busy: compaction in progress", code="session_busy"
            )
        if op == "current":
            path = self.runtime.session.path
            return {"path": str(path), "name": path.stem}
        if op == "list":
            scope = "all" if request.get("scope") == "all" else "project"
            return await session_list_frame(
                self.sessions, scope=scope, archived=_archived_mode(request)
            )
        if op == "new":
            path = await self.sessions.new()
            if self.chat is not None:
                self.chat.reload_transcript(drop_pending=True)
            return {"path": str(path)}
        if op == "fork":
            # A path names a row the client only lists: the fork is written in
            # that row's own project and the slot keeps its conversation.
            # Without one, the open conversation is forked and the slot moves
            # into the fork.
            target = request.get("path")
            wanted = (
                Path(target).expanduser()
                if isinstance(target, str) and target.strip()
                else None
            )
            opens_fork = wanted is None or wanted == self.runtime.session.path
            try:
                path = await self.sessions.fork(wanted)
            except ValueError as exc:
                raise Refusal(str(exc), code="session_invalid") from exc
            if self.chat is not None and opens_fork:
                self.chat.reload_transcript(drop_pending=True)
            return {"path": str(path), "opened": opens_fork}
        if op == "rename":
            target = request.get("path")
            if not isinstance(target, str) or not target.strip():
                raise Refusal("rename needs path")
            title = request.get("title")
            if not isinstance(title, str):
                raise Refusal("rename needs title")
            try:
                stored = self.sessions.rename(Path(target).expanduser(), title)
            except ValueError as exc:
                raise Refusal(str(exc), code="session_invalid") from exc
            return {"path": str(Path(target).expanduser()), "title": stored}
        if op == "pin":
            target = request.get("path")
            if not isinstance(target, str) or not target.strip():
                raise Refusal("pin needs path")
            pinned = request.get("pinned")
            if not isinstance(pinned, bool):
                raise Refusal("pin needs pinned: true or false")
            try:
                state = self.sessions.set_pin(Path(target).expanduser(), pinned)
            except ValueError as exc:
                raise Refusal(str(exc), code="session_invalid") from exc
            return {"path": str(Path(target).expanduser()), "pinned": state}
        if op == "resume":
            target = request.get("path")
            if not isinstance(target, str) or not target.strip():
                raise Refusal("resume needs path")
            await self.sessions.resume(Path(target))
            if self.chat is not None:
                self.chat.reload_transcript(drop_pending=True)
            return {"path": str(self.runtime.session.path)}
        if op == "import":
            target = request.get("path")
            if not isinstance(target, str) or not target.strip():
                raise Refusal("import needs path")
            path = Path(target).expanduser()
            if not path.is_file():
                raise MissingSessionFile(path)
            await self.runtime.switch_session(path)
            if self.chat is not None:
                self.chat.reload_transcript(drop_pending=True)
            return {"path": str(path)}
        if op == "undo":
            if self.busy:
                raise Refusal(
                    "busy: cancel the run before undoing", code="session_busy"
                )
            result = self.sessions.undo()
            if result is None:
                return {"dropped": 0, "path": None}
            dropped, path = result
            if self.chat is not None:
                self.chat.reload_transcript(drop_pending=True)
            return {"dropped": dropped, "path": str(path)}
        if op == "delete":
            target = request.get("path")
            if not isinstance(target, str) or not target.strip():
                raise Refusal("delete needs path")
            # Only the slot's own conversation belongs to its run. The desktop
            # views sessions no slot holds, so its delete arrives tagged with
            # the session on screen and lands on whatever slot is active:
            # trashing somebody else's file must not wait on, or disturb, a
            # live run (and must not drop the run's queued turns).
            own = Path(target) == self.runtime.session.path
            if own and self.busy:
                raise Refusal(
                    "busy: cancel the run before deleting a session",
                    code="session_busy",
                )
            trashed = self.sessions.delete(Path(target))
            if self.chat is not None and own:
                self.chat.reload_transcript(drop_pending=True)
            return {"path": str(trashed)}
        if op == "compact":
            return await _compact_session(self)
        if op == "retry":
            if self.chat is None:
                raise Refusal("retry needs a runtime")
            text = self.chat.retry()
            if text is None:
                return {"retried": False}
            return {"retried": True, "text": text}
        if op == "export":
            fmt = request.get("format") or "md"
            target = request.get("path") or self.runtime.session.path
            exported = self.sessions.export(Path(target), fmt)
            return {"path": str(exported)}
        if op == "promote":
            if self.chat is None:
                raise Refusal("promote needs a runtime")
            pending_id = request.get("pending_id")
            if not isinstance(pending_id, int):
                raise Refusal("promote needs pending_id")
            target = request.get("to") or "steer"
            return {"outcome": self.chat.promote(pending_id, to=target)}
        if op == "pending_drop":
            return _pending_drop(self.chat, request)
        if op == "dequeue":
            if self.chat is None:
                raise Refusal("dequeue needs a runtime")
            pending_id = request.get("pending_id")
            if isinstance(pending_id, int):
                # One named row, either lane (the dock's per-row 取回).
                text = self.chat.dequeue_pending(pending_id)
            else:
                text = self.chat.dequeue_follow_up()
            return {"dequeued": text is not None, "text": text}
        if op == "interrupt_pending":
            if self.chat is None:
                raise Refusal("interrupt_pending needs a runtime")
            pending_id = request.get("pending_id")
            if not isinstance(pending_id, int):
                raise Refusal("interrupt_pending needs pending_id")
            sent = await self.chat.interrupt_pending(pending_id)
            return {"sent": sent}
        if op == "clear_continuations":
            if self.chat is None:
                raise Refusal("clear_continuations needs a runtime")
            return {"cleared": self.chat.clear_continuations()}
        if op == "clear_pending":
            if self.chat is None:
                raise Refusal("clear_pending needs a runtime")
            return {"cleared": self.chat.clear_pending()}
        if op == "clear_todos":
            if self.chat is None:
                raise Refusal("clear_todos needs a runtime")
            return {"cleared": self.chat.clear_todos()}
        raise Refusal(f"unknown session op: {op}")
