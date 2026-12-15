import asyncio
import json
import threading
from datetime import datetime
from pathlib import Path

from zenagent import project
from zenagent.app.runtime.app_spec import ExtRpcError, ZenAppSpec
from zenagent.app.runtime.core import RuntimeOptions
from zenagent.cli.rpc.host import RpcHost
from zenagent.cli.rpc.ops_ext import _HostContext
from zenagent.providers.catalog import Model, ProviderConfig
from zenagent.providers.compat import CompatFlags
from zenagent.types import Cost


def _no_stream(*args, **kwargs):
    return None


async def test_rpc_ext_host_slot_routing_events_errors_and_provider_upsert(tmp_path):
    writes: list[str] = []

    async def auth_status(ctx, params):
        ctx.emit_event("lingqi.auth", "token_refreshed", {"ok": True})
        return {"loggedIn": True, "echo": params.get("v")}

    async def auth_login(ctx, params):
        m = Model(
            id="cloud-v2",
            provider="lingqi",
            api="openai-completions",
            base_url="https://api.lingqi.invalid/v1",
            context_window=64000,
            max_tokens=4096,
            reasoning=False,
            cost=Cost(),
            compat=CompatFlags(),
        )
        ctx.upsert_providers(
            [
                ProviderConfig(
                    id="lingqi",
                    name="Lingqi",
                    base_url=m.base_url,
                    api_key_env="",
                    adapter="",
                    models=[m],
                )
            ]
        )
        return {"updated": True}

    async def doc_tree(ctx, params):
        if params.get("fail_biz"):
            raise ExtRpcError("doc_locked", "document is locked", {"doc": "ch1"})
        if params.get("fail_crash"):
            raise RuntimeError("/secret/internal/path boom")
        ctx.emit_event("lingqi.sync", "synced", {"root": ctx.root.name})
        return {"root": str(ctx.root)}

    spec = ZenAppSpec(
        id="lingqi",
        name="Lingqi",
        rpc_host_handlers={"lingqi.auth": {"status": auth_status, "login": auth_login}},
        rpc_slot_handlers={"lingqi.doc": {"tree": doc_tree}},
    )
    host = RpcHost(
        initial=None,
        options=RuntimeOptions(root=tmp_path, app=spec),
        read_line=lambda: None,
        write_line=writes.append,
        stream_fn=lambda *a, **kw: None,
    )
    try:
        # 1) hello includes app id
        await host._handle_line(json.dumps({"type": "hello", "id": "h1"}))
        assert json.loads(writes[-1])["app"] == "lingqi"

        # 2) host op works with zero slots AND ignores stale session tag
        await host._handle_line(
            json.dumps(
                {
                    "type": "ext",
                    "id": "e1",
                    "ns": "lingqi.auth",
                    "op": "status",
                    "params": {"v": 42},
                    "session": str(tmp_path / "closed.jsonl"),
                }
            )
        )
        frames = [json.loads(w) for w in writes[-2:]]
        assert frames[0]["type"] == "event" and frames[0]["event"]["type"] == "ext_event"
        assert "project" not in frames[0]
        assert frames[1] == {
            "type": "result",
            "id": "e1",
            "ok": True,
            "data": {"loggedIn": True, "echo": 42},
        }

        # 3) slot op with no open project -> no_project
        await host._handle_line(
            json.dumps({"type": "ext", "id": "e2", "ns": "lingqi.doc", "op": "tree"})
        )
        assert json.loads(writes[-1])["code"] == "no_project"

        # 4) host upsert_providers before project open -> newly spawned slot inherits it
        await host._handle_line(
            json.dumps({"type": "ext", "id": "e3", "ns": "lingqi.auth", "op": "login"})
        )
        book = tmp_path / "book1"
        book.mkdir()
        await host._handle_line(
            json.dumps({"type": "project", "op": "open", "id": "p1", "root": str(book)})
        )
        assert "lingqi" in host.active.runtime.catalog

        # 5) slot op succeeds and emits project/session-tagged ext_event
        await host._handle_line(
            json.dumps({"type": "ext", "id": "e4", "ns": "lingqi.doc", "op": "tree"})
        )
        ev_frame, res_frame = json.loads(writes[-2]), json.loads(writes[-1])
        assert (
            ev_frame["event"]["type"] == "ext_event"
            and ev_frame["project"] == str(book.resolve())
            and ev_frame["session"]
        )
        assert res_frame["ok"] is True and res_frame["data"]["root"] == str(
            book.resolve()
        )

        # 5b) live slot can immediately switch to a newly upserted model, AND
        # get_slot_context(session="missing") must NOT fall back to slots.active
        host_ctx = _HostContext(spec, host)
        assert host_ctx.get_slot_context(session="nonexistent-session.jsonl") is None
        host_ctx.upsert_providers(
            [
                ProviderConfig(
                    id="lingqi2",
                    name="Lingqi2",
                    base_url="https://api.lingqi2.test/v1",
                    api_key_env="",
                    adapter="openai-completions",
                    models=[
                        Model(
                            id="v2",
                            provider="lingqi2",
                            api="openai-completions",
                            base_url="https://api.lingqi2.test/v1",
                            context_window=64000,
                            max_tokens=4096,
                            reasoning=False,
                            cost=Cost(),
                            compat=CompatFlags(),
                        )
                    ],
                )
            ]
        )
        await host._handle_line(
            json.dumps(
                {
                    "type": "model",
                    "id": "m1",
                    "model_id": "lingqi2/v2",
                }
            )
        )
        switch_res = json.loads(writes[-1])
        assert switch_res.get("ok") is True, switch_res
        assert host.active.runtime.model.id == "v2"

        # 6) ExtRpcError vs sanitized crash
        await host._handle_line(
            json.dumps(
                {
                    "type": "ext",
                    "id": "e5",
                    "ns": "lingqi.doc",
                    "op": "tree",
                    "params": {"fail_biz": True},
                }
            )
        )
        assert json.loads(writes[-1])["code"] == "doc_locked"
        await host._handle_line(
            json.dumps(
                {
                    "type": "ext",
                    "id": "e6",
                    "ns": "lingqi.doc",
                    "op": "tree",
                    "params": {"fail_crash": True},
                }
            )
        )
        err = json.loads(writes[-1])
        assert err["code"] == "ext_failed" and "/secret/internal/path" not in err["message"]
    finally:
        await host.close()
        project.reset_app_dirs()


async def test_on_slot_start_failure_rolls_back_slot(tmp_path):
    closed = []

    async def fail_start(ctx):
        raise RuntimeError("sync init failed")

    spec = ZenAppSpec(
        id="badslot",
        name="BadSlot",
        on_slot_start=fail_start,
        on_slot_close=lambda ctx: closed.append(True),
    )
    writes = []
    host = RpcHost(
        initial=None,
        options=RuntimeOptions(root=tmp_path, app=spec),
        read_line=lambda: None,
        write_line=writes.append,
        stream_fn=lambda *a, **kw: None,
    )
    try:
        book = tmp_path / "book2"
        book.mkdir()
        await host._handle_line(
            json.dumps({"type": "project", "op": "open", "id": "p1", "root": str(book)})
        )
        assert json.loads(writes[-1])["type"] == "error"
        assert len(list(host.slots.values())) == 0
    finally:
        await host.close()
        project.reset_app_dirs()


async def test_emit_event_from_a_worker_thread_is_delivered_by_the_loop(tmp_path):
    """A handler may spawn a thread and push an ext_event from it.

    Writing to the transport from that thread would interleave with the loop's
    own frames, so the frame must be handed to ``call_soon_threadsafe`` and
    written by the loop thread.
    """
    writes: list[str] = []
    loop_thread = threading.get_ident()
    writer_threads: list[int] = []

    def record(line: str) -> None:
        if '"ext_event"' in line:
            writer_threads.append(threading.get_ident())
        writes.append(line)

    async def spawn_emitter(ctx, params):
        def worker() -> None:
            ctx.emit_event("lingqi.worker", "progress", {"pct": 50})

        threading.Thread(target=worker, daemon=True).start()
        # Let the loop run so the thread-safe hand-off can be serviced.
        for _ in range(50):
            await asyncio.sleep(0.01)
            if writer_threads:
                break
        return {"spawned": True}

    spec = ZenAppSpec(
        id="threaded",
        name="Threaded",
        rpc_host_handlers={"lingqi.work": {"spawn": spawn_emitter}},
    )
    host = RpcHost(
        initial=None,
        options=RuntimeOptions(root=tmp_path, app=spec),
        read_line=lambda: None,
        write_line=record,
        stream_fn=_no_stream,
    )
    try:
        await host._handle_line(
            json.dumps({"type": "ext", "id": "t1", "ns": "lingqi.work", "op": "spawn"})
        )
        events = [json.loads(w) for w in writes if '"ext_event"' in w]
        assert events, f"no ext_event reached the wire (frames: {writes})"
        assert events[0]["event"]["data"] == {"pct": 50}
        # Delivered by the loop thread, not the worker that raised the event.
        assert writer_threads[0] == loop_thread
    finally:
        await host.close()
        project.reset_app_dirs()


async def test_slot_event_raised_from_a_background_thread_is_tagged_and_loop_written(
    tmp_path,
):
    """A background thread reaching a slot through ``get_slot_context``.

    The spec points background tasks at ``get_slot_context`` so they can push
    into a specific slot. Such a thread has no running loop, so the slot
    context it derives must keep the host's loop, and the frame must carry the
    slot's own project and session tags.
    """
    writes: list[str] = []
    loop_thread = threading.get_ident()
    writer_threads: list[int] = []
    failures: list[Exception] = []

    def record(line: str) -> None:
        if '"ext_event"' in line:
            writer_threads.append(threading.get_ident())
        writes.append(line)

    spec = ZenAppSpec(id="lingqi", name="Lingqi")
    host = RpcHost(
        initial=None,
        options=RuntimeOptions(root=tmp_path, app=spec),
        read_line=lambda: None,
        write_line=record,
        stream_fn=_no_stream,
    )
    book = tmp_path / "book"
    book.mkdir()
    try:
        await host._handle_line(
            json.dumps({"type": "project", "op": "open", "id": "p1", "root": str(book)})
        )
        host_ctx = _HostContext(spec, host)
        session_path = str(host.active.runtime.session.path)

        def background() -> None:
            try:
                slot_ctx = host_ctx.get_slot_context(session=session_path)
                slot_ctx.emit_event("lingqi.doc", "changed", {"doc": "ch1"})
            except Exception as exc:  # noqa: BLE001 - surfaced by the assertions below
                failures.append(exc)

        threading.Thread(target=background, daemon=True).start()
        for _ in range(50):
            await asyncio.sleep(0.01)
            if writer_threads or failures:
                break
        assert not failures, failures
        events = [json.loads(w) for w in writes if '"ext_event"' in w]
        assert len(events) == 1
        assert events[0]["project"] == str(book.resolve())
        assert events[0]["session"] == session_path
        assert events[0]["event"] == {
            "type": "ext_event",
            "ns": "lingqi.doc",
            "event": "changed",
            "data": {"doc": "ch1"},
        }
        assert writer_threads[0] == loop_thread
    finally:
        await host.close()
        project.reset_app_dirs()


async def test_unencodable_handler_result_still_answers_the_request(tmp_path):
    """A handler returning something json cannot encode must still get a frame.

    The result frame is encoded by the transport. Raising there would escape
    ``_handle_line`` after error handling had closed, so the request got NO
    frame (neither result nor error) and the client hung on that id forever.
    """
    writes: list[str] = []

    async def bad(ctx, params):
        payload = {"loop": None}
        payload["loop"] = payload  # circular: json.dumps raises ValueError
        return payload

    spec = ZenAppSpec(
        id="unencodable",
        name="Unencodable",
        rpc_host_handlers={"lingqi.bad": {"go": bad}},
    )
    host = RpcHost(
        initial=None,
        options=RuntimeOptions(root=tmp_path, app=spec),
        read_line=lambda: None,
        write_line=writes.append,
        stream_fn=_no_stream,
    )
    try:
        await host._handle_line(
            json.dumps({"type": "ext", "id": "u1", "ns": "lingqi.bad", "op": "go"})
        )
        frame = json.loads(writes[-1])
        assert frame["id"] == "u1"
        assert frame["code"] == "ext_failed"
        assert frame["message"] == "extension request failed"
        # The host is still serving: the bad answer was a frame, not a crash.
        await host._handle_line(json.dumps({"type": "hello", "id": "h2"}))
        assert json.loads(writes[-1])["id"] == "h2"
    finally:
        await host.close()
        project.reset_app_dirs()


async def test_handler_results_the_transport_can_stringify_are_returned(tmp_path):
    """The wire encodes with ``default=str``; every other op relies on it.

    The pre-encode check must use the transport's own settings, or a handler
    returning a ``Path`` or a ``datetime`` would be refused as ``ext_failed``.
    """

    async def pathish(ctx, params):
        return {"path": Path("/x/y"), "when": datetime(2026, 12, 7, 12, 0, 0)}

    spec = ZenAppSpec(
        id="pathish",
        name="Pathish",
        rpc_host_handlers={"lingqi.path": {"go": pathish}},
    )
    writes: list[str] = []
    host = RpcHost(
        initial=None,
        options=RuntimeOptions(root=tmp_path, app=spec),
        read_line=lambda: None,
        write_line=writes.append,
        stream_fn=_no_stream,
    )
    try:
        await host._handle_line(
            json.dumps({"type": "ext", "id": "k1", "ns": "lingqi.path", "op": "go"})
        )
        assert json.loads(writes[-1]) == {
            "type": "result",
            "id": "k1",
            "ok": True,
            "data": {"path": "/x/y", "when": "2026-12-07 12:00:00"},
        }
    finally:
        await host.close()
        project.reset_app_dirs()


async def test_standalone_server_answers_host_ops_too(tmp_path):
    """With no ``RpcHost`` above it a server is the whole host (spec 5.5.2).

    Its own slot handlers still win for their ``(ns, op)``; host-level ops are
    answered with the one slot standing in as the host; anything else stays
    ``ext_unknown_op``.
    """
    writes: list[str] = []
    seen = {}

    async def account_status(ctx, params):
        seen["ctx"] = ctx
        return {"root": str(ctx.active_root), "resident": list(ctx.resident_projects)}

    spec = ZenAppSpec(
        id="standalone",
        name="Standalone",
        rpc_host_handlers={"lingqi.account": {"status": account_status}},
        rpc_slot_handlers={"lingqi.doc": {"tree": lambda ctx, params: {"slot": True}}},
    )
    # The cheapest way to boot a real server that runs under this spec.
    host = RpcHost(
        initial=None,
        options=RuntimeOptions(root=tmp_path, app=spec),
        read_line=lambda: None,
        write_line=writes.append,
        stream_fn=_no_stream,
    )
    book = tmp_path / "book"
    book.mkdir()
    try:
        await host._handle_line(
            json.dumps({"type": "project", "op": "open", "id": "p1", "root": str(book)})
        )
        server = host.active.server

        # A host-only op, sent straight to the slot's own server.
        writes.clear()
        await server._handle_line(
            json.dumps({"type": "ext", "id": "s1", "ns": "lingqi.account", "op": "status"})
        )
        frame = json.loads(writes[-1])
        assert frame["ok"] is True
        assert frame["data"]["root"] == str(book.resolve())
        assert [item["root"] for item in frame["data"]["resident"]] == [
            str(book.resolve())
        ]
        ctx = seen["ctx"]
        assert ctx.get_slot_context() is not None
        assert ctx.get_slot_context(session="nope.jsonl") is None
        assert ctx.get_slot_context(project=str(tmp_path / "elsewhere")) is None

        writes.clear()
        await server._handle_line(
            json.dumps({"type": "ext", "id": "s2", "ns": "lingqi.doc", "op": "tree"})
        )
        assert json.loads(writes[-1])["data"] == {"slot": True}

        writes.clear()
        await server._handle_line(
            json.dumps({"type": "ext", "id": "s3", "ns": "lingqi.nope", "op": "go"})
        )
        assert json.loads(writes[-1])["code"] == "ext_unknown_op"
    finally:
        await host.close()
        project.reset_app_dirs()
