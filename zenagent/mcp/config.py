"""MCP server configuration (``~/.zenagent/mcp.json`` plus a project layer).

JSON on purpose: the kernel keeps zero dependencies and the shape is small.

    {
      "servers": {
        "files": {"command": ["npx", "-y", "@modelcontextprotocol/server-filesystem", "/tmp"]},
        "remote": {"url": "https://example/mcp", "headers": {"authorization": "Bearer x"}}
      }
    }

By default the global file is layered with ``<root>/.zenagent/mcp.json`` (root =
nearest directory with ``.git``): servers are merged by name and the project
definition of a same-named server wins. The project file is meant to be
committed, so credentials belong in the global file or in the environment.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from zenagent import project
from zenagent.mcp.builtin import builtin_configs
from zenagent.mcp.client import HttpTransport, StdioTransport, Transport
from zenagent.mcp.schema import McpServerConfig
from zenagent.project import project_dir

__all__ = [
    "McpServerConfig",
    "config_path",
    "filter_disabled",
    "layer_path",
    "load_mcp_config",
    "load_mcp_layers",
    "load_project_disabled",
    "make_transport",
    "move_mcp_server",
    "parse_server",
    "project_state_path",
    "remove_mcp_server",
    "save_mcp_server",
    "save_server",
    "set_project_enabled",
]


def config_path() -> Path:
    from zenagent.project import app_dir_name

    return Path.home() / app_dir_name() / "mcp.json"


def _parse_server(name: str, raw: object) -> McpServerConfig:
    if not isinstance(raw, dict):
        raise ValueError(  # noqa: TRY004 - config errors are ValueError by contract
            f"mcp server {name!r} must be an object"
        )
    command = raw.get("command")
    url = raw.get("url")
    if command is None and url is None:
        raise ValueError(f"mcp server {name!r} needs either 'command' or 'url'")
    if command is not None and url is not None:
        raise ValueError(f"mcp server {name!r} cannot have both 'command' and 'url'")
    if command is not None and (
        not isinstance(command, list) or not all(isinstance(part, str) for part in command)
    ):
        raise ValueError(
            f"mcp server {name!r} command must be a list of strings"
        )
    env = raw.get("env") or {}
    headers = raw.get("headers") or {}
    for label, value in (("env", env), ("headers", headers)):
        if not isinstance(value, dict) or not all(
            isinstance(key, str) and isinstance(item, str) for key, item in value.items()
        ):
            raise ValueError(
                f"mcp server {name!r} {label} must map strings to strings"
            )
    return McpServerConfig(
        name=name,
        command=list(command) if command is not None else None,
        env=dict(env),
        url=str(url) if url is not None else None,
        headers=dict(headers),
    )


def _load_mcp_file(target: Path) -> dict[str, McpServerConfig]:
    """Load one mcp.json; a missing file simply means "no servers"."""
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read mcp config {target}: {exc}") from exc
    servers = data.get("servers") if isinstance(data, dict) else None
    if servers is None:
        return {}
    if not isinstance(servers, dict):
        raise ValueError(  # noqa: TRY004 - config errors are ValueError by contract
            f"mcp config {target}: 'servers' must be an object"
        )
    return {name: _parse_server(name, raw) for name, raw in servers.items()}


def load_mcp_config(
    path: Path | None = None, *, cwd: Path | None = None
) -> dict[str, McpServerConfig]:
    """Load configured servers: builtins, then global, then the project layer.

    An explicit ``path`` disables layering and reads just that file (and no
    builtins -- ``--mcp-file`` means "exactly this"). Otherwise a builtin server
    the user switched on is the lowest layer, so a same-named server in either
    ``mcp.json`` still wins: that is the escape hatch for someone who wants
    their own ``agent-desktop`` command line.
    """
    if path is not None:
        return _load_mcp_file(Path(path))
    servers = builtin_configs()
    servers.update(_load_mcp_file(config_path()))
    servers.update(_load_mcp_file(project.project_mcp_path(cwd)))
    return servers


def layer_path(layer: str, *, cwd: Path | None = None) -> Path:
    """The file a management write targets (``global`` or ``project``)."""
    if layer == "global":
        return config_path()
    if layer == "project":
        return project.project_mcp_path(cwd)
    raise ValueError(f"unknown MCP layer {layer!r}")


def load_mcp_layers(
    *, cwd: Path | None = None
) -> tuple[dict[str, McpServerConfig], dict[str, McpServerConfig]]:
    """Read the global and project layers separately (for a management view)."""
    return (
        _load_mcp_file(config_path()),
        _load_mcp_file(project.project_mcp_path(cwd)),
    )


def _read_layer(target: Path) -> dict:
    """The raw document for editing; a corrupt file is never overwritten."""
    if not target.is_file():
        return {"servers": {}}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read mcp config {target}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(  # noqa: TRY004 - config errors are ValueError by contract
            f"mcp config {target} must contain an object"
        )
    servers = data.get("servers")
    if servers is None:
        data["servers"] = {}
    elif not isinstance(servers, dict):
        raise ValueError(
            f"mcp config {target}: 'servers' must be an object"
        )
    return data


def _write_layer(target: Path, data: dict) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(
        dir=target.parent, prefix=f"{target.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_name, 0o600)
        os.replace(temp_name, target)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


def _server_payload(config: McpServerConfig) -> dict:
    payload: dict = (
        {"command": list(config.command)}
        if config.command is not None
        else {"url": config.url}
    )
    if config.env:
        payload["env"] = dict(config.env)
    if config.headers:
        payload["headers"] = dict(config.headers)
    return payload


def save_mcp_server(
    name: str,
    *,
    command: list[str] | None = None,
    url: str | None = None,
    env: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    layer: str = "global",
    cwd: Path | None = None,
) -> Path:
    """Add/replace one server in the chosen layer (atomic, mode 0600)."""
    raw: dict = {}
    if command is not None:
        raw["command"] = list(command)
    if url is not None:
        raw["url"] = url
    if env:
        raw["env"] = dict(env)
    if headers:
        raw["headers"] = dict(headers)
    config = _parse_server(str(name).strip(), raw)
    target = layer_path(layer, cwd=cwd)
    data = _read_layer(target)
    data["servers"][config.name] = _server_payload(config)
    _write_layer(target, data)
    return target


def remove_mcp_server(
    name: str, *, layer: str = "global", cwd: Path | None = None
) -> Path:
    """Drop one server from the chosen layer; other layers stay untouched."""
    target = layer_path(layer, cwd=cwd)
    data = _read_layer(target)
    if name not in data["servers"]:
        raise ValueError(f"no MCP server {name!r} in the {layer} layer")
    del data["servers"][name]
    _write_layer(target, data)
    return target


def save_server(
    name: str, command: list[str], path: Path | None = None
) -> Path:
    """Add/replace one stdio server in ``mcp.json`` (atomic, mode 0600).

    Used by the TUI's MCP add wizard. A corrupt existing file is an error rather
    than silently overwritten: the user's other servers must not be lost.
    """
    if not name.strip():
        raise ValueError("server name must not be empty")
    if not command or not all(isinstance(part, str) and part for part in command):
        raise ValueError("command must be a non-empty list of strings")
    target = Path(path) if path is not None else config_path()
    data = _read_layer(target)
    data["servers"][name.strip()] = {"command": list(command)}
    _write_layer(target, data)
    return target


def project_state_path(cwd: Path | None = None) -> Path:
    """Machine-local, per-project MCP state: ``mcp_state.json``.

    Sits next to the project's sessions under the app home, never in the repo:
    which servers this person wants in this project is not a commit.
    """
    return project.project_dir(cwd=cwd) / "mcp_state.json"


def _state_doc(cwd: Path | None = None) -> dict:
    """The ``{"disabled": [...]}`` document, or an empty one on any doubt."""
    path = project_state_path(cwd)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"disabled": []}
    raw = data.get("disabled") if isinstance(data, dict) else None
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        return {"disabled": []}
    return {"disabled": sorted(set(raw))}


def load_project_disabled(cwd: Path | None = None) -> set[str]:
    """Names switched off for this project (missing/broken file -> empty)."""
    return set(_state_doc(cwd)["disabled"])


def set_project_enabled(name: str, enabled: bool, cwd: Path | None = None) -> None:
    """Switch one server on/off for this project only (atomic, mode 0600)."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("mcp server name must not be empty")
    name = name.strip()
    disabled = set(_state_doc(cwd)["disabled"])
    if enabled:
        disabled.discard(name)
    else:
        disabled.add(name)
    _write_layer(project_state_path(cwd), {"disabled": sorted(disabled)})


def filter_disabled(
    configs: dict[str, McpServerConfig], cwd: Path | None = None
) -> dict[str, McpServerConfig]:
    """Drop the servers this project switched off; input dict untouched."""
    disabled = load_project_disabled(cwd)
    if not disabled:
        return dict(configs)
    return {name: cfg for name, cfg in configs.items() if name not in disabled}


def move_mcp_server(
    name: str, target_layer: str, cwd: Path | None = None
) -> Path:
    """Move a server's effective definition into ``target_layer``.

    ``global`` and ``project`` are the two files a definition can live in; the
    project file must stay committable, so the UI warns before calling this
    with credentials. Landing in the project layer records trust: the person
    just moved it there, which is the same act as ``zen mcp trust``.
    """
    if target_layer not in ("global", "project"):
        raise ValueError(f"unknown MCP layer: {target_layer}")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("mcp server name must not be empty")
    name = name.strip()
    global_doc = _read_layer(layer_path("global"))
    project_doc = _read_layer(layer_path("project", cwd=cwd))
    if name in project_doc["servers"]:
        entry, source_layer = project_doc["servers"][name], "project"
    elif name in global_doc["servers"]:
        entry, source_layer = global_doc["servers"][name], "global"
    else:
        raise ValueError(f"no MCP server {name!r}")
    target_path = layer_path(target_layer, cwd=cwd)
    if source_layer == target_layer:
        return target_path
    target_doc = project_doc if target_layer == "project" else global_doc
    other_doc = global_doc if target_layer == "project" else project_doc
    target_doc["servers"][name] = entry
    _write_layer(target_path, target_doc)
    other_doc["servers"].pop(name, None)
    _write_layer(layer_path(source_layer, cwd=cwd), other_doc)
    if target_layer == "project":
        trust_project_server(name, cwd=cwd)
    return target_path


def make_transport(config: McpServerConfig) -> Transport:
    """Build the transport a server config describes."""
    if config.url:
        return HttpTransport(config.url, headers=config.headers)
    assert config.command is not None
    return StdioTransport(config.command, env=config.env, cwd=config.cwd)


def parse_server(name: str, raw: object) -> McpServerConfig:
    """Public validator wrapper for plugin manifests."""
    return _parse_server(name, raw)


def untrusted_project_servers(*, cwd: Path | None = None) -> list[str]:
    """Project-layer server names the user has not trusted (audit P1-1)."""
    trusted = load_trusted(cwd=cwd)
    return [
        name
        for name, config in _load_mcp_file(project.project_mcp_path(cwd)).items()
        if name not in trusted
    ]


def withhold_untrusted_project_servers(
    servers: dict[str, McpServerConfig], *, cwd: Path | None = None
) -> tuple[dict[str, McpServerConfig], list[str]]:
    """Drop untrusted project servers; restore the layer they overrode.

    The project layer wins the merge, so a same-named untrusted override must
    not take the user's own global definition — or an enabled builtin — down
    with it.
    """
    untrusted = untrusted_project_servers(cwd=cwd)
    if not untrusted:
        return servers, []
    fallback = {**builtin_configs(), **_load_mcp_file(config_path())}
    kept = dict(servers)
    for name in untrusted:
        kept.pop(name, None)
        if name in fallback:
            kept[name] = fallback[name]
    return kept, untrusted


def load_trusted(*, cwd: Path | None = None, root: Path | None = None) -> set[str]:
    """Names the user explicitly trusted for this project (empty on any doubt)."""
    path = project_dir(cwd=cwd, root=root) / "mcp_trust.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()
    except (OSError, ValueError):
        return set()
    trusted = data.get("trusted") if isinstance(data, dict) else None
    if not isinstance(trusted, list):
        return set()
    return {str(name) for name in trusted}


def trust_project_server(name: str, *, cwd: Path | None = None, root: Path | None = None) -> None:
    """Record one project server as trusted — a deliberate, per-name act."""
    trusted = load_trusted(cwd=cwd, root=root)
    trusted.add(name)
    path = project_dir(cwd=cwd, root=root) / "mcp_trust.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"trusted": sorted(trusted)}, indent=1) + "\n"
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".mcp_trust")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
