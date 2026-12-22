"""Data model, validation, and atomic persistence for SSH hosts.

Configuration lives in ``~/.zenagent/ssh.json`` (overridable via
``ZENAGENT_SSH_CONFIG_PATH``) with directory mode ``0700`` and file mode
``0600``. This package stays pure-stdlib (+ ``zenagent.project.zenagent_home``)
so lower layers can inspect SSH configuration without pulling in ``app`` or
``cli``.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Literal

__all__ = [
    "DOCUMENT_VERSION",
    "SshHost",
    "SshStoreSnapshot",
    "enabled_ssh_hosts",
    "get_ssh_host",
    "load_ssh_store",
    "remove_ssh_host",
    "save_ssh_hosts",
    "set_ssh_host_enabled",
    "ssh_config_store_path",
    "upsert_ssh_host",
    "validate_ssh_host",
]

DOCUMENT_VERSION = 1

_FILE_MODE = 0o600
_DIR_MODE = 0o700
_MAX_DESCRIPTION_LEN = 160
_MIN_PORT = 1
_MAX_PORT = 65535
_MIN_TIMEOUT_S = 3
_MAX_TIMEOUT_S = 60
_HOST_ID_RE = re.compile(r"\A[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}\Z")
_NEWLINES_RE = re.compile(r"[\r\n]+")


@dataclass(frozen=True)
class SshHost:
    """Configuration and policy for a single managed SSH host."""

    id: str
    kind: Literal["ssh"] = "ssh"
    label: str = ""
    source: Literal["ssh_config", "manual"] = "manual"
    ssh_alias: str | None = None
    hostname: str | None = None
    user: str | None = None
    port: int | None = None
    identity_file: str | None = None
    proxy_jump: str | None = None
    description: str = ""
    default_cwd: str | None = None
    enabled: bool = False
    permission: Literal["ask", "auto"] = "ask"
    strict_host_key: Literal["accept-new", "yes"] = "accept-new"
    connect_timeout_s: int = 10


@dataclass(frozen=True)
class SshStoreSnapshot:
    """Result of loading ``ssh.json``; ``problem`` is non-fatal on corruption."""

    hosts: tuple[SshHost, ...]
    problem: str | None = None


def ssh_config_store_path() -> Path:
    """Return the SSH store path, honoring ``ZENAGENT_SSH_CONFIG_PATH``."""
    from zenagent.project import zenagent_home

    override = os.environ.get("ZENAGENT_SSH_CONFIG_PATH")
    if override:
        return Path(override)
    return zenagent_home() / "ssh.json"


def _clean_optional_str(
    value: Any,
    *,
    field_name: str,
    reject_leading_dash: bool = False,
    reject_whitespace: bool = False,
) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string or null")
    cleaned = value.strip()
    if not cleaned:
        return None
    if "\n" in cleaned or "\r" in cleaned or "\0" in cleaned:
        raise ValueError(f"{field_name} must not contain control characters")
    if reject_whitespace and any(ch.isspace() for ch in cleaned):
        raise ValueError(f"{field_name} must not contain whitespace")
    if reject_leading_dash and cleaned.startswith("-"):
        raise ValueError(f"{field_name} must not start with '-'")
    return cleaned


def _validate_int_range(value: Any, *, field_name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field_name} must be an integer")
    if value < low or value > high:
        raise ValueError(f"{field_name} must be between {low} and {high} (got {value})")
    return value


def validate_ssh_host(host: SshHost) -> SshHost:
    """Validate and normalize an ``SshHost`` record, returning a clean copy."""
    if not isinstance(host.id, str) or _HOST_ID_RE.match(host.id) is None:
        raise ValueError(
            "id must be 1-64 chars matching ^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$"
        )
    if host.kind != "ssh":
        raise ValueError(f"Unsupported host kind: {host.kind!r}")
    if host.source not in ("ssh_config", "manual"):
        raise ValueError(f"Invalid source: {host.source!r}")
    if host.permission not in ("ask", "auto"):
        raise ValueError(f"Invalid permission: {host.permission!r}")
    if host.strict_host_key not in ("accept-new", "yes"):
        raise ValueError(f"Invalid strict_host_key: {host.strict_host_key!r}")
    if not isinstance(host.enabled, bool):
        raise TypeError("enabled must be a boolean")
    if not isinstance(host.label, str):
        raise TypeError("label must be a string")
    if not isinstance(host.description, str):
        raise TypeError("description must be a string")

    ssh_alias = _clean_optional_str(
        host.ssh_alias,
        field_name="ssh_alias",
        reject_leading_dash=True,
        reject_whitespace=True,
    )
    hostname = _clean_optional_str(
        host.hostname,
        field_name="hostname",
        reject_leading_dash=True,
        reject_whitespace=True,
    )
    user = _clean_optional_str(
        host.user,
        field_name="user",
        reject_leading_dash=True,
        reject_whitespace=True,
    )
    proxy_jump = _clean_optional_str(
        host.proxy_jump,
        field_name="proxy_jump",
        reject_leading_dash=True,
        reject_whitespace=True,
    )
    identity_file = _clean_optional_str(host.identity_file, field_name="identity_file")
    default_cwd = _clean_optional_str(host.default_cwd, field_name="default_cwd")

    if host.source == "ssh_config" and not ssh_alias:
        raise ValueError("ssh_alias is required when source is 'ssh_config'")
    if host.source == "manual" and not hostname:
        raise ValueError("hostname is required when source is 'manual'")

    port = (
        None
        if host.port is None
        else _validate_int_range(host.port, field_name="port", low=_MIN_PORT, high=_MAX_PORT)
    )
    connect_timeout_s = _validate_int_range(
        host.connect_timeout_s,
        field_name="connect_timeout_s",
        low=_MIN_TIMEOUT_S,
        high=_MAX_TIMEOUT_S,
    )
    description = _NEWLINES_RE.sub(" ", host.description).strip()[:_MAX_DESCRIPTION_LEN]
    label = _NEWLINES_RE.sub(" ", host.label).strip() or host.id

    return SshHost(
        id=host.id,
        kind="ssh",
        label=label,
        source=host.source,
        ssh_alias=ssh_alias,
        hostname=hostname,
        user=user,
        port=port,
        identity_file=identity_file,
        proxy_jump=proxy_jump,
        description=description,
        default_cwd=default_cwd,
        enabled=host.enabled,
        permission=host.permission,
        strict_host_key=host.strict_host_key,
        connect_timeout_s=connect_timeout_s,
    )


def _host_from_dict(raw: Any) -> SshHost:
    if not isinstance(raw, dict):
        raise TypeError("host entry must be a JSON object")
    if "id" not in raw:
        raise ValueError("host entry missing required 'id'")
    candidate = SshHost(
        id=raw["id"],
        kind=raw.get("kind", "ssh"),
        label=raw.get("label", ""),
        source=raw.get("source", "manual"),
        ssh_alias=raw.get("ssh_alias"),
        hostname=raw.get("hostname"),
        user=raw.get("user"),
        port=raw.get("port"),
        identity_file=raw.get("identity_file"),
        proxy_jump=raw.get("proxy_jump"),
        description=raw.get("description", ""),
        default_cwd=raw.get("default_cwd"),
        enabled=raw.get("enabled", False),
        permission=raw.get("permission", "ask"),
        strict_host_key=raw.get("strict_host_key", "accept-new"),
        connect_timeout_s=raw.get("connect_timeout_s", 10),
    )
    return validate_ssh_host(candidate)


def load_ssh_store() -> SshStoreSnapshot:
    """Load and validate ``ssh.json``.

    Missing files return an empty snapshot without a problem. Corrupt files or
    invalid records return ``hosts=()`` and a non-fatal ``problem`` message
    without modifying the file on disk.
    """
    path = ssh_config_store_path()
    if not path.exists():
        return SshStoreSnapshot(hosts=(), problem=None)
    if not path.is_file():
        return SshStoreSnapshot(hosts=(), problem=f"{path}: expected a regular file")

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
        return SshStoreSnapshot(hosts=(), problem=f"{path}: {exc}")

    if not isinstance(data, dict):
        return SshStoreSnapshot(hosts=(), problem=f"{path}: expected a JSON object")

    raw_hosts = data.get("hosts", [])
    if not isinstance(raw_hosts, list):
        return SshStoreSnapshot(hosts=(), problem=f"{path}: expected 'hosts' to be a list")

    hosts: list[SshHost] = []
    seen_ids: set[str] = set()
    for index, entry in enumerate(raw_hosts):
        try:
            host = _host_from_dict(entry)
        except (ValueError, TypeError) as exc:
            return SshStoreSnapshot(hosts=(), problem=f"{path}: hosts[{index}]: {exc}")
        if host.id in seen_ids:
            return SshStoreSnapshot(hosts=(), problem=f"{path}: duplicate host id {host.id!r}")
        seen_ids.add(host.id)
        hosts.append(host)

    return SshStoreSnapshot(hosts=tuple(hosts), problem=None)


def save_ssh_hosts(hosts: Sequence[SshHost]) -> None:
    """Validate and atomically write ``hosts`` to ``ssh.json`` (mode ``0600``)."""
    validated: list[SshHost] = []
    seen_ids: set[str] = set()
    for host in hosts:
        clean = validate_ssh_host(host)
        if clean.id in seen_ids:
            raise ValueError(f"Duplicate SSH host id: {clean.id!r}")
        seen_ids.add(clean.id)
        validated.append(clean)

    path = ssh_config_store_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.parent.chmod(_DIR_MODE)
    except OSError:
        pass

    payload = (
        json.dumps(
            {
                "version": DOCUMENT_VERSION,
                "hosts": [asdict(host) for host in validated],
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n"
    )

    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        temp_path.chmod(_FILE_MODE)
        os.replace(temp_path, path)
    except BaseException:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise


def _load_mutable_hosts() -> list[SshHost]:
    snap = load_ssh_store()
    if snap.problem is not None:
        raise ValueError(f"Cannot modify SSH store while config has errors: {snap.problem}")
    return list(snap.hosts)


def upsert_ssh_host(host: SshHost) -> SshHost:
    """Validate and insert or replace a host by ``id``."""
    clean = validate_ssh_host(host)
    hosts = _load_mutable_hosts()
    for idx, existing in enumerate(hosts):
        if existing.id == clean.id:
            hosts[idx] = clean
            break
    else:
        hosts.append(clean)
    save_ssh_hosts(hosts)
    return clean


def remove_ssh_host(host_id: str) -> bool:
    """Remove a host by ``id``; return ``True`` if removed, ``False`` if absent."""
    hosts = _load_mutable_hosts()
    remaining = [host for host in hosts if host.id != host_id]
    if len(remaining) == len(hosts):
        return False
    save_ssh_hosts(remaining)
    return True


def set_ssh_host_enabled(host_id: str, enabled: bool) -> SshHost:
    """Toggle ``enabled`` for an existing host and persist the change."""
    hosts = _load_mutable_hosts()
    for idx, existing in enumerate(hosts):
        if existing.id == host_id:
            updated = validate_ssh_host(replace(existing, enabled=bool(enabled)))
            hosts[idx] = updated
            save_ssh_hosts(hosts)
            return updated
    raise ValueError(f"Unknown SSH host: {host_id!r}")


def enabled_ssh_hosts() -> list[SshHost]:
    """Return all currently enabled hosts (empty if store is corrupt or empty)."""
    return [host for host in load_ssh_store().hosts if host.enabled]


def get_ssh_host(host_id: str) -> SshHost | None:
    """Return the host matching ``host_id``, or ``None`` if not found."""
    for host in load_ssh_store().hosts:
        if host.id == host_id:
            return host
    return None
