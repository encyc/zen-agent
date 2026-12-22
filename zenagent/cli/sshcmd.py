"""``zen ssh``: manage SSH hosts used by ``ssh_exec`` and ``ssh_transfer``."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import asdict, replace
from pathlib import Path

from zenagent.ssh.config_parser import (
    default_ssh_config_path,
    import_ssh_config_hosts,
    missing_ssh_config_aliases,
)
from zenagent.ssh.runner import close_control_master, test_ssh_host
from zenagent.ssh.store import (
    SshHost,
    get_ssh_host,
    load_ssh_store,
    remove_ssh_host,
    set_ssh_host_enabled,
    upsert_ssh_host,
)


def _host_target_summary(host: SshHost) -> str:
    if host.source == "ssh_config" and host.ssh_alias:
        return host.ssh_alias
    target = host.hostname or host.id
    if host.user:
        target = f"{host.user}@{target}"
    if host.port is not None:
        target = f"{target}:{host.port}"
    return target


def _cmd_list(args: argparse.Namespace) -> int:
    snap = load_ssh_store()
    missing = missing_ssh_config_aliases(snap.hosts)
    if args.json:
        payload = {
            "hosts": [
                {**asdict(h), "config_missing": h.id in missing} for h in snap.hosts
            ],
            "ssh_config_path": str(default_ssh_config_path()),
            "problem": snap.problem,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if snap.problem:
        print(f"warning: {snap.problem}", file=sys.stderr)
    if not snap.hosts:
        print("No SSH hosts configured. Run: zen ssh import")
        return 0
    for host in snap.hosts:
        state = "on" if host.enabled else "off"
        missing_mark = " [missing in ssh_config]" if host.id in missing else ""
        desc = f"  — {host.description}" if host.description else ""
        cwd = f" (cwd: {host.default_cwd})" if host.default_cwd else ""
        print(
            f"{host.id:<20} {state:<3} {host.permission:<4} "
            f"{host.source:<10} {_host_target_summary(host)}{missing_mark}{cwd}{desc}"
        )
    return 0


def _cmd_import(args: argparse.Namespace) -> int:
    cfg = Path(args.config).expanduser() if args.config else None
    try:
        res = import_ssh_config_hosts(cfg, enable=bool(args.enable))
    except (OSError, ValueError) as exc:
        print(f"zen ssh import: {exc}", file=sys.stderr)
        return 1
    if res.added:
        print(f"Imported ({len(res.added)}): {', '.join(res.added)}")
    else:
        print("No new SSH hosts found to import.")
    if res.skipped:
        print(f"Skipped existing ({len(res.skipped)}): {', '.join(res.skipped)}")
    return 0


def _cmd_add(args: argparse.Namespace) -> int:
    host = SshHost(
        id=args.id,
        label=args.label or args.id,
        source="manual",
        hostname=args.host,
        user=args.user,
        port=args.port,
        identity_file=args.identity,
        proxy_jump=args.proxy_jump,
        description=args.desc or "",
        default_cwd=args.cwd,
        enabled=bool(args.enable),
        permission=args.permission,
    )
    try:
        saved = upsert_ssh_host(host)
    except ValueError as exc:
        print(f"zen ssh add: {exc}", file=sys.stderr)
        return 2
    state = "enabled" if saved.enabled else "disabled"
    print(f"Added SSH host {saved.id} ({state}, permission={saved.permission})")
    return 0


def _cmd_edit(args: argparse.Namespace) -> int:
    existing = get_ssh_host(args.id)
    if existing is None:
        print(f"zen ssh edit: unknown host {args.id!r}", file=sys.stderr)
        return 1
    updates: dict[str, object] = {}
    if args.label is not None:
        updates["label"] = args.label
    if args.desc is not None:
        updates["description"] = args.desc
    if args.cwd is not None:
        updates["default_cwd"] = args.cwd or None
    if args.permission is not None:
        updates["permission"] = args.permission
    if args.host is not None:
        updates["hostname"] = args.host or None
    if args.user is not None:
        updates["user"] = args.user or None
    if args.port is not None:
        updates["port"] = args.port
    if args.identity is not None:
        updates["identity_file"] = args.identity or None
    if args.proxy_jump is not None:
        updates["proxy_jump"] = args.proxy_jump or None
    try:
        saved = upsert_ssh_host(replace(existing, **updates))  # type: ignore[arg-type]
    except ValueError as exc:
        print(f"zen ssh edit: {exc}", file=sys.stderr)
        return 2
    print(f"Updated SSH host {saved.id}")
    return 0


def _cmd_toggle(host_id: str, enabled: bool) -> int:
    try:
        host = set_ssh_host_enabled(host_id, enabled)
    except (KeyError, ValueError) as exc:
        print(f"zen ssh: {exc}", file=sys.stderr)
        return 1
    if not enabled:
        asyncio.run(close_control_master(host))
    print(f"{host.id}: {'enabled' if enabled else 'disabled'}")
    return 0


def _cmd_remove(args: argparse.Namespace) -> int:
    existing = get_ssh_host(args.id)
    if existing is None:
        print(f"zen ssh remove: unknown host {args.id!r}", file=sys.stderr)
        return 1
    asyncio.run(close_control_master(existing))
    remove_ssh_host(args.id)
    print(f"Removed SSH host {args.id}")
    return 0


def _cmd_test(args: argparse.Namespace) -> int:
    host = get_ssh_host(args.id)
    if host is None:
        print(f"zen ssh test: unknown host {args.id!r}", file=sys.stderr)
        return 1
    res = asyncio.run(test_ssh_host(host))
    if res.ok:
        print(f"{host.id}: ok ({res.latency_ms}ms)")
        return 0
    kind = f"[{res.error_kind}] " if res.error_kind else ""
    print(f"{host.id}: failed {kind}{res.message}", file=sys.stderr)
    return 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="zen ssh", description="Manage SSH hosts")
    sub = parser.add_subparsers(dest="command")

    p_list = sub.add_parser("list", help="List managed SSH hosts")
    p_list.add_argument("--json", action="store_true", help="Output JSON")

    p_import = sub.add_parser("import", help="Import hosts from ~/.ssh/config")
    p_import.add_argument("--config", default=None, help="Path to SSH config file")
    p_import.add_argument(
        "--enable", action="store_true", help="Enable newly imported hosts"
    )

    p_add = sub.add_parser("add", help="Add a manual SSH host")
    p_add.add_argument("id", help="Unique host id")
    p_add.add_argument("--host", required=True, help="Hostname or IP")
    p_add.add_argument("--user", default=None, help="SSH user")
    p_add.add_argument("--port", type=int, default=None, help="SSH port")
    p_add.add_argument("--identity", default=None, help="IdentityFile path")
    p_add.add_argument("--proxy-jump", default=None, help="ProxyJump host")
    p_add.add_argument("--cwd", default=None, help="Default remote working directory")
    p_add.add_argument("--desc", default="", help="Purpose description")
    p_add.add_argument("--label", default="", help="Display label")
    p_add.add_argument(
        "--permission",
        choices=("ask", "auto"),
        default="ask",
        help="Host permission policy",
    )
    p_add.add_argument("--enable", action="store_true", help="Enable immediately")

    p_edit = sub.add_parser("edit", help="Edit a managed SSH host")
    p_edit.add_argument("id", help="Host id")
    p_edit.add_argument("--label", default=None)
    p_edit.add_argument("--desc", default=None)
    p_edit.add_argument("--cwd", default=None)
    p_edit.add_argument("--permission", choices=("ask", "auto"), default=None)
    p_edit.add_argument("--host", default=None)
    p_edit.add_argument("--user", default=None)
    p_edit.add_argument("--port", type=int, default=None)
    p_edit.add_argument("--identity", default=None)
    p_edit.add_argument("--proxy-jump", default=None)

    p_enable = sub.add_parser("enable", help="Enable a managed SSH host")
    p_enable.add_argument("id", help="Host id")

    p_disable = sub.add_parser("disable", help="Disable a managed SSH host")
    p_disable.add_argument("id", help="Host id")

    p_remove = sub.add_parser("remove", help="Remove a managed SSH host")
    p_remove.add_argument("id", help="Host id")

    p_test = sub.add_parser("test", help="Test connectivity to a managed SSH host")
    p_test.add_argument("id", help="Host id")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        return _cmd_list(argparse.Namespace(json=False))
    if args.command == "list":
        return _cmd_list(args)
    if args.command == "import":
        return _cmd_import(args)
    if args.command == "add":
        return _cmd_add(args)
    if args.command == "edit":
        return _cmd_edit(args)
    if args.command == "enable":
        return _cmd_toggle(args.id, True)
    if args.command == "disable":
        return _cmd_toggle(args.id, False)
    if args.command == "remove":
        return _cmd_remove(args)
    if args.command == "test":
        return _cmd_test(args)
    parser.error(f"unknown command: {args.command}")
    return 2
