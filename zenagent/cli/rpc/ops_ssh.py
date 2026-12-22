"""SSH host management wire handlers (mixin of RpcServer)."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from zenagent.ssh.config_parser import (
    default_ssh_config_path,
    import_ssh_config_hosts,
    missing_ssh_config_aliases,
    scan_ssh_config,
)
from zenagent.ssh.runner import close_control_master, ssh_binary, test_ssh_host
from zenagent.ssh.store import (
    SshHost,
    get_ssh_host,
    load_ssh_store,
    remove_ssh_host,
    set_ssh_host_enabled,
    upsert_ssh_host,
)

__all__ = ["dispatch_ssh_op"]


def _host_rows() -> tuple[list[dict[str, Any]], str | None]:
    snap = load_ssh_store()
    missing = missing_ssh_config_aliases(snap.hosts)
    scanned = {c.alias: c for c in scan_ssh_config()}
    rows: list[dict[str, Any]] = []
    for host in snap.hosts:
        cfg = (
            scanned.get(host.ssh_alias)
            if host.source == "ssh_config" and host.ssh_alias
            else None
        )
        rows.append(
            {
                **asdict(host),
                "resolved_hostname": host.hostname or (cfg.hostname if cfg else None),
                "resolved_user": host.user or (cfg.user if cfg else None),
                "resolved_port": host.port
                if host.port is not None
                else (cfg.port if cfg else None),
                "resolved_identity_file": host.identity_file
                or (cfg.identity_file if cfg else None),
                "resolved_proxy_jump": host.proxy_jump
                or (cfg.proxy_jump if cfg else None),
                "config_missing": host.id in missing,
            }
        )
    return rows, snap.problem


def _host_from_payload(raw: Any) -> SshHost:
    if not isinstance(raw, dict):
        raise TypeError("host must be an object")
    source = raw.get("source", "manual")
    if source not in ("ssh_config", "manual"):
        raise ValueError(f"invalid source: {source!r}")
    permission = raw.get("permission", "ask")
    if permission not in ("ask", "auto"):
        raise ValueError(f"invalid permission: {permission!r}")
    strict = raw.get("strict_host_key", "accept-new")
    if strict not in ("accept-new", "yes"):
        raise ValueError(f"invalid strict_host_key: {strict!r}")
    port_raw = raw.get("port")
    port = int(port_raw) if port_raw not in (None, "") else None
    timeout_raw = raw.get("connect_timeout_s", 10)
    timeout = int(timeout_raw) if timeout_raw not in (None, "") else 10
    return SshHost(
        id=str(raw.get("id") or ""),
        kind="ssh",
        label=str(raw.get("label") or ""),
        source=source,
        ssh_alias=raw.get("ssh_alias") or None,
        hostname=raw.get("hostname") or None,
        user=raw.get("user") or None,
        port=port,
        identity_file=raw.get("identity_file") or None,
        proxy_jump=raw.get("proxy_jump") or None,
        description=str(raw.get("description") or ""),
        default_cwd=raw.get("default_cwd") or None,
        enabled=bool(raw.get("enabled", False)),
        permission=permission,
        strict_host_key=strict,
        connect_timeout_s=timeout,
    )


def _ssh_list_payload(request_id: Any, **extra: Any) -> dict[str, Any]:
    hosts, problem = _host_rows()
    return {
        "type": "result",
        "id": request_id,
        "ok": True,
        "hosts": hosts,
        "ssh_config_path": str(default_ssh_config_path()),
        "ssh_available": ssh_binary() is not None,
        "problem": problem,
        **extra,
    }


def _refresh_runtime_ssh(server: Any) -> None:
    runtime = getattr(server, "runtime", None)
    if runtime is None:
        return
    hook = getattr(runtime, "refresh_ssh_hosts", None)
    if callable(hook):
        hook()
        return
    from zenagent.app.runtime.skills_recompose import refresh_ssh_hosts

    if hasattr(runtime, "limits"):
        refresh_ssh_hosts(runtime)


async def dispatch_ssh_op(
    server: Any, request: dict[str, Any], request_id: Any
) -> None:
    """Dispatch one ``ssh`` RPC request on ``server``."""
    op = request.get("op")
    if op == "list":
        server._send(_ssh_list_payload(request_id))
        return
    if op == "scan":
        candidates = [asdict(c) for c in scan_ssh_config()]
        server._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "candidates": candidates,
                "ssh_config_path": str(default_ssh_config_path()),
            }
        )
        return
    if op == "import":
        aliases_raw = request.get("aliases")
        aliases = (
            [str(a) for a in aliases_raw] if isinstance(aliases_raw, list) else None
        )
        enable = bool(request.get("enable", False))
        try:
            res = import_ssh_config_hosts(aliases=aliases, enable=enable)
        except (OSError, ValueError) as exc:
            server._send({"type": "error", "id": request_id, "message": str(exc)})
            return
        _refresh_runtime_ssh(server)
        server._send(
            _ssh_list_payload(
                request_id, added=list(res.added), skipped=list(res.skipped)
            )
        )
        return
    if op == "save":
        try:
            host = _host_from_payload(request.get("host"))
            upsert_ssh_host(host)
        except (ValueError, TypeError) as exc:
            server._send({"type": "error", "id": request_id, "message": str(exc)})
            return
        _refresh_runtime_ssh(server)
        server._send(_ssh_list_payload(request_id))
        return
    if op == "toggle":
        host_id = str(request.get("host_id") or "").strip()
        enabled = bool(request.get("enabled", False))
        try:
            host = set_ssh_host_enabled(host_id, enabled)
        except (KeyError, ValueError) as exc:
            server._send({"type": "error", "id": request_id, "message": str(exc)})
            return
        if not enabled:
            await close_control_master(host)
        _refresh_runtime_ssh(server)
        server._send(_ssh_list_payload(request_id))
        return
    if op == "remove":
        host_id = str(request.get("host_id") or "").strip()
        existing = get_ssh_host(host_id)
        if existing is not None:
            await close_control_master(existing)
            remove_ssh_host(host_id)
        _refresh_runtime_ssh(server)
        server._send(_ssh_list_payload(request_id))
        return
    if op == "test":
        host_id = str(request.get("host_id") or "").strip()
        existing = get_ssh_host(host_id)
        if existing is None:
            server._send(
                {
                    "type": "error",
                    "id": request_id,
                    "message": f"unknown SSH host: {host_id}",
                }
            )
            return
        test_res = await test_ssh_host(existing)
        server._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                "connected": test_res.ok,
                "latency_ms": test_res.latency_ms,
                "message": test_res.message,
                "error_kind": test_res.error_kind,
            }
        )
        return
    server._send(
        {"type": "error", "id": request_id, "message": f"unknown ssh op: {op}"}
    )
