"""Declarative downstream application assembly specification (``ZenAppSpec``).

Downstream products (independent CLIs, Tauri sidecars, embedded bots) supply a
``ZenAppSpec`` explicitly or register one via the ``zenagent.apps`` Python
entry-point group and activate it with ``--app <id>`` or ``ZENAGENT_APP=<id>``.
"""

from __future__ import annotations

import os
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from zenagent.app.runtime.agent_profile import AgentProfile

if TYPE_CHECKING:
    from zenagent.providers.catalog import ProviderConfig
    from zenagent.providers.registry import StreamFn

__all__ = [
    "APP_ENTRY_POINT_GROUP",
    "AppCommandSpec",
    "ExtHostContext",
    "ExtRpcError",
    "ExtSlotContext",
    "ZenAppSpec",
    "load_app_spec",
    "resolve_app_spec",
]

APP_ENTRY_POINT_GROUP = "zenagent.apps"

_APP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_SUBAGENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
_EXT_NS_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_EXT_OP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _validate_dotdir(name: str, *, label: str) -> str:
    if (
        not isinstance(name, str)
        or len(name) < 2
        or not name.startswith(".")
        or "/" in name
        or "\\" in name
        or ".." in name
        or any(ch.isspace() for ch in name)
    ):
        raise ValueError(
            f"{label} must be a single-segment hidden directory name starting with '.' (got {name!r})"
        )
    return name


class ExtRpcError(Exception):
    """Structured business error raised by downstream ``ext`` RPC handlers."""

    def __init__(
        self,
        code: str,
        message: str,
        params: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.params = dict(params) if params is not None else None


class ExtSlotContext(Protocol):
    """Slot-scoped context passed to ``rpc_slot_handlers`` and slot hooks."""

    app: ZenAppSpec

    @property
    def runtime(self) -> Any: ...
    @property
    def chat(self) -> Any: ...

    @property
    def root(self) -> Path: ...
    @property
    def cwd(self) -> Path: ...
    @property
    def session_path(self) -> Path: ...

    def upsert_providers(self, providers: Sequence[ProviderConfig]) -> None: ...
    def emit_event(
        self, ns: str, event: str, data: dict[str, Any] | None = None
    ) -> None: ...


class ExtHostContext(Protocol):
    """Host-scoped context passed to ``rpc_host_handlers`` and host hooks."""

    app: ZenAppSpec

    @property
    def active_root(self) -> Path | None: ...
    @property
    def resident_projects(self) -> tuple[dict[str, str], ...]: ...

    def emit_event(
        self, ns: str, event: str, data: dict[str, Any] | None = None
    ) -> None: ...
    def upsert_providers(self, providers: Sequence[ProviderConfig]) -> None: ...
    def get_slot_context(
        self,
        project: str | Path | None = None,
        session: str | Path | None = None,
    ) -> ExtSlotContext | None: ...


@dataclass(frozen=True)
class AppCommandSpec:
    """Slash command contributed by a ``ZenAppSpec``."""

    name: str
    description: str
    handler: Callable[[Any, str], Awaitable[Any]]


@dataclass(frozen=True)
class ZenAppSpec:
    """Complete declarative contract for a downstream product built on zenagent."""

    id: str
    name: str
    home_dir_name: str = ".zenagent"
    project_dir_name: str | None = None
    include_shared_agent_skills: bool = True
    coding_scaffolding_default: bool = True
    main_profile: AgentProfile = field(default_factory=AgentProfile)
    subagent_profiles: tuple[AgentProfile, ...] = ()
    skill_roots: tuple[Path, ...] = ()
    commands: tuple[AppCommandSpec, ...] = ()
    providers: (
        tuple[ProviderConfig, ...] | Callable[[], Sequence[ProviderConfig]]
    ) = ()
    stream_fn: StreamFn | None = None
    rpc_host_handlers: Mapping[str, Mapping[str, Callable[..., Any]]] = field(
        default_factory=dict
    )
    rpc_slot_handlers: Mapping[str, Mapping[str, Callable[..., Any]]] = field(
        default_factory=dict
    )
    on_host_start: Callable[[ExtHostContext], Awaitable[None] | None] | None = None
    on_host_close: Callable[[ExtHostContext], Awaitable[None] | None] | None = None
    on_slot_start: Callable[[ExtSlotContext], Awaitable[None] | None] | None = None
    on_slot_close: Callable[[ExtSlotContext], Awaitable[None] | None] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not _APP_ID_RE.fullmatch(self.id):
            raise ValueError(f"invalid ZenAppSpec id {self.id!r}")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("ZenAppSpec name must be a non-empty string")
        _validate_dotdir(self.home_dir_name, label="home_dir_name")
        if self.project_dir_name is not None:
            _validate_dotdir(self.project_dir_name, label="project_dir_name")

        seen_sub_ids: set[str] = set()
        for profile in self.subagent_profiles:
            if not _SUBAGENT_ID_RE.fullmatch(profile.id):
                raise ValueError(f"invalid subagent profile id {profile.id!r}")
            if profile.id in seen_sub_ids:
                raise ValueError(f"duplicate subagent profile id {profile.id!r}")
            seen_sub_ids.add(profile.id)

        if not callable(self.providers):
            seen_providers: set[str] = set()
            for provider in self.providers:
                if provider.id in seen_providers:
                    raise ValueError(f"duplicate provider id {provider.id!r}")
                seen_providers.add(provider.id)

        host_pairs = _validate_handler_map(self.rpc_host_handlers, scope="host")
        slot_pairs = _validate_handler_map(self.rpc_slot_handlers, scope="slot")
        overlap = host_pairs & slot_pairs
        if overlap:
            ns, op = min(overlap)
            raise ValueError(
                f"ext rpc ({ns!r}, {op!r}) cannot be registered in both host and slot handlers"
            )

    @property
    def effective_project_dir_name(self) -> str:
        return (
            self.project_dir_name
            if self.project_dir_name is not None
            else self.home_dir_name
        )

    @property
    def subagent_profile_map(self) -> dict[str, AgentProfile]:
        return {profile.id: profile for profile in self.subagent_profiles}


def _validate_handler_map(
    handlers: Mapping[str, Mapping[str, Callable[..., Any]]],
    *,
    scope: str,
) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for ns, ops in handlers.items():
        if not isinstance(ns, str) or not _EXT_NS_RE.fullmatch(ns):
            raise ValueError(f"invalid {scope} ext namespace {ns!r}")
        for op, fn in ops.items():
            if not isinstance(op, str) or not _EXT_OP_RE.fullmatch(op):
                raise ValueError(f"invalid {scope} ext op {ns}.{op!r}")
            if not callable(fn):
                raise ValueError(  # noqa: TRY004 - validation errors are ValueError by contract
                    f"{scope} ext handler {ns}.{op} must be callable"
                )
            pairs.add((ns, op))
    return pairs


def load_app_spec(app_id: str) -> ZenAppSpec:
    """Load a ``ZenAppSpec`` registered under ``zenagent.apps`` by exact id."""
    matches = [
        ep
        for ep in entry_points(group=APP_ENTRY_POINT_GROUP)
        if ep.name == app_id
    ]
    if not matches:
        raise LookupError(f"unknown app {app_id!r} (no entry point in {APP_ENTRY_POINT_GROUP!r})")
    loaded = matches[0].load()
    spec = loaded() if callable(loaded) and not isinstance(loaded, ZenAppSpec) else loaded
    if not isinstance(spec, ZenAppSpec):
        raise TypeError(
            f"entry point {app_id!r} did not resolve to a ZenAppSpec (got {type(spec).__name__})"
        )
    return spec


def resolve_app_spec(
    *,
    explicit: ZenAppSpec | None = None,
    cli_app: str | None = None,
    env: Mapping[str, str] | None = None,
) -> ZenAppSpec | None:
    """Resolve the active ``ZenAppSpec`` without ever auto-hijacking default zen."""
    if explicit is not None:
        return explicit
    if isinstance(cli_app, str) and not cli_app.strip():
        # An explicitly empty selector (``--app=``, typically an unset shell
        # variable) must fail loudly: resolving it to None would boot plain zen
        # for a caller that asked for a product, the one fallback the spec
        # forbids.
        raise LookupError("--app needs a non-empty app id")
    selector = cli_app.strip() if isinstance(cli_app, str) else ""
    if not selector:
        source = os.environ if env is None else env
        raw_env = source.get("ZENAGENT_APP", "")
        selector = raw_env.strip() if isinstance(raw_env, str) else ""
    if not selector:
        return None
    return load_app_spec(selector)
