"""Host and Slot ``ext`` RPC namespace dispatch, provider sync, and lifecycle hooks."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from zenagent.app.app_spec import ExtRpcError, ExtSlotContext, ZenAppSpec
from zenagent.cli.rpc.errors import error_frame
from zenagent.providers.catalog import ProviderConfig

if TYPE_CHECKING:
    from zenagent.app.chat import ChatController
    from zenagent.app.runtime_types import RuntimeLike as Runtime

__all__ = [
    "dispatch_host_async_op",
    "dispatch_host_ext",
    "dispatch_server_ext",
    "hello_app_extra",
    "host_app_spec",
    "host_provider_overrides",
    "prepare_new_slot",
    "run_host_close",
    "run_host_start",
    "run_slot_close",
    "run_slot_start",
]

logger = logging.getLogger(__name__)

_HOST_PROVIDER_OVERRIDES: WeakKeyDictionary[Any, dict[str, ProviderConfig]] = (
    WeakKeyDictionary()
)


def host_app_spec(host: Any) -> ZenAppSpec | None:
    options = getattr(host, "_options", None)
    return getattr(options, "app", None)


def server_app_spec(server: Any) -> ZenAppSpec | None:
    runtime = getattr(server, "runtime", None)
    options = getattr(runtime, "_options", None)
    return getattr(options, "app", None)


def host_provider_overrides(host: Any) -> dict[str, ProviderConfig]:
    return dict(_HOST_PROVIDER_OVERRIDES.get(host, {}))


def _emit_loop_safe(send_fn, payload: dict[str, Any]) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None:
        send_fn(payload)
        return
    send_fn(payload)


def _upsert_into_runtime(runtime: Any, providers: Sequence[ProviderConfig]) -> None:
    catalog = getattr(runtime, "catalog", None)
    if not isinstance(catalog, dict):
        return
    for provider in providers:
        catalog[provider.id] = provider


class _SlotContext:
    def __init__(self, app: ZenAppSpec, server: Any) -> None:
        self.app = app
        self._server = server

    @property
    def runtime(self) -> Runtime:
        return self._server.runtime

    @property
    def chat(self) -> ChatController | None:
        return getattr(self._server, "chat", None)

    @property
    def root(self) -> Path:
        return Path(self._server.root)

    @property
    def cwd(self) -> Path:
        return Path(self._server.cwd)

    @property
    def session_path(self) -> Path:
        return Path(self._server.runtime.session.path)

    def upsert_providers(self, providers: Sequence[ProviderConfig]) -> None:
        _upsert_into_runtime(self._server.runtime, providers)

    def emit_event(
        self, ns: str, event: str, data: dict[str, Any] | None = None
    ) -> None:
        if getattr(self._server, "_closed", False):
            return
        _emit_loop_safe(
            self._server._send,
            {
                "type": "event",
                "event": {
                    "type": "ext_event",
                    "ns": ns,
                    "event": event,
                    "data": dict(data) if data is not None else {},
                },
            },
        )


class _HostContext:
    def __init__(self, app: ZenAppSpec, host: Any) -> None:
        self.app = app
        self._host = host

    @property
    def active_root(self) -> Path | None:
        active = self._host.slots.active
        if active is None:
            return None
        return Path(active.root)

    @property
    def resident_projects(self) -> tuple[dict[str, str], ...]:
        return tuple(dict(item) for item in self._host.resident)

    def emit_event(
        self, ns: str, event: str, data: dict[str, Any] | None = None
    ) -> None:
        if getattr(self._host, "_closed", False):
            return
        _emit_loop_safe(
            self._host._send,
            {
                "type": "event",
                "event": {
                    "type": "ext_event",
                    "ns": ns,
                    "event": event,
                    "data": dict(data) if data is not None else {},
                },
            },
        )

    def upsert_providers(self, providers: Sequence[ProviderConfig]) -> None:
        cache = _HOST_PROVIDER_OVERRIDES.setdefault(self._host, {})
        for provider in providers:
            cache[provider.id] = provider
        for slot in list(self._host.slots.values()):
            _upsert_into_runtime(slot.runtime, providers)

    def get_slot_context(
        self,
        project: str | Path | None = None,
        session: str | Path | None = None,
    ) -> ExtSlotContext | None:
        slot = None
        if session is not None:
            slot = self._host._session_holder(
                str(session), str(project) if project is not None else None
            )
        elif project is not None:
            from zenagent.project import find_project_root, project_key

            key = project_key(find_project_root(Path(project)))
            slot = self._host.slots.active_for(key)
        else:
            slot = self._host.slots.active
        if slot is None:
            return None
        return _SlotContext(self.app, slot.server)


def _parse_ext_request(
    request: dict[str, Any], request_id: Any
) -> tuple[str, str, dict[str, Any]] | dict[str, Any]:
    ns = request.get("ns")
    op = request.get("op")
    if not isinstance(ns, str) or not ns.strip() or not isinstance(op, str) or not op.strip():
        return error_frame(
            request_id,
            "ext request requires non-empty string 'ns' and 'op'",
            "ext_invalid_request",
        )
    params = request.get("params")
    if params is None:
        params = {}
    elif not isinstance(params, dict):
        return error_frame(
            request_id,
            "ext request 'params' must be an object",
            "ext_invalid_request",
        )
    return ns.strip(), op.strip(), params


async def _invoke_handler(
    send_fn,
    handler,
    ctx: Any,
    params: dict[str, Any],
    request_id: Any,
    *,
    ns: str,
    op: str,
) -> None:
    try:
        raw = handler(ctx, params)
        result = await raw if inspect.isawaitable(raw) else raw
    except ExtRpcError as exc:
        err_params: dict[str, object] | None = (
            dict(exc.params) if exc.params is not None else None
        )
        send_fn(error_frame(request_id, exc.message, exc.code, err_params))
        return
    except Exception:
        logger.exception("ext handler failed: ns=%s op=%s", ns, op)
        send_fn(error_frame(request_id, "extension request failed", "ext_failed"))
        return
    if result is None:
        data: dict[str, Any] = {}
    elif isinstance(result, dict):
        data = result
    else:
        data = {"value": result}
    send_fn({"type": "result", "id": request_id, "ok": True, "data": data})


async def dispatch_host_ext(host: Any, request: dict[str, Any], request_id: Any) -> bool:
    parsed = _parse_ext_request(request, request_id)
    if isinstance(parsed, dict):
        host._send(parsed)
        return True
    ns, op, params = parsed
    app = host_app_spec(host)
    if app is None:
        host._send(
            error_frame(
                request_id,
                f"unknown ext op: {ns}.{op}",
                "ext_unknown_op",
                {"ns": ns, "op": op},
            )
        )
        return True
    host_handler = app.rpc_host_handlers.get(ns, {}).get(op)
    if host_handler is not None:
        await _invoke_handler(
            host._send,
            host_handler,
            _HostContext(app, host),
            params,
            request_id,
            ns=ns,
            op=op,
        )
        return True
    slot_handler = app.rpc_slot_handlers.get(ns, {}).get(op)
    if slot_handler is not None:
        session_tag = request.get("session")
        if isinstance(session_tag, str) and session_tag.strip():
            holder = host._session_holder(
                session_tag.strip(), host._project_tag(request)
            )
            if holder is None:
                host._send(
                    error_frame(
                        request_id, "no resident slot for session", "session_invalid"
                    )
                )
                return True
        slot = host._slot_for(request)
        if slot is None:
            host._send(
                error_frame(request_id, "no project: open one first", "no_project")
            )
            return True
        await _invoke_handler(
            slot.server._send,
            slot_handler,
            _SlotContext(app, slot.server),
            params,
            request_id,
            ns=ns,
            op=op,
        )
        return True
    host._send(
        error_frame(
            request_id,
            f"unknown ext op: {ns}.{op}",
            "ext_unknown_op",
            {"ns": ns, "op": op},
        )
    )
    return True


async def dispatch_server_ext(
    server: Any, request: dict[str, Any], request_id: Any
) -> bool:
    parsed = _parse_ext_request(request, request_id)
    if isinstance(parsed, dict):
        server._send(parsed)
        return True
    ns, op, params = parsed
    app = server_app_spec(server)
    if app is not None:
        slot_handler = app.rpc_slot_handlers.get(ns, {}).get(op)
        if slot_handler is not None:
            await _invoke_handler(
                server._send,
                slot_handler,
                _SlotContext(app, server),
                params,
                request_id,
                ns=ns,
                op=op,
            )
            return True
    server._send(
        error_frame(
            request_id,
            f"unknown ext op: {ns}.{op}",
            "ext_unknown_op",
            {"ns": ns, "op": op},
        )
    )
    return True


async def run_host_start(host: Any) -> None:
    app = host_app_spec(host)
    if app is None or app.on_host_start is None:
        return
    res = app.on_host_start(_HostContext(app, host))
    if inspect.isawaitable(res):
        await res


async def run_host_close(host: Any) -> None:
    app = host_app_spec(host)
    if app is None or app.on_host_close is None:
        return
    try:
        res = app.on_host_close(_HostContext(app, host))
        if inspect.isawaitable(res):
            await res
    except Exception:
        logger.exception("on_host_close failed")


async def run_slot_start(slot: Any) -> None:
    app = server_app_spec(slot.server)
    if app is None or app.on_slot_start is None:
        return
    res = app.on_slot_start(_SlotContext(app, slot.server))
    if inspect.isawaitable(res):
        await res


async def run_slot_close(slot: Any) -> None:
    app = server_app_spec(slot.server)
    if app is None or app.on_slot_close is None:
        return
    try:
        res = app.on_slot_close(_SlotContext(app, slot.server))
        if inspect.isawaitable(res):
            await res
    except Exception:
        logger.exception("on_slot_close failed")


def hello_app_extra(holder: Any) -> dict[str, str]:
    app = host_app_spec(holder) or server_app_spec(holder)
    return {"app": app.id} if app is not None else {}


async def dispatch_host_async_op(
    host: Any, kind: str, request: dict[str, Any], request_id: Any
) -> bool:
    if kind == "runs":
        await host._runs_op(request, request_id)
        return True
    if kind == "automations":
        await host._automations_op(request, request_id)
        return True
    return await dispatch_host_ext(host, request, request_id)


async def prepare_new_slot(host: Any, slot: Any) -> None:
    del host
    try:
        await run_slot_start(slot)
    except Exception:
        await slot.close()
        raise
