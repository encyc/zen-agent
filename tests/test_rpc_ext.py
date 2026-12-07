import json

from zenagent import project
from zenagent.app.app_spec import ExtRpcError, ZenAppSpec
from zenagent.app.runtime import RuntimeOptions
from zenagent.cli.rpc.host import RpcHost
from zenagent.providers.catalog import Model, ProviderConfig
from zenagent.providers.compat import CompatFlags
from zenagent.types import Cost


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
        from zenagent.cli.rpc.ops_ext import _HostContext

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
