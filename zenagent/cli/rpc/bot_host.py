"""In-process Bot Gateway host embedded inside ``RpcHost``.

Runs ``BotGateway``, ``TriggerScheduler``, ``DesktopRoomAdapter``, and optional
IM channel adapters directly inside ``RpcHost``'s asyncio loop without spawning
a separate daemon. Isolates every bot/channel failure from primary coding
sessions, falls back to ``mode="external_bridge"`` when an external
``zen bot up`` owns ``control.sock``, and pushes structured ``bot_event``
frames over stdio RPC.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import socket
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any
from weakref import WeakKeyDictionary

from zenagent.bot.approvals import (
    DEFAULT_CONTROL_SOCKET,
    ApprovalService,
    LocalControlPlane,
)
from zenagent.bot.channels import (
    DesktopRoomAdapter,
    OptionalDependencyError,
    create_channel_adapter,
    room_message_to_dict,
)
from zenagent.bot.gateway import (
    BotGateway,
    SlotFactory,
    TurnContext,
    TurnRunner,
    _default_turn_runner,
)
from zenagent.bot.importer import BotDraft, apply_bot_drafts, scan_directory_for_bots
from zenagent.bot.protocol import (
    ChannelCapabilities,
    ChannelHealth,
    DeliveryReceipt,
    InboundEnvelope,
    InteractionCallback,
    OutboundEnvelope,
)
from zenagent.bot.secrets import JsonSecretsFileBackend, SecretResolver
from zenagent.bot.spec import (
    BotSpec,
    BotSpecWatcher,
    ChannelBindingSpec,
    ChannelRoutingSpec,
    TriggerDeliverySpec,
    bot_spec_to_dict,
    delete_bot_spec,
    load_bot_spec,
    load_bot_spec_dict,
    resolve_default_bots_dir,
    save_bot_spec,
)
from zenagent.bot.store import BotStore

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_BOT_DATA_DIR",
    "DEFAULT_SECRETS_FILENAME",
    "InProcessBotHost",
    "boot_bot_host",
    "bot_host_for",
    "register_bot_host",
    "stop_bot_host",
]

DEFAULT_BOT_DATA_DIR = Path("~/.zenagent/bot")
DEFAULT_SECRETS_FILENAME = "secrets.json"
_SPEC_SUFFIXES = (".yaml", ".yml", ".json")
_MAX_UNIX_SOCKET_BYTES = 100
_DECISION_MAP: dict[str, str] = {
    "allow": "approved",
    "always": "approved_session",
    "deny": "denied",
}


#: Side-table mapping each ``RpcHost`` to its embedded ``InProcessBotHost`` so
#: ``RpcHost`` does not gain another instance attribute.
_HOST_BOT_HOSTS: WeakKeyDictionary[Any, InProcessBotHost] = WeakKeyDictionary()


def bot_host_for(host: Any) -> InProcessBotHost | None:
    """Return the ``InProcessBotHost`` attached to ``host``, if any."""
    try:
        return _HOST_BOT_HOSTS.get(host)
    except TypeError:
        return None


def register_bot_host(host: Any, bot_host: InProcessBotHost) -> None:
    """Attach ``bot_host`` to ``host`` in the module ``WeakKeyDictionary``."""
    _HOST_BOT_HOSTS[host] = bot_host


def _ensure_bot_host(host: Any) -> InProcessBotHost:
    existing = bot_host_for(host)
    if existing is not None:
        return existing
    created = InProcessBotHost(host._send)
    _HOST_BOT_HOSTS[host] = created
    return created


async def boot_bot_host(host: Any) -> dict[str, Any]:
    """Ensure ``host`` has an ``InProcessBotHost`` and auto-start if configured."""
    return await _ensure_bot_host(host).auto_start_if_configured()


async def stop_bot_host(host: Any, grace_sec: float = 10.0) -> dict[str, Any]:
    """Stop the ``InProcessBotHost`` attached to ``host``, if any."""
    existing = bot_host_for(host)
    if existing is None:
        return {"running": False, "mode": "idle"}
    return await existing.stop(grace_sec=grace_sec)


class _SupervisedAdapter:
    """Proxy wrapping a channel adapter so start/stop/send errors never crash the host."""

    def __init__(
        self,
        adapter: Any,
        *,
        channel_id: str,
        channel_type: str,
        on_state: Callable[[str, str, str, str], None],
    ) -> None:
        self._adapter = adapter
        self.account_id: str = getattr(adapter, "account_id", channel_id)
        self.channel_type: str = getattr(adapter, "channel_type", channel_type)
        self.capabilities: ChannelCapabilities = getattr(
            adapter, "capabilities", ChannelCapabilities()
        )
        self._channel_id = channel_id
        self._on_state = on_state

    async def start(
        self,
        on_message: Callable[[InboundEnvelope], Awaitable[None]],
        on_interaction: Callable[[InteractionCallback], Awaitable[None]],
    ) -> None:
        try:
            await self._adapter.start(on_message, on_interaction)
        except OptionalDependencyError as exc:
            self._on_state(self._channel_id, self.channel_type, "missing_dependency", str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - isolate channel crash from RpcHost
            self._on_state(self._channel_id, self.channel_type, "error", str(exc))
            return
        self._on_state(self._channel_id, self.channel_type, "healthy", "")

    async def stop(self) -> None:
        try:
            await self._adapter.stop()
        except Exception as exc:  # noqa: BLE001 - best-effort cleanup
            logger.debug("adapter %s stop raised: %s", self._channel_id, exc)
        self._on_state(self._channel_id, self.channel_type, "stopped", "")

    async def health(self) -> ChannelHealth:
        try:
            return await self._adapter.health()
        except Exception as exc:  # noqa: BLE001
            self._on_state(self._channel_id, self.channel_type, "error", str(exc))
            return ChannelHealth(status="disconnected", detail=str(exc))

    async def send(self, envelope: OutboundEnvelope) -> DeliveryReceipt:
        try:
            return await self._adapter.send(envelope)
        except Exception as exc:  # noqa: BLE001
            self._on_state(self._channel_id, self.channel_type, "error", str(exc))
            return DeliveryReceipt(status="permanent_error", error=str(exc))


def _serialize_ticket(t: Any) -> dict[str, Any]:
    return {
        "ticket_id": t.ticket_id,
        "trace_id": t.trace_id,
        "session_key": t.session_key,
        "bot_id": t.bot_id,
        "request_id": t.request_id,
        "tool_name": t.tool_name,
        "args_preview": t.args_preview,
        "risk_level": t.risk_level,
        "card_message_id": t.card_message_id,
        "state": t.state,
        "expires_at": t.expires_at.isoformat(),
        "decided_by": t.decided_by,
        "decided_at": t.decided_at.isoformat() if t.decided_at else None,
        "created_at": t.created_at.isoformat(),
    }


def _serialize_deliver_to(deliver_to: TriggerDeliverySpec | None) -> dict[str, str] | None:
    if deliver_to is None:
        return None
    return {"channel_id": deliver_to.channel_id, "target_id": deliver_to.target_id}


def _with_desktop_room_binding(spec: BotSpec) -> BotSpec:
    """Attach an in-memory ``desktop-room`` binding so every enabled bot is @-mentionable."""
    if any(ch.id == "desktop-room" for ch in spec.channels):
        return spec
    room_ch = ChannelBindingSpec(
        id="desktop-room",
        type="web",
        transport="websocket",
        routing=ChannelRoutingSpec(dm_policy="open", group_policy="mention_only"),
    )
    return replace(spec, channels=(*spec.channels, room_ch))


class _DesktopRoomSpecWatcher:
    """Wraps ``BotSpecWatcher`` so hot-reload keeps ``desktop-room`` bindings and ``enabled``."""

    def __init__(self, target: Path) -> None:
        self._inner = BotSpecWatcher(target)

    def poll(self) -> list[Any]:
        changes = self._inner.poll()
        out: list[Any] = []
        for ch in changes:
            if ch.spec is None:
                continue
            if ch.kind in ("added", "updated") and not ch.spec.metadata.enabled:
                out.append(replace(ch, kind="removed"))
            elif ch.kind in ("added", "updated"):
                out.append(replace(ch, spec=_with_desktop_room_binding(ch.spec)))
            else:
                out.append(ch)
        return out


def _bot_summary(spec: BotSpec, path: Path | None = None) -> dict[str, Any]:
    return {
        "id": spec.metadata.id,
        "name": spec.metadata.name,
        "description": spec.metadata.description,
        "enabled": bool(spec.metadata.enabled),
        "tenant_id": spec.metadata.tenant_id,
        "project_id": spec.metadata.project_id,
        "version": spec.metadata.version,
        "read_only": bool(spec.capabilities.read_only),
        "skills": list(spec.capabilities.skills.allow or ()),
        "extra_skill_dirs": list(spec.capabilities.skills.extra_dirs),
        "channels": [
            {
                "id": ch.id,
                "type": ch.type,
                "transport": ch.transport,
                "credentials_ref": ch.credentials_ref,
            }
            for ch in spec.channels
        ],
        "triggers": [
            {
                "id": tr.id,
                "type": tr.type,
                "schedule": tr.schedule,
                "prompt": tr.prompt,
                "deliver_to": _serialize_deliver_to(tr.deliver_to),
                "enabled": bool(tr.enabled),
                "unattended_policy": tr.unattended_policy,
            }
            for tr in spec.triggers
        ],
        "path": str(path) if path is not None else "",
        "spec": bot_spec_to_dict(spec),
    }


def _scan_spec_files(directory: Path) -> list[tuple[Path, BotSpec]]:
    if not directory.is_dir():
        return []
    found: list[tuple[Path, BotSpec]] = []
    for path in sorted(directory.iterdir()):
        if not path.is_file() or path.suffix.lower() not in _SPEC_SUFFIXES:
            continue
        try:
            spec = load_bot_spec(path)
        except Exception as exc:  # noqa: BLE001 - isolate bad spec file
            logger.warning("skipping invalid bot spec %s: %s", path, exc)
            continue
        found.append((path, spec))
    return found


def _draft_from_dict(raw: dict[str, Any]) -> BotDraft:
    return BotDraft(
        id=str(raw.get("id") or "").strip(),
        name=str(raw.get("name") or "").strip(),
        description=str(raw.get("description") or "").strip(),
        system_prompt=str(raw.get("system_prompt") or "").strip(),
        skills_allow=tuple(str(s).strip() for s in (raw.get("skills_allow") or ()) if str(s).strip()),
        extra_skill_dirs=tuple(
            str(d).strip() for d in (raw.get("extra_skill_dirs") or ()) if str(d).strip()
        ),
        workspace_root=str(raw.get("workspace_root") or "").strip(),
        read_only=bool(raw.get("read_only", True)),
    )


class InProcessBotHost:
    """Supervises an in-process ``BotGateway`` inside ``RpcHost``."""

    def __init__(
        self,
        send_event: Callable[[dict[str, Any]], None],
        *,
        bots_dir: Path | None = None,
        data_dir: Path | None = None,
        socket_path: Path | None = None,
        secrets_path: Path | None = None,
        slot_factory: SlotFactory | None = None,
        turn_runner: TurnRunner | None = None,
    ) -> None:
        self._send_event = send_event
        self._bots_dir = (
            Path(bots_dir).expanduser() if bots_dir is not None else resolve_default_bots_dir()
        )
        self._data_dir = Path(data_dir or DEFAULT_BOT_DATA_DIR).expanduser()
        self._socket_path = (
            Path(socket_path).expanduser()
            if socket_path is not None
            else (
                self._data_dir / "control.sock"
                if data_dir is not None
                else DEFAULT_CONTROL_SOCKET.expanduser()
            )
        )
        self._secrets_path = (
            Path(secrets_path).expanduser()
            if secrets_path is not None
            else self._data_dir / DEFAULT_SECRETS_FILENAME
        )
        self._slot_factory = slot_factory
        self._turn_runner = turn_runner

        self._mode: str = "idle"
        self._last_error: str | None = None
        self._lock = asyncio.Lock()
        self._store: BotStore | None = None
        self._gateway: BotGateway | None = None
        self._room_adapter: DesktopRoomAdapter | None = None
        self._control_plane: LocalControlPlane | None = None
        self._control_plane_started = False
        self._channel_states: dict[str, dict[str, Any]] = {}
        self._secrets = SecretResolver(
            backends=(JsonSecretsFileBackend(self._secrets_path),),
            secrets_dir=self._data_dir / "secrets",
        )

    # ----------------------------------------------------------- introspection

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def bots_dir(self) -> Path:
        return self._bots_dir

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    @property
    def socket_path(self) -> Path:
        return self._socket_path

    @property
    def db_path(self) -> Path:
        return self._data_dir / "gateway.db"

    @property
    def is_running_in_process(self) -> bool:
        return self._mode == "in_process" and self._gateway is not None

    def is_external_gateway_active(self) -> bool:
        """Probe ``control.sock``; True only when another process actively serves it."""
        if self._control_plane_started:
            return False
        if not self._socket_path.exists():
            return False
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(0.3)
        try:
            sock.connect(str(self._socket_path))
            return True
        except OSError:
            return False
        finally:
            sock.close()

    def status_dict(self) -> dict[str, Any]:
        external = False
        if self._mode == "external_bridge":
            external = True
        elif self._mode != "in_process":
            external = self.is_external_gateway_active()
            if external:
                self._mode = "external_bridge"
        running = self.is_running_in_process or external
        pending = 0
        if self._store is not None:
            try:
                pending = len(self._store.list_tickets(state="pending", limit=200))
            except Exception:  # noqa: BLE001
                pending = 0
        return {
            "running": running,
            "mode": self._mode,
            "source": "in_process" if self.is_running_in_process else ("external_bridge" if external else "offline"),
            "bots_dir": str(self._bots_dir),
            "data_dir": str(self._data_dir),
            "channels": dict(self._channel_states),
            "pending_tickets": pending,
            "last_error": self._last_error,
        }

    # ------------------------------------------------------------ events

    def _emit(self, kind: str, **payload: Any) -> None:
        try:
            self._send_event({"type": "bot_event", "kind": kind, **payload})
        except Exception:
            logger.debug("send_event raised for bot_event kind=%s", kind, exc_info=True)

    def _on_gateway_event(self, event: dict[str, Any]) -> None:
        kind = str(event.get("kind") or "event")
        rest = {k: v for k, v in event.items() if k != "kind"}
        self._emit(kind, **rest)

    def _on_room_event(self, event: dict[str, Any]) -> None:
        kind = str(event.get("kind") or "room_event")
        rest = {k: v for k, v in event.items() if k != "kind"}
        self._emit(kind, **rest)

    def _on_channel_state(self, channel_id: str, channel_type: str, status: str, detail: str) -> None:
        self._channel_states[channel_id] = {
            "id": channel_id,
            "type": channel_type,
            "status": status,
            "detail": detail,
        }
        if status in ("error", "missing_dependency"):
            self._emit(
                "channel_error",
                channel_id=channel_id,
                channel_type=channel_type,
                status=status,
                error=detail,
            )
        else:
            self._emit(
                "channel_status",
                channel_id=channel_id,
                channel_type=channel_type,
                status=status,
                detail=detail,
            )

    def _wrap_turn_runner(self) -> TurnRunner:
        inner = self._turn_runner if self._turn_runner is not None else _default_turn_runner

        async def _supervised(ctx: TurnContext) -> None:
            try:
                await inner(ctx)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._emit(
                    "bot_error",
                    bot_id=ctx.spec.metadata.id,
                    trace_id=ctx.trace_id,
                    session_key=ctx.session_key,
                    error=str(exc),
                )
                raise

        return _supervised

    # ----------------------------------------------------------- lifecycle

    async def auto_start_if_configured(self) -> dict[str, Any]:
        """Auto-start in-process when enabled specs exist and no external daemon runs."""
        if self.is_external_gateway_active():
            self._mode = "external_bridge"
            st = self.status_dict()
            self._emit("engine_status", status=st)
            return st
        specs = _scan_spec_files(self._bots_dir)
        has_enabled = any(spec.metadata.enabled for _, spec in specs)
        if not has_enabled:
            self._mode = "idle"
            return self.status_dict()
        return await self.start()

    def reload_providers(self) -> bool:
        """Push reloaded ``[router]``/catalog into live in-process bot slots.

        Returns ``True`` when a slot deferred its rebind (mid-stream).
        """
        gateway = self._gateway
        if gateway is None:
            return False
        try:
            return bool(gateway.reload_providers())
        except Exception:  # noqa: BLE001 - bot reload must never break providers save
            return False

    async def start(self) -> dict[str, Any]:
        """Start the in-process ``BotGateway`` unless an external daemon owns ``control.sock``."""
        async with self._lock:
            if self.is_running_in_process:
                return self.status_dict()
            if self.is_external_gateway_active():
                self._mode = "external_bridge"
                st = self.status_dict()
                self._emit("engine_status", status=st)
                return st

            self._last_error = None
            self._channel_states.clear()
            self._data_dir.mkdir(parents=True, exist_ok=True)
            raw_specs = [spec for _, spec in _scan_spec_files(self._bots_dir) if spec.metadata.enabled]
            specs = [_with_desktop_room_binding(spec) for spec in raw_specs]

            store = BotStore(self.db_path)
            approvals = ApprovalService(store)
            gateway_ref: list[BotGateway] = []

            async def _status_provider() -> dict[str, Any]:
                if gateway_ref:
                    return await gateway_ref[0].status()
                return self.status_dict()

            control_plane: LocalControlPlane | None = None
            control_plane_started = False
            if len(str(self._socket_path).encode("utf-8")) < _MAX_UNIX_SOCKET_BYTES:
                cp = LocalControlPlane(
                    approvals,
                    socket_path=self._socket_path,
                    status_provider=_status_provider,
                )
                try:
                    await cp.start()
                    control_plane = cp
                    control_plane_started = True
                except OSError as exc:
                    self._emit(
                        "channel_error",
                        channel_id="control-plane",
                        channel_type="unix_socket",
                        status="error",
                        error=str(exc),
                    )

            watcher = _DesktopRoomSpecWatcher(self._bots_dir)
            gateway = BotGateway(
                specs,
                store=store,
                data_dir=self._data_dir,
                approval_service=approvals,
                control_plane=None,  # lifecycle managed explicitly above
                spec_watcher=watcher,  # type: ignore[arg-type]
                slot_factory=self._slot_factory,
                turn_runner=self._wrap_turn_runner(),
                event_listener=self._on_gateway_event,
            )
            gateway_ref.append(gateway)

            room = DesktopRoomAdapter(
                store,
                self._on_room_event,
                account_id="desktop-room",
            )
            gateway.register_adapter(room)
            self._channel_states["desktop-room"] = {
                "id": "desktop-room",
                "type": "desktop_room",
                "status": "healthy",
                "detail": "desktop collaboration room active",
            }

            registered: set[str] = {"desktop-room"}
            for spec in raw_specs:
                for ch in spec.channels:
                    if ch.id in registered:
                        continue
                    registered.add(ch.id)
                    self._register_external_channel(gateway, ch)

            try:
                await gateway.start()
            except Exception as exc:  # noqa: BLE001
                self._last_error = str(exc)
                self._mode = "error"
                with contextlib.suppress(Exception):
                    await gateway.stop(grace_sec=0.0)
                if control_plane_started and control_plane is not None:
                    with contextlib.suppress(Exception):
                        await control_plane.stop()
                store.close()
                self._emit(
                    "bot_error",
                    bot_id="gateway",
                    error=f"failed to start in-process BotGateway: {exc}",
                )
                return self.status_dict()
            except BaseException:
                self._mode = "idle"
                with contextlib.suppress(Exception):
                    await gateway.stop(grace_sec=0.0)
                if control_plane_started and control_plane is not None:
                    with contextlib.suppress(Exception):
                        await control_plane.stop()
                with contextlib.suppress(Exception):
                    store.close()
                raise

            self._store = store
            self._gateway = gateway
            self._room_adapter = room
            self._control_plane = control_plane
            self._control_plane_started = control_plane_started
            self._mode = "in_process"
            st = self.status_dict()
            self._emit("engine_status", status=st)
            return st

    def _register_external_channel(self, gateway: BotGateway, ch: ChannelBindingSpec) -> None:
        try:
            adapter = create_channel_adapter(ch, self._secrets)
        except OptionalDependencyError as exc:
            self._on_channel_state(ch.id, ch.type, "missing_dependency", str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - isolate missing creds or bad config
            self._on_channel_state(ch.id, ch.type, "error", str(exc))
            return
        proxy = _SupervisedAdapter(
            adapter,
            channel_id=ch.id,
            channel_type=ch.type,
            on_state=self._on_channel_state,
        )
        gateway.register_adapter(proxy)  # type: ignore[arg-type]

    async def stop(self, grace_sec: float = 10.0) -> dict[str, Any]:
        """Cleanly stop the in-process ``BotGateway``, control plane, and SQLite store."""
        async with self._lock:
            gateway = self._gateway
            control_plane = self._control_plane
            cp_started = self._control_plane_started
            store = self._store

            self._gateway = None
            self._room_adapter = None
            self._control_plane = None
            self._control_plane_started = False
            self._store = None

            if gateway is not None:
                with contextlib.suppress(Exception):
                    await gateway.stop(grace_sec=grace_sec)
            if cp_started and control_plane is not None:
                with contextlib.suppress(Exception):
                    await control_plane.stop()
            if store is not None:
                with contextlib.suppress(Exception):
                    store.close()

            if self._mode in ("in_process", "error"):
                self._mode = "idle"
            if "desktop-room" in self._channel_states:
                self._channel_states["desktop-room"]["status"] = "stopped"
            st = self.status_dict()
            self._emit("engine_status", status=st)
            return st

    # ------------------------------------------------------------ secrets

    def set_secret(self, key: str, value: str) -> str:
        """Persist ``value`` under ``key`` in ``0o600`` ``secrets.json`` and return ``secret://<key>``."""
        clean_key = key.strip()
        if clean_key.startswith("secret://"):
            clean_key = clean_key.removeprefix("secret://")
        clean_key = clean_key.strip("/")
        if not clean_key:
            raise ValueError("secret key is required")
        if any(part in ("..", "") for part in Path(clean_key).parts):
            raise ValueError(f"invalid secret key {key!r}")
        if not isinstance(value, str) or not value:
            raise ValueError("secret value must be a non-empty string")

        self._secrets_path.parent.mkdir(parents=True, exist_ok=True)
        existing: dict[str, str] = {}
        if self._secrets_path.is_file():
            try:
                loaded = json.loads(self._secrets_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ValueError(
                    f"failed to read existing secrets file {self._secrets_path}: {exc}"
                ) from exc
            if not isinstance(loaded, dict):
                raise ValueError(
                    f"existing secrets file {self._secrets_path} must contain a JSON object"
                )
            existing = {str(k): str(v) for k, v in loaded.items()}
        existing[clean_key] = value
        self._secrets.register_secret(value)

        fd, tmp_name = tempfile.mkstemp(
            dir=str(self._secrets_path.parent),
            prefix=".secrets-",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(existing, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, self._secrets_path)
            os.chmod(self._secrets_path, 0o600)
        except Exception:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise
        return f"secret://{clean_key}"

    # ------------------------------------------------------------ bots CRUD

    def bots_list(self) -> dict[str, Any]:
        entries = _scan_spec_files(self._bots_dir)
        return {
            "bots": [_bot_summary(spec, path) for path, spec in entries],
            "bots_dir": str(self._bots_dir),
        }

    def _reload_specs_safe(self) -> None:
        if self._gateway is not None:
            with contextlib.suppress(Exception):
                self._gateway.reload_specs()

    def bots_save_file(self, spec_dict: dict[str, Any]) -> tuple[BotSpec, Path]:
        spec = load_bot_spec_dict(spec_dict)
        path = save_bot_spec(spec, self._bots_dir)
        return spec, path

    def reload_and_emit_save(self, spec: BotSpec, path: Path) -> dict[str, Any]:
        self._reload_specs_safe()
        summary = _bot_summary(spec, path)
        self._emit("bots_updated", action="save", bot_id=spec.metadata.id, bot=summary)
        return {"bot": summary, "path": str(path)}

    def bots_save(self, spec_dict: dict[str, Any]) -> dict[str, Any]:
        spec, path = self.bots_save_file(spec_dict)
        return self.reload_and_emit_save(spec, path)

    def bots_delete_file(self, bot_id: str) -> tuple[str, bool]:
        clean = bot_id.strip()
        if not clean:
            raise ValueError("bot_id is required")
        deleted = delete_bot_spec(clean, self._bots_dir)
        return clean, deleted

    def reload_and_emit_delete(self, bot_id: str, deleted: bool) -> dict[str, Any]:
        self._reload_specs_safe()
        self._emit("bots_updated", action="delete", bot_id=bot_id, deleted=deleted)
        return {"bot_id": bot_id, "deleted": deleted}

    def bots_delete(self, bot_id: str) -> dict[str, Any]:
        clean, deleted = self.bots_delete_file(bot_id)
        return self.reload_and_emit_delete(clean, deleted)

    def bots_toggle_file(self, bot_id: str, enabled: bool) -> tuple[BotSpec, Path]:
        clean = bot_id.strip()
        if not clean:
            raise ValueError("bot_id is required")
        target: tuple[Path, BotSpec] | None = None
        for path, spec in _scan_spec_files(self._bots_dir):
            if spec.metadata.id == clean:
                target = (path, spec)
                break
        if target is None:
            raise KeyError(f"unknown bot {clean!r}")
        _, spec = target
        updated = replace(spec, metadata=replace(spec.metadata, enabled=bool(enabled)))
        path = save_bot_spec(updated, self._bots_dir)
        return updated, path

    def reload_and_emit_toggle(self, spec: BotSpec, path: Path) -> dict[str, Any]:
        self._reload_specs_safe()
        summary = _bot_summary(spec, path)
        self._emit("bots_updated", action="toggle", bot_id=spec.metadata.id, bot=summary)
        return {"bot": summary, "path": str(path)}

    def bots_toggle(self, bot_id: str, enabled: bool) -> dict[str, Any]:
        updated, path = self.bots_toggle_file(bot_id, enabled)
        return self.reload_and_emit_toggle(updated, path)

    # ------------------------------------------------------------ room

    async def room_send(
        self,
        text: str,
        *,
        mentions: Sequence[str] = (),
        default_bot_id: str | None = None,
        sender_uid: str = "desktop-user",
        sender_name: str = "You",
        trace_id: str = "",
        images: Sequence[str] = (),
    ) -> dict[str, Any]:
        if self._mode == "external_bridge":
            raise RuntimeError("bot engine is running externally (external_bridge mode)")
        if self._room_adapter is None:
            await self.start()
        if self._room_adapter is None:
            raise RuntimeError("desktop collaboration room is unavailable")
        try:
            return await self._room_adapter.submit_user_message(
                text,
                mentions=mentions,
                default_bot_id=default_bot_id,
                sender_uid=sender_uid,
                sender_name=sender_name,
                trace_id=trace_id,
                images=images,
            )
        except Exception as exc:  # noqa: BLE001 - emit error without crashing RpcHost
            self._emit("bot_error", bot_id=default_bot_id or "room", error=str(exc))
            return {"ok": False, "error": str(exc)}

    def room_history(self, *, limit: int = 50, before_id: int | None = None) -> dict[str, Any]:
        fetch_limit = max(limit, 200) if before_id is not None else limit
        if self._store is not None:
            rows = self._store.list_room_messages(limit=fetch_limit)
        elif not self.db_path.is_file():
            return {"messages": []}
        else:
            store = BotStore(self.db_path)
            try:
                rows = store.list_room_messages(limit=fetch_limit)
            finally:
                store.close()
        if before_id is not None:
            rows = [m for m in rows if m.id < before_id][-limit:]
        return {"messages": [room_message_to_dict(m) for m in rows]}

    # ------------------------------------------------------------ triggers

    def triggers_list(self) -> dict[str, Any]:
        if self._gateway is not None and self._gateway.trigger_scheduler is not None:
            return {
                "triggers": self._gateway.trigger_scheduler.list_triggers(),
                "source": "in_process",
            }
        items: list[dict[str, Any]] = []
        for _, spec in _scan_spec_files(self._bots_dir):
            for tr in spec.triggers:
                items.append(
                    {
                        "bot_id": spec.metadata.id,
                        "bot_name": spec.metadata.name,
                        "trigger_id": tr.id,
                        "type": tr.type,
                        "schedule": tr.schedule,
                        "prompt": tr.prompt,
                        "deliver_to": _serialize_deliver_to(tr.deliver_to),
                        "enabled": bool(tr.enabled and spec.metadata.enabled),
                        "unattended_policy": tr.unattended_policy,
                    }
                )
        return {"triggers": items, "source": "specs"}

    async def triggers_run_now(self, bot_id: str, trigger_id: str) -> dict[str, Any]:
        if self._gateway is None or self._gateway.trigger_scheduler is None:
            raise RuntimeError("in-process bot engine is not running")
        record = await self._gateway.trigger_scheduler.run_trigger_now(
            trigger_id, bot_id=bot_id
        )
        if record is None:
            return {
                "triggered": False,
                "bot_id": bot_id,
                "trigger_id": trigger_id,
            }
        return {
            "triggered": True,
            "run_id": record.id,
            "bot_id": record.bot_id,
            "trigger_id": record.trigger_id,
            "state": record.state,
            "trace_id": record.trace_id,
        }

    # ------------------------------------------------------------ approvals

    def approvals_list_in_process(self, state: str = "pending") -> dict[str, Any] | None:
        if self._store is None:
            return None
        allowed = (
            "pending",
            "approved",
            "approved_session",
            "denied",
            "expired",
            "orphaned",
        )
        state_arg = state if state in allowed else None
        rows = self._store.list_tickets(state=state_arg, limit=100)  # type: ignore[arg-type]
        return {"tickets": [_serialize_ticket(t) for t in rows], "source": "in_process"}

    async def approvals_decide_in_process(
        self,
        ticket_id: str,
        decision: str,
        actor_id: str = "desktop-user",
    ) -> dict[str, Any] | None:
        if self._gateway is None:
            return None
        mapped = _DECISION_MAP.get(decision)
        if mapped is None:
            raise ValueError(f"decision must be allow|always|deny, got {decision!r}")
        res = await self._gateway.approvals.resolve_from_control_plane(
            ticket_id,
            mapped,  # type: ignore[arg-type]
            actor_id=actor_id,
        )
        ticket_dict = _serialize_ticket(res.ticket) if res.ticket is not None else None
        self._emit(
            "approval_updated",
            ticket_id=ticket_id,
            ok=res.ok,
            reason=res.reason,
            ticket=ticket_dict,
        )
        return {
            "status_code": 200 if res.ok else 409,
            "result": {"ok": res.ok, "reason": res.reason, "ticket": ticket_dict},
            "ok": res.ok,
        }

    # ------------------------------------------------------------ importer

    async def import_scan_directory(
        self,
        directory: str,
        *,
        use_llm: bool = True,
        timeout_sec: float = 15.0,
    ) -> dict[str, Any]:
        target = Path(directory).expanduser()
        res = await scan_directory_for_bots(
            target,
            use_llm=use_llm,
            timeout_sec=timeout_sec,
        )
        return {
            "directory": res.directory,
            "mode": res.mode,
            "warning": res.warning,
            "shared_skills": list(res.shared_skills),
            "skills": [
                {
                    "name": s.name,
                    "description": s.description,
                    "skill_dir": s.skill_dir,
                    "file_path": s.file_path,
                }
                for s in res.skills
            ],
            "drafts": [
                {
                    "id": d.id,
                    "name": d.name,
                    "description": d.description,
                    "system_prompt": d.system_prompt,
                    "skills_allow": list(d.skills_allow),
                    "extra_skill_dirs": list(d.extra_skill_dirs),
                    "workspace_root": d.workspace_root,
                    "read_only": bool(d.read_only),
                }
                for d in res.drafts
            ],
        }

    def import_apply_files(
        self,
        drafts_raw: Sequence[dict[str, Any]],
        *,
        model: str = "",
    ) -> list[Path]:
        drafts = [_draft_from_dict(d) for d in drafts_raw if isinstance(d, dict)]
        return apply_bot_drafts(drafts, self._bots_dir, model=model)

    def reload_and_emit_import(self, written: Sequence[Path]) -> dict[str, Any]:
        self._reload_specs_safe()
        self._emit("bots_updated", action="import", count=len(written))
        return {
            "saved": [str(p) for p in written],
            "count": len(written),
            "bots_dir": str(self._bots_dir),
        }

    def import_apply(
        self,
        drafts_raw: Sequence[dict[str, Any]],
        *,
        model: str = "",
    ) -> dict[str, Any]:
        written = self.import_apply_files(drafts_raw, model=model)
        return self.reload_and_emit_import(written)
