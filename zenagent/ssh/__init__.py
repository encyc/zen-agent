"""Managed SSH host configuration and execution primitives."""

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
