"""Managed SSH host configuration and execution primitives."""

from zenagent.ssh.config_parser import (
    ImportResult,
    ParsedSshConfigHost,
    default_ssh_config_path,
    import_ssh_config_hosts,
    missing_ssh_config_aliases,
    scan_ssh_config,
)
from zenagent.ssh.store import (
    DOCUMENT_VERSION,
    SshHost,
    SshStoreSnapshot,
    enabled_ssh_hosts,
    get_ssh_host,
    load_ssh_store,
    remove_ssh_host,
    save_ssh_hosts,
    set_ssh_host_enabled,
    ssh_config_store_path,
    upsert_ssh_host,
    validate_ssh_host,
)

__all__ = [
    "DOCUMENT_VERSION",
    "ImportResult",
    "ParsedSshConfigHost",
    "SshHost",
    "SshStoreSnapshot",
    "default_ssh_config_path",
    "enabled_ssh_hosts",
    "get_ssh_host",
    "import_ssh_config_hosts",
    "load_ssh_store",
    "missing_ssh_config_aliases",
    "remove_ssh_host",
    "save_ssh_hosts",
    "scan_ssh_config",
    "set_ssh_host_enabled",
    "ssh_config_store_path",
    "upsert_ssh_host",
    "validate_ssh_host",
]
