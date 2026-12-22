"""OpenSSH client config (``~/.ssh/config``) scanner and idempotent importer.

Parses named ``Host`` blocks (including bounded ``Include`` expansion and cycle
detection) for preview/discovery while leaving actual SSH connection behavior to
system OpenSSH.
"""

from __future__ import annotations

import glob
import os
import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from zenagent.ssh.store import (
    SshHost,
    load_ssh_store,
    save_ssh_hosts,
    validate_ssh_host,
)

__all__ = [
    "ImportResult",
    "ParsedSshConfigHost",
    "default_ssh_config_path",
    "import_ssh_config_hosts",
    "missing_ssh_config_aliases",
    "scan_ssh_config",
]

_MAX_INCLUDE_DEPTH = 2
_MIN_PORT = 1
_MAX_PORT = 65535
_WILDCARD_CHARS = frozenset({"*", "?", "!"})
_DIRECTIVE_RE = re.compile(r"\A([A-Za-z][A-Za-z0-9]*)(?:\s*(?:=\s*|\s+)(.*))?\Z")
_STRING_FIELD_MAP: dict[str, str] = {
    "hostname": "hostname",
    "user": "user",
    "identityfile": "identity_file",
    "proxyjump": "proxy_jump",
}


@dataclass(frozen=True)
class ParsedSshConfigHost:
    """Preview record extracted from a named ``Host`` block in ``~/.ssh/config``."""

    alias: str
    hostname: str | None = None
    user: str | None = None
    port: int | None = None
    identity_file: str | None = None
    proxy_jump: str | None = None
    already_imported: bool = False


@dataclass(frozen=True)
class ImportResult:
    """Outcome of an idempotent ``import_ssh_config_hosts`` operation."""

    added: tuple[str, ...]
    skipped: tuple[str, ...]
    hosts: tuple[SshHost, ...]


@dataclass
class _HostDraft:
    hostname: str | None = None
    user: str | None = None
    port: int | None = None
    identity_file: str | None = None
    proxy_jump: str | None = None


def default_ssh_config_path() -> Path:
    """Return the default OpenSSH user config path (``~/.ssh/config``)."""
    return Path.home() / ".ssh" / "config"


def _strip_inline_comment(line: str) -> str:
    quote: str | None = None
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and quote != "'":
            escaped = True
            continue
        if quote is not None:
            if ch == quote:
                quote = None
            continue
        if ch in ('"', "'"):
            quote = ch
        elif ch == "#":
            return line[:idx]
    return line


def _tokenize_args(raw_val: str | None) -> list[str]:
    if not raw_val:
        return []
    text = raw_val.strip()
    if not text:
        return []
    try:
        return shlex.split(text, posix=True)
    except ValueError:
        return text.split()


def _parse_directive(line: str) -> tuple[str, list[str]] | None:
    cleaned = _strip_inline_comment(line).strip()
    if not cleaned:
        return None
    match = _DIRECTIVE_RE.match(cleaned)
    if match is None:
        return None
    keyword = match.group(1).lower()
    tokens = _tokenize_args(match.group(2))
    return keyword, tokens


def _is_named_alias(token: str) -> bool:
    if not token or token.startswith("-"):
        return False
    return not any(ch.isspace() or ch in _WILDCARD_CHARS for ch in token)


def _parse_port(value: str) -> int | None:
    try:
        port = int(value)
    except ValueError:
        return None
    if _MIN_PORT <= port <= _MAX_PORT:
        return port
    return None


def _resolve_include_paths(pattern: str, current_dir: Path, root_dir: Path) -> list[Path]:
    text = pattern.strip()
    if not text:
        return []
    expanded = os.path.expanduser(text) if text.startswith("~") else text
    try:
        if os.path.isabs(expanded):
            raw_matches = sorted(glob.glob(expanded))
        else:
            raw_matches = sorted(glob.glob(str(current_dir / expanded)))
            if not raw_matches and root_dir != current_dir:
                raw_matches = sorted(glob.glob(str(root_dir / expanded)))
    except OSError:
        return []
    return [Path(match) for match in raw_matches if Path(match).is_file()]


def _parse_file(
    path: Path,
    *,
    root_dir: Path,
    depth: int,
    visited: set[Path],
    order: list[str],
    drafts: dict[str, _HostDraft],
) -> None:
    try:
        resolved = path.resolve()
    except OSError:
        return
    if resolved in visited or not path.is_file():
        return
    visited.add(resolved)

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return

    current_aliases: list[str] = []
    for raw_line in text.splitlines():
        parsed = _parse_directive(raw_line)
        if parsed is None:
            continue
        keyword, tokens = parsed

        if keyword == "include":
            if depth < _MAX_INCLUDE_DEPTH:
                for pattern in tokens:
                    for inc_path in _resolve_include_paths(pattern, path.parent, root_dir):
                        _parse_file(
                            inc_path,
                            root_dir=root_dir,
                            depth=depth + 1,
                            visited=visited,
                            order=order,
                            drafts=drafts,
                        )
            continue

        if keyword == "host":
            named = list(dict.fromkeys(tok for tok in tokens if _is_named_alias(tok)))
            for alias in named:
                if alias not in drafts:
                    drafts[alias] = _HostDraft()
                    order.append(alias)
            current_aliases = named
            continue

        if keyword == "match":
            current_aliases = []
            continue

        if not current_aliases or not tokens:
            continue

        if keyword in _STRING_FIELD_MAP:
            attr = _STRING_FIELD_MAP[keyword]
            val = tokens[0]
            for alias in current_aliases:
                draft = drafts[alias]
                if getattr(draft, attr) is None:
                    setattr(draft, attr, val)
        elif keyword == "port":
            port_val = _parse_port(tokens[0])
            if port_val is not None:
                for alias in current_aliases:
                    draft = drafts[alias]
                    if draft.port is None:
                        draft.port = port_val


def scan_ssh_config(config_path: Path | None = None) -> list[ParsedSshConfigHost]:
    """Scan ``config_path`` (default ``~/.ssh/config``) for named ``Host`` entries."""
    target = config_path if config_path is not None else default_ssh_config_path()
    if not target.is_file():
        return []

    order: list[str] = []
    drafts: dict[str, _HostDraft] = {}
    _parse_file(
        target,
        root_dir=target.parent,
        depth=0,
        visited=set(),
        order=order,
        drafts=drafts,
    )

    store_hosts = load_ssh_store().hosts
    imported_keys = {host.id for host in store_hosts} | {
        host.ssh_alias for host in store_hosts if host.ssh_alias
    }

    return [
        ParsedSshConfigHost(
            alias=alias,
            hostname=drafts[alias].hostname,
            user=drafts[alias].user,
            port=drafts[alias].port,
            identity_file=drafts[alias].identity_file,
            proxy_jump=drafts[alias].proxy_jump,
            already_imported=alias in imported_keys,
        )
        for alias in order
    ]


def import_ssh_config_hosts(
    config_path: Path | None = None,
    *,
    aliases: Sequence[str] | None = None,
    enable: bool = False,
) -> ImportResult:
    """Import named hosts from ``~/.ssh/config`` into ``ssh.json`` idempotently.

    Existing hosts matching by ``id`` or ``ssh_alias`` are preserved untouched
    and reported in ``skipped``.
    """
    snap = load_ssh_store()
    if snap.problem is not None:
        raise ValueError(f"Cannot import SSH hosts while config has errors: {snap.problem}")

    existing_hosts = list(snap.hosts)
    existing_ids = {host.id for host in existing_hosts}
    existing_aliases = {host.ssh_alias for host in existing_hosts if host.ssh_alias}

    scanned = scan_ssh_config(config_path)
    wanted: set[str] | None = set(aliases) if aliases is not None else None

    added: list[str] = []
    skipped: list[str] = []

    for entry in scanned:
        if wanted is not None and entry.alias not in wanted:
            continue
        if entry.alias in existing_ids or entry.alias in existing_aliases:
            skipped.append(entry.alias)
            continue
        try:
            candidate = validate_ssh_host(
                SshHost(
                    id=entry.alias,
                    label=entry.alias,
                    source="ssh_config",
                    ssh_alias=entry.alias,
                    enabled=bool(enable),
                    permission="ask",
                )
            )
        except (ValueError, TypeError):
            skipped.append(entry.alias)
            continue
        existing_hosts.append(candidate)
        existing_ids.add(candidate.id)
        if candidate.ssh_alias:
            existing_aliases.add(candidate.ssh_alias)
        added.append(entry.alias)

    if added:
        save_ssh_hosts(existing_hosts)

    return ImportResult(
        added=tuple(added),
        skipped=tuple(skipped),
        hosts=tuple(existing_hosts),
    )


def missing_ssh_config_aliases(
    hosts: Sequence[SshHost],
    config_path: Path | None = None,
) -> set[str]:
    """Return aliases of ``ssh_config`` hosts no longer present in ``~/.ssh/config``."""
    known_aliases = {entry.alias for entry in scan_ssh_config(config_path)}
    missing: set[str] = set()
    for host in hosts:
        if host.source != "ssh_config":
            continue
        alias = host.ssh_alias or host.id
        if alias not in known_aliases:
            missing.add(alias)
    return missing
