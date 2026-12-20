"""``zen bot``: Local Bot Gateway CLI (init, up, status, logs, approve, test).

Implements design spec §11.3 with zero top-level optional dependency imports.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import re
import signal
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from zenagent.bot.approvals import (
    DEFAULT_CONTROL_SOCKET,
    ApprovalService,
    LocalControlPlane,
    LocalControlPlaneClient,
)
from zenagent.bot.channels.base import ChannelAdapterError, create_channel_adapter
from zenagent.bot.channels.web import MockChannelAdapter
from zenagent.bot.gateway import DEFAULT_DATA_DIR, BotGateway, BotSlot, TurnContext
from zenagent.bot.secrets import JsonSecretsFileBackend, SecretResolver
from zenagent.bot.spec import (
    API_VERSION,
    SPEC_KIND,
    ApprovalSpec,
    BotCapabilitiesSpec,
    BotMetadata,
    BotRuntimeSpec,
    BotSpec,
    BotSpecError,
    BotSpecWatcher,
    ChannelBindingSpec,
    ChannelRoutingSpec,
    InteractionSpec,
    StreamingSpec,
    load_bot_spec,
    load_bot_specs_from_dir,
    resolve_default_bots_dir,
)
from zenagent.bot.store import BotStore, TicketDecision
from zenagent.bot.triggers import TriggerScheduler
from zenagent.events import AgentEvent, AssistantEvent
from zenagent.types import AssistantMessage, Usage

__all__ = ["assemble_gateway", "build_parser", "main", "render_bot_template", "run_mock_test"]

DEFAULT_BOTS_DIR = Path(".zenagent/bots")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_CLI_DECISION_MAP: dict[str, TicketDecision] = {
    "allow": "approved",
    "always": "approved_session",
    "deny": "denied",
}
_CHANNEL_CREDS: dict[str, tuple[str, str, str]] = {
    "feishu": (
        "websocket",
        "env:FEISHU_BOT_CREDENTIALS",
        'export FEISHU_BOT_CREDENTIALS=\'{"app_id":"cli_xxx","app_secret":"sec_xxx"}\'',
    ),
    "dingtalk": (
        "stream",
        "env:DINGTALK_BOT_CREDENTIALS",
        'export DINGTALK_BOT_CREDENTIALS=\'{"client_id":"ding_xxx","client_secret":"sec_xxx"}\'',
    ),
    "mock": (
        "memory",
        "",
        "# mock channel needs no external credentials",
    ),
}


# ------------------------------------------------------------------ templates


def _template_dict(bot_id: str, name: str, channel: str) -> dict[str, Any]:
    transport, creds_ref, _ = _CHANNEL_CREDS[channel]
    channel_entry: dict[str, Any] = {
        "id": f"{channel}-main",
        "type": channel,
        "transport": transport,
        "routing": {
            "dm_policy": "allowlist",
            "group_policy": "mention_only",
            "session_scope": "thread",
        },
    }
    if creds_ref:
        channel_entry["credentials_ref"] = creds_ref
    return {
        "apiVersion": API_VERSION,
        "kind": SPEC_KIND,
        "metadata": {
            "id": bot_id,
            "name": name,
            "tenant_id": "default",
            "project_id": "default",
            "version": "0.1.0",
        },
        "runtime": {
            "model": None,
            "system_prompt": f"你是 {name}，请简洁、准确地协助团队成员。",
            "coding_scaffolding": False,
            "max_turns": 16,
            "turn_timeout_sec": 180,
        },
        "capabilities": {
            "profile_kind": "bot",
            "read_only": True,
            "tools_deny": [],
            "skills": {"enabled": False},
            "mcp": {"enabled": False},
            "plugins": False,
            "context_files": True,
        },
        "workspace": {
            "mode": "per_project",
            "sandbox": {"enabled": True, "allow_network": False},
        },
        "channels": [channel_entry],
        "interaction": {
            "streaming": {"mode": "card_patch", "throttle_ms": 500, "min_delta_chars": 24},
            "concurrency": {"per_session": "queue", "max_queue_depth": 5},
            "approval": {
                "mode": "ask",
                "timeout_sec": 600,
                "approver_roles": ["admin", "oncall"],
                "approver_users": [],
            },
        },
        "governance": {
            "acl": {"allowed_users": [], "allowed_chats": []},
            "rate_limit": {"per_user_rpm": 15, "per_chat_rpm": 40},
            "budget": {"max_tokens_per_run": 64000, "max_daily_usd": 20.0},
            "delegation": {"max_hops": 3},
        },
    }


def render_bot_template(bot_id: str, name: str, channel: str, *, as_json: bool = False) -> str:
    """Render a zero-plaintext-secret ``zenbot/v1`` BotSpec template (YAML or JSON)."""
    if as_json:
        return json.dumps(_template_dict(bot_id, name, channel), ensure_ascii=False, indent=2) + "\n"
    transport, creds_ref, creds_hint = _CHANNEL_CREDS[channel]
    creds_line = f'    credentials_ref: "{creds_ref}"\n' if creds_ref else ""
    safe_name = name.replace('"', '\\"')
    return (
        f"# Generated by `zen bot init` — never store plaintext secrets in this file.\n"
        f"# Credentials setup:\n"
        f"#   {creds_hint}\n"
        f"apiVersion: {API_VERSION}\n"
        f"kind: {SPEC_KIND}\n"
        f"metadata:\n"
        f"  id: {bot_id}\n"
        f'  name: "{safe_name}"\n'
        f"  tenant_id: default\n"
        f"  project_id: default\n"
        f'  version: "0.1.0"\n'
        f"runtime:\n"
        f"  model: null\n"
        f'  system_prompt: "你是 {safe_name}，请简洁、准确地协助团队成员。"\n'
        f"  coding_scaffolding: false\n"
        f"  max_turns: 16\n"
        f"  turn_timeout_sec: 180\n"
        f"capabilities:\n"
        f"  profile_kind: bot\n"
        f"  read_only: true\n"
        f"  tools_deny: []\n"
        f"  skills:\n"
        f"    enabled: false\n"
        f"  mcp:\n"
        f"    enabled: false\n"
        f"  plugins: false\n"
        f"  context_files: true\n"
        f"workspace:\n"
        f"  mode: per_project\n"
        f"  sandbox:\n"
        f"    enabled: true\n"
        f"    allow_network: false\n"
        f"channels:\n"
        f"  - id: {channel}-main\n"
        f"    type: {channel}\n"
        f"    transport: {transport}\n"
        f"{creds_line}"
        f"    routing:\n"
        f"      dm_policy: allowlist\n"
        f"      group_policy: mention_only\n"
        f"      session_scope: thread\n"
        f"interaction:\n"
        f"  streaming:\n"
        f"    mode: card_patch\n"
        f"    throttle_ms: 500\n"
        f"    min_delta_chars: 24\n"
        f"  concurrency:\n"
        f"    per_session: queue\n"
        f"    max_queue_depth: 5\n"
        f"  approval:\n"
        f"    mode: ask\n"
        f"    timeout_sec: 600\n"
        f"    approver_roles:\n"
        f"      - admin\n"
        f"      - oncall\n"
        f"    approver_users: []\n"
        f"governance:\n"
        f"  acl:\n"
        f"    allowed_users: []\n"
        f"    allowed_chats: []\n"
        f"  rate_limit:\n"
        f"    per_user_rpm: 15\n"
        f"    per_chat_rpm: 40\n"
        f"  budget:\n"
        f"    max_tokens_per_run: 64000\n"
        f"    max_daily_usd: 20.0\n"
        f"  delegation:\n"
        f"    max_hops: 3\n"
    )


# --------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zen bot",
        description="Local Bot Gateway: init, run, inspect, approve, and test bots.",
    )
    sub = parser.add_subparsers(dest="action", required=True)

    p_init = sub.add_parser("init", help="generate a zenbot/v1 bot.yaml template")
    p_init.add_argument("--id", default="my-bot", dest="bot_id", help="bot identifier")
    p_init.add_argument("--name", default=None, help="human-readable bot name")
    p_init.add_argument(
        "--channel",
        choices=("feishu", "dingtalk", "mock"),
        default="feishu",
        help="channel adapter template (default: feishu)",
    )
    p_init.add_argument("--output", type=Path, default=None, help="output file path")
    p_init.add_argument("--force", action="store_true", help="overwrite existing file")

    p_up = sub.add_parser("up", help="start the Local Bot Gateway")
    p_up.add_argument("--bot", default=None, dest="bot_id", help="run only this bot id")
    p_up.add_argument("--config", type=Path, default=None, help="BotSpec file or directory")
    p_up.add_argument("--watch", action="store_true", help="hot-reload BotSpec files")
    p_up.add_argument("--data-dir", type=Path, default=None, help="gateway data directory")
    p_up.add_argument("--socket", type=Path, default=None, help="control plane Unix socket")
    p_up.add_argument(
        "--no-triggers",
        action="store_true",
        dest="no_triggers",
        help="do not start the cron TriggerScheduler",
    )

    p_triggers = sub.add_parser("triggers", help="list or manually run bot triggers")
    triggers_sub = p_triggers.add_subparsers(dest="triggers_action", required=True)
    p_tr_list = triggers_sub.add_parser("list", help="list configured triggers and last state")
    p_tr_list.add_argument("--config", type=Path, default=None, help="BotSpec file or directory")
    p_tr_list.add_argument("--bot", default=None, dest="bot_id", help="filter by bot id")
    p_tr_list.add_argument("--data-dir", type=Path, default=None, help="gateway data directory")
    p_tr_list.add_argument("--json", action="store_true", dest="json_output", help="emit JSON")

    p_tr_run = triggers_sub.add_parser("run", help="fire one trigger immediately (operator check)")
    p_tr_run.add_argument("trigger_id", help="trigger id from `zen bot triggers list`")
    p_tr_run.add_argument("--config", type=Path, default=None, help="BotSpec file or directory")
    p_tr_run.add_argument("--bot", default=None, dest="bot_id", help="BotSpec filter")
    p_tr_run.add_argument("--data-dir", type=Path, default=None, help="gateway data directory")
    p_tr_run.add_argument("--socket", type=Path, default=None, help="control plane Unix socket")
    p_tr_run.add_argument("--json", action="store_true", dest="json_output", help="emit JSON")

    p_status = sub.add_parser("status", help="show gateway health, slots, and pending approvals")
    p_status.add_argument("--socket", type=Path, default=None, help="control plane Unix socket")
    p_status.add_argument("--json", action="store_true", dest="json_output", help="emit JSON")

    p_logs = sub.add_parser("logs", help="query gateway audit logs (control plane or SQLite)")
    p_logs.add_argument("--trace", default=None, dest="trace_id", help="filter by trace_id")
    p_logs.add_argument("--bot", default=None, dest="bot_id", help="filter by bot_id")
    p_logs.add_argument("--limit", type=int, default=50, help="max entries (default: 50)")
    p_logs.add_argument("--socket", type=Path, default=None, help="control plane Unix socket")
    p_logs.add_argument("--db", type=Path, default=None, help="SQLite fallback database path")
    p_logs.add_argument("--json", action="store_true", dest="json_output", help="emit JSON")

    p_approve = sub.add_parser("approve", help="resolve a pending approval ticket via control plane")
    p_approve.add_argument("ticket_id", help="approval ticket id")
    p_approve.add_argument(
        "--decision",
        choices=("allow", "always", "deny"),
        default="allow",
        help="approval decision (default: allow)",
    )
    p_approve.add_argument("--actor", default="local-cli", help="approver actor id")
    p_approve.add_argument("--socket", type=Path, default=None, help="control plane Unix socket")
    p_approve.add_argument("--json", action="store_true", dest="json_output", help="emit JSON")

    p_test = sub.add_parser("test", help="run an offline end-to-end mock gateway drill")
    p_test.add_argument(
        "--channel",
        choices=("mock",),
        default="mock",
        help="channel to drill (default: mock)",
    )
    p_test.add_argument("--config", type=Path, default=None, help="optional BotSpec file")
    p_test.add_argument(
        "--simulate-429",
        type=int,
        default=0,
        dest="simulate_429",
        help="simulate N consecutive 429 rate-limit receipts",
    )
    p_test.add_argument(
        "--with-approval",
        action="store_true",
        help="exercise high-risk tool approval (non-admin reject + admin approve)",
    )
    p_test.add_argument("--json", action="store_true", dest="json_output", help="emit JSON")

    return parser


# --------------------------------------------------------------- init command


def _cmd_init(args: argparse.Namespace) -> int:
    bot_id: str = args.bot_id
    if not _ID_RE.match(bot_id):
        print(
            f"zen bot init: invalid --id {bot_id!r} (must match {_ID_RE.pattern})",
            file=sys.stderr,
        )
        return 2
    name: str = args.name or bot_id
    output: Path = args.output if args.output is not None else DEFAULT_BOTS_DIR / f"{bot_id}.yaml"
    if output.exists() and not args.force:
        print(
            f"zen bot init: {output} already exists (pass --force to overwrite)",
            file=sys.stderr,
        )
        return 1
    as_json = output.suffix.lower() == ".json"
    content = render_bot_template(bot_id, name, args.channel, as_json=as_json)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(content, encoding="utf-8")
    _, creds_ref, creds_hint = _CHANNEL_CREDS[args.channel]
    print(f"created BotSpec template: {output}")
    if creds_ref:
        print(f"credentials ({creds_ref}):")
        print(f"  {creds_hint}")
    print(f"next: zen bot up --config {output}")
    return 0


# ----------------------------------------------------------------- up command


def _load_specs_for_up(config: Path | None, bot_id: str | None) -> tuple[list[BotSpec], Path]:
    target = config if config is not None else resolve_default_bots_dir()
    if target.is_file():
        specs = [load_bot_spec(target)]
    elif target.is_dir():
        specs = load_bot_specs_from_dir(target)
    else:
        raise BotSpecError(f"BotSpec path not found: {target}")
    if bot_id is not None:
        specs = [s for s in specs if s.metadata.id == bot_id]
        if not specs:
            raise BotSpecError(f"no BotSpec with id {bot_id!r} found under {target}")
    if not specs:
        raise BotSpecError(f"no BotSpec files found under {target} (run `zen bot init` first)")
    return specs, target


def assemble_gateway(
    specs: Sequence[BotSpec],
    *,
    data_dir: Path | str | None = None,
    socket_path: Path | str | None = None,
    watch_target: Path | None = None,
    secret_resolver: SecretResolver | None = None,
) -> tuple[BotGateway, BotStore, LocalControlPlane]:
    """Assemble ``BotStore``, ``ApprovalService``, ``LocalControlPlane``, adapters, and ``BotGateway``."""
    resolved_dir = Path(data_dir or DEFAULT_DATA_DIR).expanduser()
    resolved_dir.mkdir(parents=True, exist_ok=True)
    resolved_socket = (
        Path(socket_path).expanduser()
        if socket_path is not None
        else (resolved_dir / "control.sock" if data_dir is not None else DEFAULT_CONTROL_SOCKET.expanduser())
    )
    store = BotStore(resolved_dir / "gateway.db")
    approvals = ApprovalService(store)
    gateway_ref: list[BotGateway] = []

    async def _status_provider() -> dict[str, Any]:
        if gateway_ref:
            return await gateway_ref[0].status()
        return {"running": False, "bots": [], "adapters": {}, "active_slots": 0, "pending_tickets": 0}

    control_plane = LocalControlPlane(
        approvals,
        socket_path=resolved_socket,
        status_provider=_status_provider,
    )
    watcher = BotSpecWatcher(watch_target) if watch_target is not None else None
    gateway = BotGateway(
        specs,
        store=store,
        data_dir=resolved_dir,
        approval_service=approvals,
        control_plane=control_plane,
        spec_watcher=watcher,
    )
    gateway_ref.append(gateway)

    if secret_resolver is not None:
        resolver = secret_resolver
    else:
        secrets_file = resolved_dir / "secrets.json"
        backends = (JsonSecretsFileBackend(secrets_file),) if secrets_file.is_file() else ()
        resolver = SecretResolver(backends=backends, secrets_dir=resolved_dir / "secrets")
    registered_accounts: set[str] = set()
    for spec in specs:
        for ch in spec.channels:
            if ch.id in registered_accounts:
                continue
            adapter = create_channel_adapter(ch, resolver)
            gateway.register_adapter(adapter)
            registered_accounts.add(ch.id)
    return gateway, store, control_plane


async def _run_gateway_until_signal(gateway: BotGateway) -> None:
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    installed: list[signal.Signals] = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
            installed.append(sig)
        except (NotImplementedError, RuntimeError):
            pass
    await gateway.start()
    try:
        await stop_event.wait()
    finally:
        for sig in installed:
            loop.remove_signal_handler(sig)
        await gateway.stop()


def _cmd_up(args: argparse.Namespace) -> int:
    try:
        specs, target = _load_specs_for_up(args.config, args.bot_id)
        disabled = [s.metadata.id for s in specs if not s.metadata.enabled]
        if disabled:
            print(f"zen bot up: skipping disabled bots: {', '.join(disabled)}")
        specs = [s for s in specs if s.metadata.enabled]
        if not specs:
            print("zen bot up: no enabled bots to start.")
            return 0
        gateway, store, control_plane = assemble_gateway(
            specs,
            data_dir=args.data_dir,
            socket_path=args.socket,
            watch_target=target if args.watch else None,
        )
        if getattr(args, "no_triggers", False):
            gateway.disable_triggers()
    except (BotSpecError, ChannelAdapterError, ValueError, OSError) as exc:
        print(f"zen bot up: {exc}", file=sys.stderr)
        return 1

    bot_ids = ", ".join(s.metadata.id for s in specs)
    channels = ", ".join(f"{a.account_id}({a.channel_type})" for a in gateway.adapters.values()) or "none"
    print(f"starting Local Bot Gateway: bots=[{bot_ids}] channels=[{channels}]")
    print(f"control socket: {control_plane.socket_path}")
    if getattr(args, "no_triggers", False):
        print("triggers: disabled (--no-triggers)")
    if args.watch:
        print(f"hot-reload watching: {target}")
    try:
        asyncio.run(_run_gateway_until_signal(gateway))
    except KeyboardInterrupt:
        pass
    finally:
        store.close()
    print("Local Bot Gateway stopped.")
    return 0


# ------------------------------------------------------------- status command


def _cmd_status(args: argparse.Namespace) -> int:
    socket_path = (args.socket or DEFAULT_CONTROL_SOCKET).expanduser()

    async def _fetch() -> tuple[dict[str, Any], list[dict[str, Any]]]:
        client = LocalControlPlaneClient(socket_path=socket_path)
        st = await client.status()
        tickets = await client.list_tickets(state="pending")
        return st, tickets

    try:
        st, tickets = asyncio.run(_fetch())
    except (OSError, TimeoutError, ValueError) as exc:
        if args.json_output:
            print(json.dumps({"running": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"zen bot status: gateway offline ({socket_path}): {exc}", file=sys.stderr)
        return 1

    if args.json_output:
        payload = {**st, "tickets": tickets}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    running = "running" if st.get("running") else "stopped"
    bots = ", ".join(st.get("bots", [])) or "(none)"
    print(f"gateway: {running} | bots: {bots} | active_slots: {st.get('active_slots', 0)}")
    adapters = st.get("adapters", {})
    if adapters:
        print("channels:")
        for account_id, info in sorted(adapters.items()):
            detail = f" ({info['detail']})" if info.get("detail") else ""
            print(f"  - {account_id} [{info.get('channel_type', '?')}]: {info.get('status', '?')}{detail}")
    else:
        print("channels: (none)")
    print(f"pending_tickets: {len(tickets)}")
    for t in tickets:
        print(
            f"  - {t['ticket_id']} | bot={t['bot_id']} tool={t['tool_name']} "
            f"risk={t['risk_level']} args={t.get('args_preview', '')}"
        )
    return 0


# --------------------------------------------------------------- logs command


def _query_logs_sqlite(
    db_path: Path,
    *,
    trace_id: str | None,
    bot_id: str | None,
    limit: int,
) -> list[dict[str, Any]]:
    if not db_path.is_file():
        return []
    store = BotStore(db_path)
    try:
        entries = store.query_audit_logs(trace_id=trace_id, bot_id=bot_id, limit=limit)
    finally:
        store.close()
    return [
        {
            "id": e.id,
            "trace_id": e.trace_id,
            "session_key": e.session_key,
            "bot_id": e.bot_id,
            "event_type": e.event_type,
            "summary": e.summary,
            "detail": e.detail,
            "created_at": e.created_at.isoformat(),
        }
        for e in entries
    ]


def _cmd_logs(args: argparse.Namespace) -> int:
    if args.limit <= 0:
        print("zen bot logs: --limit must be > 0", file=sys.stderr)
        return 2
    socket_path = (args.socket or DEFAULT_CONTROL_SOCKET).expanduser()
    db_path = (args.db or (DEFAULT_DATA_DIR / "gateway.db")).expanduser()
    source = "control_plane"

    async def _fetch() -> list[dict[str, Any]]:
        client = LocalControlPlaneClient(socket_path=socket_path)
        return await client.logs(trace_id=args.trace_id, bot_id=args.bot_id, limit=args.limit)

    try:
        logs = asyncio.run(_fetch())
    except (OSError, TimeoutError, ValueError):
        source = "sqlite"
        logs = _query_logs_sqlite(
            db_path,
            trace_id=args.trace_id,
            bot_id=args.bot_id,
            limit=args.limit,
        )

    if args.json_output:
        print(json.dumps({"source": source, "logs": logs}, ensure_ascii=False, indent=2))
        return 0
    if not logs:
        print(f"no audit logs found (source={source})")
        return 0
    for row in logs:
        print(
            f"{row.get('created_at', '')} [{row.get('event_type', '')}] "
            f"bot={row.get('bot_id', '')} trace={row.get('trace_id', '')} "
            f"{row.get('summary', '')}"
        )
    return 0


# ------------------------------------------------------------ approve command


def _cmd_approve(args: argparse.Namespace) -> int:
    decision = _CLI_DECISION_MAP[args.decision]
    socket_path = (args.socket or DEFAULT_CONTROL_SOCKET).expanduser()

    async def _send() -> tuple[int, dict[str, Any]]:
        client = LocalControlPlaneClient(socket_path=socket_path)
        return await client.approve(args.ticket_id, decision=decision, actor_id=args.actor)

    try:
        status_code, data = asyncio.run(_send())
    except (OSError, TimeoutError, ValueError) as exc:
        if args.json_output:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"zen bot approve: gateway offline ({socket_path}): {exc}", file=sys.stderr)
        return 1

    ok = status_code == 200 and bool(data.get("ok"))
    if args.json_output:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0 if ok else 1
    if ok:
        print(f"ticket {args.ticket_id}: {decision} (actor={args.actor})")
        return 0
    reason = data.get("reason") or data.get("error") or f"HTTP {status_code}"
    print(f"zen bot approve: failed for {args.ticket_id}: {reason}", file=sys.stderr)
    return 1


# ----------------------------------------------------------- triggers command


def _triggers_list(args: argparse.Namespace) -> int:
    try:
        specs, _ = _load_specs_for_up(args.config, args.bot_id)
    except BotSpecError as exc:
        print(f"zen bot triggers list: {exc}", file=sys.stderr)
        return 1
    data_dir = Path(args.data_dir or DEFAULT_DATA_DIR).expanduser()
    store = BotStore(data_dir / "gateway.db")
    try:
        scheduler = TriggerScheduler(specs, store, gateway=None)
        rows = scheduler.list_triggers()
    finally:
        store.close()
    if args.json_output:
        print(json.dumps({"triggers": rows}, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("no triggers configured")
        return 0
    for row in rows:
        deliver = row.get("deliver_to") or {}
        print(
            f"- {row['trigger_id']} | bot={row['bot_id']} | schedule={row.get('schedule') or row.get('type')} "
            f"| tz={row.get('timezone')} | policy={row.get('unattended_policy')} "
            f"| next={row.get('next_fire_at') or '-'} | last={row.get('last_state') or '-'} "
            f"| deliver_to={deliver.get('channel_id', '')}:{deliver.get('target_id', '')}"
        )
    return 0


def _triggers_run(args: argparse.Namespace) -> int:
    try:
        specs, _ = _load_specs_for_up(args.config, args.bot_id)
        gateway, store, _ = assemble_gateway(specs, data_dir=args.data_dir, socket_path=args.socket)
    except (BotSpecError, ChannelAdapterError, ValueError, OSError) as exc:
        print(f"zen bot triggers run: {exc}", file=sys.stderr)
        return 1

    async def _go() -> dict[str, Any]:
        scheduler = TriggerScheduler(specs, store, gateway)
        gateway.attach_trigger_scheduler(scheduler)
        # Manual run does not need a polling loop or startup stale recovery.
        gateway.disable_triggers()
        await gateway.start()
        try:
            record = await scheduler.run_trigger_now(
                args.trigger_id, bot_id=args.bot_id
            )
        finally:
            await gateway.stop(grace_sec=5.0)
        if record is None:
            return {"ok": False, "error": "trigger run already recorded (idempotent key exists)"}
        return {
            "ok": record.state == "completed",
            "trigger_id": record.trigger_id,
            "bot_id": record.bot_id,
            "run_id": record.id,
            "state": record.state,
            "trace_id": record.trace_id,
            "summary": record.summary,
            "error": record.error,
        }

    try:
        result = asyncio.run(_go())
    except KeyError as exc:
        if args.json_output:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"zen bot triggers run: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, TimeoutError) as exc:
        if args.json_output:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"zen bot triggers run: failed: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()

    if args.json_output:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok") else 1
    print(
        f"trigger {result.get('trigger_id')}: state={result.get('state')} "
        f"run={result.get('run_id')} trace={result.get('trace_id')}"
    )
    if result.get("error"):
        print(f"error: {result['error']}", file=sys.stderr)
    return 0 if result.get("ok") else 1


def _cmd_triggers(args: argparse.Namespace) -> int:
    if args.triggers_action == "list":
        return _triggers_list(args)
    return _triggers_run(args)


# --------------------------------------------------------------- test command


def _build_mock_spec(config_path: Path | None) -> tuple[BotSpec, str]:
    mock_channel = ChannelBindingSpec(
        id="mock-main",
        type="mock",
        transport="memory",
        routing=ChannelRoutingSpec(
            dm_policy="open",
            group_policy="mention_only",
            session_scope="thread",
        ),
    )
    if config_path is not None:
        loaded = load_bot_spec(config_path)
        existing_mock = next((c for c in loaded.channels if c.type == "mock"), None)
        channels = loaded.channels if existing_mock is not None else (*loaded.channels, mock_channel)
        account_id = existing_mock.id if existing_mock is not None else mock_channel.id
        approver_users = tuple(dict.fromkeys((*loaded.interaction.approval.approver_users, "u_admin")))
        approver_roles = tuple(dict.fromkeys((*loaded.interaction.approval.approver_roles, "admin")))
        spec = dataclasses.replace(
            loaded,
            channels=channels,
            interaction=dataclasses.replace(
                loaded.interaction,
                streaming=StreamingSpec(mode="card_patch", throttle_ms=0, min_delta_chars=1),
                approval=ApprovalSpec(
                    mode="ask",
                    timeout_sec=30,
                    approver_roles=approver_roles,
                    approver_users=approver_users,
                ),
            ),
        )
        return spec, account_id

    spec = BotSpec(
        metadata=BotMetadata(id="mock-bot", name="Mock Bot"),
        runtime=BotRuntimeSpec(model="mock/offline", max_turns=4, turn_timeout_sec=30),
        capabilities=BotCapabilitiesSpec(read_only=False),
        channels=(mock_channel,),
        interaction=InteractionSpec(
            streaming=StreamingSpec(mode="card_patch", throttle_ms=0, min_delta_chars=1),
            approval=ApprovalSpec(
                mode="ask",
                timeout_sec=30,
                approver_roles=("admin", "oncall"),
                approver_users=("u_admin",),
            ),
        ),
    )
    return spec, mock_channel.id


async def _drive_approval_drill(
    store: BotStore,
    adapter: MockChannelAdapter,
    *,
    chat_id: str,
) -> dict[str, Any]:
    ticket = None
    for _ in range(100):
        pending = store.list_tickets(state="pending")
        if pending:
            ticket = pending[0]
            break
        await asyncio.sleep(0.01)
    if ticket is None:
        return {"ok": False, "error": "no pending approval ticket created"}

    await adapter.inject_interaction(
        "approval.allow",
        ticket_id=ticket.ticket_id,
        nonce=ticket.nonce,
        actor_uid="u_stranger",
        actor_name="Stranger",
        chat_id=chat_id,
        message_id=ticket.card_message_id or "",
    )
    after_stranger = store.get_ticket(ticket.ticket_id)
    non_admin_rejected = after_stranger is not None and after_stranger.state == "pending"

    await adapter.inject_interaction(
        "approval.allow",
        ticket_id=ticket.ticket_id,
        nonce=ticket.nonce,
        actor_uid="u_admin",
        actor_name="Admin",
        chat_id=chat_id,
        message_id=ticket.card_message_id or "",
    )
    after_admin = store.get_ticket(ticket.ticket_id)
    admin_approved = after_admin is not None and after_admin.state == "approved"
    return {
        "ok": non_admin_rejected and admin_approved,
        "ticket_id": ticket.ticket_id,
        "non_admin_rejected": non_admin_rejected,
        "admin_approved": admin_approved,
        "final_state": after_admin.state if after_admin else None,
    }


def _mock_text_delta_event(delta: str) -> AgentEvent:
    return AgentEvent(
        type="message_update",
        assistant_event=AssistantEvent(
            type="text_delta",
            partial=AssistantMessage(
                content=[],
                provider="mock",
                model="mock/offline",
                usage=Usage(),
                stop_reason="stop",
                timestamp=0,
            ),
            delta=delta,
        ),
    )


async def run_mock_test(
    *,
    config_path: Path | None = None,
    simulate_429: int = 0,
    with_approval: bool = False,
) -> dict[str, Any]:
    """Execute an offline end-to-end mock drill through ``BotGateway``."""
    spec, account_id = _build_mock_spec(config_path)
    clock_now = [100.0]

    def _clock() -> float:
        return clock_now[0]

    turn_done = asyncio.Event()
    observed: dict[str, Any] = {
        "trace_id": "",
        "degraded": False,
        "tool_decision": None,
        "throttler_message_id": None,
    }

    async def _slot_factory(s: BotSpec, session_key: str, session_path: Path) -> BotSlot:
        return BotSlot(
            key=session_key,
            root=Path.cwd(),
            project_key=f"{s.metadata.tenant_id}:{s.metadata.project_id}",
            session_path=str(session_path),
            bot_id=s.metadata.id,
        )

    async def _turn_runner(ctx: TurnContext) -> None:
        observed["trace_id"] = ctx.trace_id
        chunks = ["正在分析请求...", "已收集上下文。", "准备生成回复。", "流式内容输出中。"]
        extra = max(0, simulate_429 + 1 - len(chunks))
        chunks.extend(f"补充片段 {i + 1}。" for i in range(extra))
        for chunk in chunks:
            clock_now[0] += 6.0
            await ctx.emit(_mock_text_delta_event(chunk))
        if with_approval:
            clock_now[0] += 6.0
            await ctx.emit(
                AgentEvent(type="tool_execution_start", tool_name="bash", tool_call_id="tc_mock_1")
            )
            decision = await ctx.confirm_callback(
                "bash",
                {"command": "echo sandbox-ok"},
                SimpleNamespace(risk="high"),
            )
            observed["tool_decision"] = decision
            clock_now[0] += 6.0
            await ctx.emit(
                AgentEvent(
                    type="tool_execution_end",
                    tool_name="bash",
                    tool_call_id="tc_mock_1",
                    is_error=(decision == "deny"),
                    duration_ms=12,
                )
            )
            clock_now[0] += 6.0
            await ctx.emit(
                _mock_text_delta_event(f"\n高危工具审批结果：{decision}，任务已完成。")
            )
        clock_now[0] += 6.0
        await ctx.emit(AgentEvent(type="agent_end", termination="stop", turns=1))
        observed["degraded"] = ctx.throttler.degraded
        observed["throttler_message_id"] = ctx.throttler.message_id
        turn_done.set()

    def _role_resolver(_channel_id: str, uid: str) -> list[str]:
        return ["admin"] if uid == "u_admin" else ["member"]

    with tempfile.TemporaryDirectory(prefix="zen-bot-test-") as tmp:
        data_dir = Path(tmp)
        store = BotStore(data_dir / "gateway.db")
        adapter = MockChannelAdapter(
            account_id=account_id,
            channel_type="mock",
            simulate_rate_limit_count=max(0, simulate_429),
            retry_after_sec=0.0,
        )
        gateway = BotGateway(
            [spec],
            store=store,
            data_dir=data_dir,
            slot_factory=_slot_factory,
            turn_runner=_turn_runner,
            role_resolver=_role_resolver,
            clock=_clock,
        )
        gateway.register_adapter(adapter)
        await gateway.start()
        try:
            approval_task = (
                asyncio.create_task(_drive_approval_drill(store, adapter, chat_id="mock_group_1"))
                if with_approval
                else None
            )
            await adapter.inject_message(
                f"@{spec.metadata.id} 请检查服务健康状态",
                sender_uid="u_member",
                sender_name="Alice",
                chat_id="mock_group_1",
                chat_type="group",
                mentions=[spec.metadata.id],
            )
            await asyncio.wait_for(turn_done.wait(), timeout=10.0)
            approval_result = await approval_task if approval_task is not None else None
        finally:
            await gateway.stop(grace_sec=2.0)
            store.close()

    stream_cards = [
        env.card
        for env in adapter.sent
        if env.card is not None and env.card.title == spec.metadata.name
    ]
    final_card_done = bool(stream_cards and stream_cards[-1].status_badge == "done")
    rate_limit_ok = (not simulate_429) or (
        (simulate_429 < 3 or bool(observed["degraded"])) and final_card_done
    )
    approval_ok = (not with_approval) or (
        approval_result is not None
        and bool(approval_result.get("ok"))
        and observed["tool_decision"] == "allow"
    )
    return {
        "ok": final_card_done and rate_limit_ok and approval_ok,
        "bot_id": spec.metadata.id,
        "trace_id": observed["trace_id"],
        "outbound_count": len(adapter.sent),
        "streaming": {
            "card_updates": len(stream_cards),
            "final_status": stream_cards[-1].status_badge if stream_cards else None,
            "message_id": observed["throttler_message_id"],
        },
        "rate_limit": {
            "simulated_429": simulate_429,
            "degraded": bool(observed["degraded"]),
            "ok": rate_limit_ok,
        },
        "approval": (
            {**(approval_result or {}), "tool_decision": observed["tool_decision"]}
            if with_approval
            else None
        ),
    }


def _cmd_test(args: argparse.Namespace) -> int:
    if args.simulate_429 < 0:
        print("zen bot test: --simulate-429 must be >= 0", file=sys.stderr)
        return 2
    try:
        result = asyncio.run(
            run_mock_test(
                config_path=args.config,
                simulate_429=args.simulate_429,
                with_approval=args.with_approval,
            )
        )
    except (BotSpecError, ValueError, OSError, TimeoutError) as exc:
        if args.json_output:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"zen bot test: failed: {exc}", file=sys.stderr)
        return 1

    if args.json_output:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 1

    status_word = "PASS" if result["ok"] else "FAIL"
    print(f"[{status_word}] zen bot test (bot={result['bot_id']}, trace={result['trace_id']})")
    st = result["streaming"]
    print(f"  streaming: updates={st['card_updates']} final_status={st['final_status']}")
    rl = result["rate_limit"]
    if rl["simulated_429"]:
        print(f"  rate_limit: simulated_429={rl['simulated_429']} degraded={rl['degraded']} ok={rl['ok']}")
    ap = result["approval"]
    if ap is not None:
        print(
            f"  approval: ticket={ap.get('ticket_id')} non_admin_rejected={ap.get('non_admin_rejected')} "
            f"admin_approved={ap.get('admin_approved')} decision={ap.get('tool_decision')}"
        )
    return 0 if result["ok"] else 1


# ----------------------------------------------------------------- entrypoint


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)

    handlers = {
        "init": _cmd_init,
        "up": _cmd_up,
        "status": _cmd_status,
        "logs": _cmd_logs,
        "approve": _cmd_approve,
        "triggers": _cmd_triggers,
        "test": _cmd_test,
    }
    handler = handlers.get(args.action)
    if handler is None:
        print(f"zen bot: unknown action {args.action!r}", file=sys.stderr)
        return 2
    return handler(args)
