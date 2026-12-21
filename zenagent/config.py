"""User configuration and context-window prudence.

Config is deliberately small: a default model and per-provider overrides for the
base URL / API-key environment variable. Custom providers are out of scope (v1
ships a packaged catalog), but pointing a known provider at a mirror is easy.

Two layers are read by default: the machine-wide ``~/.zenagent/config.toml``
and a committable project layer at ``<root>/.zenagent/config.toml`` (root = the
nearest directory with ``.git``). Scalars and per-provider tables merge with the
project layer winning; list-shaped keys append (``tools.allow``) or union
(``tools.deny``, so a project can never widen permissions). Relative
``extensions`` paths (and ``safety.allow_outside`` entries) resolve against the
directory of the file that names them. ``[safety]``, ``[backup]``, ``[subagent]``,
``[limits]`` and ``[router]`` are global-only: a project layer that defines any of
them is rejected, so a checked-out repository can never grant itself permissions,
switch off backups, raise its own subagent budget and transcript retention, or
redirect the user's provider-routing tiers to arbitrary models.

:func:`naive_overflow_prune` is the automatic last resort before a request goes
out: it estimates the context level (real ``usage`` when we have it, a char/4
estimate otherwise) and drops the oldest whole turns until the request fits.
Tool calls are always dropped together with their results, so the pruned
transcript never has a dangling ``tool_call``.
"""

from __future__ import annotations

import json
import logging
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from zenagent import project
from zenagent.config_errors import UnknownConfigField
from zenagent.config_fields import (
    positive_int as _positive_int,
)
from zenagent.config_fields import (
    unknown_section_keys as _unknown_section_keys,
)
from zenagent.context_budget import projected_occupancy
from zenagent.limits import (
    KNOB_BY_KEY,
    SUBAGENT_KNOBS,
    Limits,
    coerce_value,
    parse_limits,
)
from zenagent.providers.catalog import Model, ProviderConfig, model_from_mapping
from zenagent.providers.router import RouterConfig
from zenagent.types import AssistantMessage, Message, Usage

__all__ = [
    "DEFAULT_SUBAGENT_IDLE_TIMEOUT_S",
    "DEFAULT_SUBAGENT_KEEP_TRANSCRIPTS",
    "DEFAULT_SUBAGENT_MAX_TRANSCRIPT_BYTES",
    "DEFAULT_SUBAGENT_MAX_TRANSCRIPT_FILE_BYTES",
    "DEFAULT_SUBAGENT_RETRIES",
    "DEFAULT_SUBAGENT_TIMEOUT_S",
    "DEFAULT_SUBAGENT_WIND_DOWN_GRACE_S",
    "ContextGuard",
    "UserConfig",
    "apply_user_config",
    "config_path",
    "load_user_config",
    "naive_overflow_prune",
    "token_estimate",
]

#: Fraction of the context window that triggers pruning.
PRUNE_TRIGGER = 0.85
#: Fraction the pruned transcript is brought back down to.
PRUNE_TARGET = 0.70


def config_path() -> Path:
    """Default config location."""
    from zenagent.project import app_dir_name

    return Path.home() / app_dir_name() / "config.toml"


#: Provider keys accepted inside ``[providers.custom.<id>]``.
_CUSTOM_PROVIDER_KEYS = frozenset(
    {"name", "base_url", "api_key_env", "adapter", "models"}
)
#: Keys accepted inside ``[safety]``.
_SAFETY_KEYS = frozenset({"allow_outside", "allow_destructive", "allow_protected"})
#: Keys accepted inside ``[memory]``.
_MEMORY_KEYS = frozenset({"enabled"})
#: Keys accepted inside ``[policy]``.
_POLICY_KEYS = frozenset({"mcp_strict", "rules"})
#: Keys accepted inside each ``[[policy.rules]]`` entry.
_POLICY_RULE_KEYS = frozenset(
    {"name", "tool", "arg", "pattern", "regex", "action", "reason", "enforce_in_auto"}
)
_POLICY_ACTIONS = frozenset({"refuse", "confirm", "allow"})
#: Keys accepted inside ``[backup]``.
_BACKUP_KEYS = frozenset({"enabled", "max_file_bytes", "keep_runs"})
#: Defaults for a missing ``[backup]`` key.
_DEFAULT_BACKUP_MAX_FILE_BYTES = 2 * 1024 * 1024
_DEFAULT_BACKUP_KEEP_RUNS = 50

#: Keys accepted inside ``[subagent]`` (watchdog, retry, retention; global-only).
_SUBAGENT_KEYS = frozenset(knob.name for knob in SUBAGENT_KNOBS)
#: Keys accepted inside ``[router]`` (provider routing tiers; global-only).
_ROUTER_KEYS = frozenset({"enabled", "fast", "balanced", "strong"})
#: Top-level sections that only the global config file may define.
_GLOBAL_ONLY_SECTIONS = ("safety", "backup", "subagent", "limits", "router")
#: Known top-level keys/tables in ``config.toml``.
_TOP_LEVEL_KEYS = frozenset(
    {
        "default_model",
        "providers",
        "extensions",
        "tools",
        "safety",
        "backup",
        "subagent",
        "memory",
        "limits",
        "policy",
        "router",
    }
)
#: Default subagent idle-activity watchdog, in seconds (0 = disabled).
DEFAULT_SUBAGENT_IDLE_TIMEOUT_S = 300
#: Default subagent wall-clock budget, in seconds (0 = disabled).
DEFAULT_SUBAGENT_TIMEOUT_S = 0
#: Default graceful wind-down window after watchdog trips, in seconds.
DEFAULT_SUBAGENT_WIND_DOWN_GRACE_S = 60
#: Default automatic retry count for transient subagent failures.
DEFAULT_SUBAGENT_RETRIES = 2
#: Default subagent transcripts retained per session.
DEFAULT_SUBAGENT_KEEP_TRANSCRIPTS = 64
#: Default total bytes of retained subagent transcripts per session.
DEFAULT_SUBAGENT_MAX_TRANSCRIPT_BYTES = 32 * 1024 * 1024
#: Default per-transcript cap; a larger transcript is cut and marked.
DEFAULT_SUBAGENT_MAX_TRANSCRIPT_FILE_BYTES = 8 * 1024 * 1024

_log = logging.getLogger(__name__)

#: Whole config tables this release retired: accepted, ignored, warned once.
_RETIRED_SECTIONS = frozenset({"zen", "swarm"})
_warned_sections: set[str] = set()


def _warn_retired_section(name: str) -> None:
    """Report a retired table once, naming what replaced it."""
    if name in _warned_sections:
        return
    _warned_sections.add(name)
    _log.warning(
        "[%s] is retired and ignored: the zen and swarm orchestration modes "
        "were removed; coding is the only workspace mode",
        name,
    )

def _absolute_path(raw: str, target: Path) -> str:
    """Normalize one config path: ``~`` expands, relatives resolve next to the file."""
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = (target.parent / candidate).resolve()
    return str(candidate)


def _bool_value(
    table: dict, key: str, default: bool, section: str, target: Path
) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(  # noqa: TRY004 - config errors are ValueError by contract
            f"config {target}: {section}.{key} must be a boolean"
        )
    return value


def _string_array(table: dict, key: str, section: str, target: Path) -> list[str]:
    value = table.get(key)
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(
            f"config {target}: {section}.{key} must be an array of strings"
        )
    return [*value]


def _section_table(data: dict, section: str, target: Path) -> dict:
    """Return one optional top-level section; a missing section is empty."""
    raw = data.get(section)
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(  # noqa: TRY004 - config errors are ValueError by contract
            f"config {target}: [{section}] must be a table"
        )
    return raw


def _parse_safety(table: dict, target: Path) -> tuple[list[str], bool, bool]:
    """Parse a ``[safety]`` table into ``(allow_outside, destructive, protected)``."""
    _unknown_section_keys(table, _SAFETY_KEYS, "safety", target)
    allow_outside = [
        _absolute_path(item, target)
        for item in _string_array(table, "allow_outside", "safety", target)
    ]
    return (
        allow_outside,
        _bool_value(table, "allow_destructive", False, "safety", target),
        _bool_value(table, "allow_protected", False, "safety", target),
    )


def _parse_backup(table: dict, target: Path) -> tuple[bool, int, int]:
    """Parse a ``[backup]`` table into ``(enabled, max_file_bytes, keep_runs)``."""
    _unknown_section_keys(table, _BACKUP_KEYS, "backup", target)
    return (
        _bool_value(table, "enabled", True, "backup", target),
        _positive_int(
            table, "max_file_bytes", _DEFAULT_BACKUP_MAX_FILE_BYTES, "backup", target
        ),
        _positive_int(table, "keep_runs", _DEFAULT_BACKUP_KEEP_RUNS, "backup", target),
    )


def _parse_memory(table: dict, target: Path) -> bool | None:
    """Parse a ``[memory]`` table into its tri-state ``enabled``.

    ``None`` (the key is absent) is the default and means "not declared here",
    which lets the project layer stay silent without overriding the global
    layer; an explicit boolean on either layer wins where it is declared.
    """
    _unknown_section_keys(table, _MEMORY_KEYS, "memory", target)
    if "enabled" not in table:
        return None
    return _bool_value(table, "enabled", False, "memory", target)


def _positive_float_or_none(
    table: dict, key: str, default: float | None, section: str, target: Path
) -> float | None:
    value = table.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError(f"config {target}: {section}.{key} must be a positive number")
    return float(value)


def _choice(
    table: dict, key: str, default: str, choices: tuple[str, ...], section: str, target: Path
) -> str:
    value = table.get(key, default)
    if value not in choices:
        raise ValueError(
            f"config {target}: {section}.{key} must be one of {list(choices)}"
        )
    return value


def _parse_subagent(
    table: dict, target: Path
) -> tuple[int, int, int, int, int, int, int]:
    """Parse a ``[subagent]`` table into the subagent budget fields."""
    _unknown_section_keys(table, _SUBAGENT_KEYS, "subagent", target)
    values = tuple(
        int(coerce_value(KNOB_BY_KEY[f"subagent.{knob.name}"], table[knob.name], target))
        if knob.name in table
        else int(knob.default)
        for knob in SUBAGENT_KNOBS
    )
    if values[6] > values[5]:
        # A total budget smaller than one transcript would make retention
        # impossible: the store would either prune the file it just wrote or
        # keep the first file that lands (transcripts then pile up silently).
        raise ValueError(
            f"config {target}: subagent.max_transcript_file_bytes "
            f"({values[6]}) must not exceed subagent.max_transcript_bytes ({values[5]})"
        )
    return values  # type: ignore[return-value]


def _parse_custom_providers(raw: object, target: Path) -> dict[str, ProviderConfig]:
    """Parse ``[providers.custom.<id>]`` tables into ProviderConfig objects."""
    if not isinstance(raw, dict):
        raise ValueError(  # noqa: TRY004 - config errors are ValueError by contract
            f"config {target}: providers.custom must be a table"
        )
    providers: dict[str, ProviderConfig] = {}
    for provider_id, table in raw.items():
        if not isinstance(table, dict):
            raise ValueError(  # noqa: TRY004 - config errors are ValueError by contract
                f"config {target}: providers.custom.{provider_id} must be a table"
            )
        unknown = set(table) - _CUSTOM_PROVIDER_KEYS
        if unknown:
            raise UnknownConfigField.keys(
                target=target, prefix=f"providers.custom.{provider_id}",
                unknown=unknown, allowed=_CUSTOM_PROVIDER_KEYS,
            )
        base_url = table.get("base_url")
        if not isinstance(base_url, str) or not base_url:
            raise ValueError(
                f"config {target}: providers.custom.{provider_id}.base_url "
                "must be a non-empty string"
            )
        raw_api_key_env = table.get("api_key_env", "")
        if not isinstance(raw_api_key_env, str):
            raise ValueError(  # noqa: TRY004 - config errors are ValueError by contract
                f"config {target}: providers.custom.{provider_id}.api_key_env "
                "must be a string"
            )
        raw_adapter = table.get("adapter", "")
        if not isinstance(raw_adapter, str):
            raise ValueError(  # noqa: TRY004 - config errors are ValueError by contract
                f"config {target}: providers.custom.{provider_id}.adapter "
                "must be a string"
            )
        api_key_env = raw_api_key_env
        adapter = raw_adapter
        models_raw = table.get("models")
        if not isinstance(models_raw, list) or not models_raw:
            raise ValueError(
                f"config {target}: providers.custom.{provider_id}.models "
                "must be a non-empty array of tables"
            )
        models = [
            model_from_mapping(provider_id, base_url, adapter, entry)
            for entry in models_raw
        ]
        providers[provider_id] = ProviderConfig(
            id=provider_id,
            name=str(table.get("name") or provider_id),
            base_url=base_url,
            api_key_env=api_key_env,
            adapter=adapter,
            models=models,
        )
    return providers


@dataclass(frozen=True)
class PolicyRule:
    """One declarative parameter-level policy rule from ``[[policy.rules]]``."""

    name: str
    tool: str
    action: Literal["refuse", "confirm", "allow"]
    arg: str | None = None
    pattern: str | None = None
    regex: str | None = None
    reason: str = ""
    enforce_in_auto: bool = False
    compiled_regex: re.Pattern[str] | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.name or not isinstance(self.name, str):
            raise ValueError("policy rule name must be a non-empty string")
        if not self.tool or not isinstance(self.tool, str):
            raise ValueError(f"policy rule {self.name!r}: tool must be a non-empty string")
        if self.action not in _POLICY_ACTIONS:
            raise ValueError(
                f"policy rule {self.name!r}: action must be one of {sorted(_POLICY_ACTIONS)}"
            )
        if self.pattern is not None and self.regex is not None:
            raise ValueError(
                f"policy rule {self.name!r}: 'pattern' and 'regex' are mutually exclusive"
            )
        if (self.pattern is not None or self.regex is not None) and not self.arg:
            raise ValueError(
                f"policy rule {self.name!r}: 'pattern'/'regex' requires 'arg'"
            )
        if self.regex is not None:
            try:
                object.__setattr__(self, "compiled_regex", re.compile(self.regex))
            except re.error as exc:
                raise ValueError(
                    f"policy rule {self.name!r}: invalid regex {self.regex!r}: {exc}"
                ) from exc


def _parse_policy(
    table: dict | None, target: Path, *, project_layer: bool = False
) -> tuple[bool, list[PolicyRule]]:
    if not table:
        return False, []
    unknown = set(table) - _POLICY_KEYS
    if unknown:
        raise UnknownConfigField(
            target=target,
            field=", ".join(sorted(unknown)),
            detail=f"unknown [policy] keys {sorted(unknown)}",
        )
    mcp_strict = _bool_value(table, "mcp_strict", False, "policy", target)
    raw_rules = table.get("rules")
    if raw_rules is None:
        return mcp_strict, []
    if not isinstance(raw_rules, list):
        raise ValueError(f"config {target}: [policy].rules must be an array of tables")  # noqa: TRY004

    rules: list[PolicyRule] = []
    seen_names: set[str] = set()
    for idx, entry in enumerate(raw_rules):
        if not isinstance(entry, dict):
            raise ValueError(f"config {target}: policy.rules[{idx}] must be a table")  # noqa: TRY004
        unknown_rule = set(entry) - _POLICY_RULE_KEYS
        if unknown_rule:
            raise UnknownConfigField(
                target=target,
                field=", ".join(sorted(unknown_rule)),
                detail=f"unknown [[policy.rules]] keys {sorted(unknown_rule)}",
            )
        name = entry.get("name")
        tool = entry.get("tool")
        action = entry.get("action")
        if not isinstance(name, str) or not name:
            raise ValueError(f"config {target}: policy.rules[{idx}].name must be a non-empty string")
        if name in seen_names:
            raise ValueError(f"config {target}: duplicate policy rule name {name!r}")
        seen_names.add(name)
        if not isinstance(tool, str) or not tool:
            raise ValueError(f"config {target}: policy.rules[{idx}].tool must be a non-empty string")
        if not isinstance(action, str) or action not in _POLICY_ACTIONS:
            raise ValueError(
                f"config {target}: policy.rules[{idx}].action must be refuse, confirm, or allow"
            )
        if project_layer and action == "allow":
            raise ValueError(
                f"config {target}: project config may not define policy rule {name!r} with action='allow'"
            )
        arg = entry.get("arg")
        if arg is not None and (not isinstance(arg, str) or not arg):
            raise ValueError(f"config {target}: policy.rules[{idx}].arg must be a non-empty string")
        pattern = entry.get("pattern")
        if pattern is not None and not isinstance(pattern, str):
            raise ValueError(f"config {target}: policy.rules[{idx}].pattern must be a string")
        regex = entry.get("regex")
        if regex is not None and not isinstance(regex, str):
            raise ValueError(f"config {target}: policy.rules[{idx}].regex must be a string")
        reason = entry.get("reason", "")
        if not isinstance(reason, str):
            raise ValueError(f"config {target}: policy.rules[{idx}].reason must be a string")  # noqa: TRY004
        enforce_in_auto = _bool_value(
            entry, "enforce_in_auto", False, f"policy.rules[{idx}]", target
        )
        rules.append(
            PolicyRule(
                name=name,
                tool=tool,
                action=action,  # type: ignore[arg-type]
                arg=arg,
                pattern=pattern,
                regex=regex,
                reason=reason,
                enforce_in_auto=enforce_in_auto,
            )
        )
    return mcp_strict, rules


@dataclass
class UserConfig:
    """Parsed user configuration."""

    default_model: str | None = None
    #: provider id -> {"base_url": ..., "api_key_env": ...}
    provider_overrides: dict[str, dict] = field(default_factory=dict)
    #: providers defined entirely in config.toml (merged into the catalog)
    custom_providers: dict[str, ProviderConfig] = field(default_factory=dict)
    #: extension module paths to load (relative paths resolve from the config file)
    extensions: list[str] = field(default_factory=list)
    #: fnmatch patterns: tools that never need confirmation
    tool_allow: list[str] = field(default_factory=list)
    #: fnmatch patterns: tools that are always refused
    tool_deny: list[str] = field(default_factory=list)
    #: ``[memory] enabled``: project memory on? ``None`` = not declared
    #: anywhere, which resolves to off (see ``zenagent.app.runtime.memory_switch``).
    #: Unlike ``[safety]`` this table is allowed in the project layer: whether
    #: a repository keeps agent memory is the repository's own call.
    memory_enabled: bool | None = None
    #: absolute paths write tools may touch outside the workspace
    safety_allow_outside: list[str] = field(default_factory=list)
    #: destructive shell commands are allowed without confirmation
    safety_allow_destructive: bool = False
    #: writes to protected paths (``~/.ssh``, ``~/.zenagent``, …) are allowed
    safety_allow_protected: bool = False
    #: snapshot writes so ``/restore`` can roll them back
    backup_enabled: bool = True
    #: writes larger than this are never snapshotted
    backup_max_file_bytes: int = _DEFAULT_BACKUP_MAX_FILE_BYTES
    #: number of backup runs kept per project
    backup_keep_runs: int = _DEFAULT_BACKUP_KEEP_RUNS
    #: ``[subagent]``: idle-activity watchdog per subagent run, in seconds (0 = off)
    subagent_idle_timeout_s: int = DEFAULT_SUBAGENT_IDLE_TIMEOUT_S
    #: ``[subagent]``: wall-clock budget per subagent run, in seconds (0 = off)
    subagent_timeout_s: int = DEFAULT_SUBAGENT_TIMEOUT_S
    #: ``[subagent]``: graceful wind-down window after watchdog trips, in seconds
    subagent_wind_down_grace_s: int = DEFAULT_SUBAGENT_WIND_DOWN_GRACE_S
    #: ``[subagent]``: automatic retry attempts for transient subagent failures
    subagent_retries: int = DEFAULT_SUBAGENT_RETRIES
    #: ``[subagent]``: subagent transcripts retained per session
    subagent_keep_transcripts: int = DEFAULT_SUBAGENT_KEEP_TRANSCRIPTS
    #: ``[subagent]``: total bytes of retained subagent transcripts per session
    subagent_max_transcript_bytes: int = DEFAULT_SUBAGENT_MAX_TRANSCRIPT_BYTES
    #: ``[subagent]``: one transcript past this is cut and marked truncated
    subagent_max_transcript_file_bytes: int = DEFAULT_SUBAGENT_MAX_TRANSCRIPT_FILE_BYTES
    #: ``[limits]``: prompt/loop budgets (global-only; see zenagent.limits)
    limits: Limits = field(default_factory=Limits)
    #: ``[policy] mcp_strict``: quarantine high-risk MCP tools instead of confirming
    policy_mcp_strict: bool = False
    #: ``[[policy.rules]]``: declarative argument-level policy rules
    policy_rules: list[PolicyRule] = field(default_factory=list)
    #: ``[router]``: provider routing tiers (global-only; see zenagent.providers.router)
    router: RouterConfig = field(default_factory=RouterConfig)


def _parse_tools_section(data: dict, target: Path) -> tuple[list[str], list[str]]:
    tools_table = data.get("tools") or {}
    if not isinstance(tools_table, dict):
        raise ValueError(  # noqa: TRY004 - config errors are ValueError by contract
            f"config {target}: [tools] must be a table"
        )
    unknown_tool_keys = set(tools_table) - {"allow", "deny"}
    if unknown_tool_keys:
        raise UnknownConfigField.keys(
            target=target,
            prefix="[tools]",
            unknown=unknown_tool_keys,
            allowed=("allow", "deny"),
        )
    tool_allow: list[str] = []
    tool_deny: list[str] = []
    for label, destination in (("allow", tool_allow), ("deny", tool_deny)):
        value = tools_table.get(label) or []
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(
                f"config {target}: tools.{label} must be an array of strings"
            )
        destination.extend(value)
    return tool_allow, tool_deny


def _parse_providers_section(
    data: dict, target: Path
) -> tuple[dict[str, dict], dict[str, ProviderConfig]]:
    providers = data.get("providers") or {}
    if not isinstance(providers, dict):
        raise ValueError(  # noqa: TRY004 - config errors are ValueError by contract
            f"config {target}: [providers] must be a table"
        )
    overrides: dict[str, dict] = {}
    custom_providers = (
        _parse_custom_providers(providers["custom"], target)
        if "custom" in providers
        else {}
    )
    allowed = {"base_url", "api_key_env", "models"}
    for provider_id, values in providers.items():
        if provider_id == "custom":
            continue  # reserved for full provider definitions
        if not isinstance(values, dict):
            raise ValueError(  # noqa: TRY004 - config errors are ValueError by contract
                f"config {target}: providers.{provider_id} must be a table"
            )
        unknown = set(values) - allowed
        if unknown:
            raise UnknownConfigField.keys(
                target=target,
                prefix=f"providers.{provider_id}",
                unknown=unknown,
                allowed=allowed,
            )
        entry: dict = {}
        for key in ("base_url", "api_key_env"):
            value = values.get(key)
            if value is not None:
                entry[key] = str(value)
        if "models" in values:
            models_raw = values["models"]
            if not isinstance(models_raw, list) or not models_raw or not all(
                isinstance(item, dict) for item in models_raw
            ):
                raise ValueError(
                    f"config {target}: providers.{provider_id}.models "
                    "must be a non-empty array of tables"
                )
            entry["models"] = [dict(item) for item in models_raw]
        overrides[provider_id] = entry
    return overrides, custom_providers


def _load_config_file(target: Path, *, project_layer: bool = False) -> UserConfig:
    """Read one config file; a missing file means "use the defaults".

    ``project_layer=True`` marks the committable ``<root>/.zenagent/config.toml``
    layer: it may not set the global-only ``[safety]``/``[backup]``/``[subagent]``/
    ``[limits]``/``[router]`` sections, so a repository can never grant itself
    permissions, raise its own subagent budgets, resize the prompt budgets of the
    machine it was cloned onto, or redirect the user's cost routing.
    """
    if not target.is_file():
        return UserConfig()
    try:
        data = tomllib.loads(target.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, OSError) as exc:
        raise ValueError(f"cannot read config {target}: {exc}") from exc

    for name in sorted(_RETIRED_SECTIONS & set(data)):
        _warn_retired_section(name)

    unknown_top = set(data) - _TOP_LEVEL_KEYS - _RETIRED_SECTIONS
    if unknown_top:
        names = sorted(unknown_top)
        field_names = ", ".join(
            f"[{name}]" if isinstance(data[name], dict) else name for name in names
        )
        raise UnknownConfigField(
            target=target,
            field=field_names,
            detail=f"unknown top-level entries {names}",
        )

    global_only = [name for name in _GLOBAL_ONLY_SECTIONS if name in data]
    if project_layer and global_only:
        listed = ", ".join(f"[{name}]" for name in global_only)
        raise ValueError(
            f"config {target}: {listed} are global-only; move them to {config_path()}"
        )

    return _parse_user_config_data(data, target, project_layer=project_layer)


def _router_tier_value(table: dict, tier: str, target: Path) -> str:
    """One ``[router]`` tier target: ``str``, and non-empty must be ``provider/model-id``.

    A non-``str`` value is a hard config error (like every other typed section).
    A string without ``"/"`` is a soft error: warn and treat as unconfigured so
    one typo cannot brick boot; the router then falls back to the caller's model.
    """
    value = table.get(tier, "")
    if not isinstance(value, str):
        raise ValueError(  # noqa: TRY004 - config errors are ValueError by contract
            f"config {target}: router.{tier} must be a string"
        )
    cleaned = value.strip()
    if cleaned and "/" not in cleaned:
        _log.warning(
            "config %s: router.%s = %r is not a provider/model-id; "
            "treating the tier as unconfigured",
            target,
            tier,
            value,
        )
        return ""
    return cleaned


def _parse_router(table: dict, target: Path) -> RouterConfig:
    """Parse a ``[router]`` table into the tier mapping."""
    _unknown_section_keys(table, _ROUTER_KEYS, "router", target)
    return RouterConfig(
        enabled=_bool_value(table, "enabled", False, "router", target),
        fast=_router_tier_value(table, "fast", target),
        balanced=_router_tier_value(table, "balanced", target),
        strong=_router_tier_value(table, "strong", target),
    )


def _parse_user_config_data(
    data: dict, target: Path, *, project_layer: bool = False
) -> UserConfig:
    default_model = data.get("default_model")
    if default_model is not None and not isinstance(default_model, str):
        raise ValueError(f"config {target}: default_model must be a string")

    extensions_raw = data.get("extensions") or []
    if not isinstance(extensions_raw, list) or not all(
        isinstance(item, str) for item in extensions_raw
    ):
        raise ValueError(f"config {target}: extensions must be an array of strings")
    extensions = [_absolute_path(item, target) for item in extensions_raw]

    tool_allow, tool_deny = _parse_tools_section(data, target)
    overrides, custom_providers = _parse_providers_section(data, target)

    safety_allow_outside, safety_allow_destructive, safety_allow_protected = (
        _parse_safety(_section_table(data, "safety", target), target)
    )
    backup_enabled, backup_max_file_bytes, backup_keep_runs = _parse_backup(
        _section_table(data, "backup", target), target
    )
    (
        subagent_idle_timeout_s,
        subagent_timeout_s,
        subagent_wind_down_grace_s,
        subagent_retries,
        subagent_keep_transcripts,
        subagent_max_transcript_bytes,
        subagent_max_transcript_file_bytes,
    ) = _parse_subagent(_section_table(data, "subagent", target), target)
    memory_enabled = _parse_memory(_section_table(data, "memory", target), target)
    limits = parse_limits(data.get("limits"), target)
    policy_mcp_strict, policy_rules = _parse_policy(
        _section_table(data, "policy", target), target, project_layer=project_layer
    )
    router = _parse_router(_section_table(data, "router", target), target)
    return UserConfig(
        default_model=default_model,
        provider_overrides=overrides,
        custom_providers=custom_providers,
        extensions=extensions,
        tool_allow=tool_allow,
        tool_deny=tool_deny,
        memory_enabled=memory_enabled,
        safety_allow_outside=safety_allow_outside,
        safety_allow_destructive=safety_allow_destructive,
        safety_allow_protected=safety_allow_protected,
        backup_enabled=backup_enabled,
        backup_max_file_bytes=backup_max_file_bytes,
        backup_keep_runs=backup_keep_runs,
        subagent_idle_timeout_s=subagent_idle_timeout_s,
        subagent_timeout_s=subagent_timeout_s,
        subagent_wind_down_grace_s=subagent_wind_down_grace_s,
        subagent_retries=subagent_retries,
        subagent_keep_transcripts=subagent_keep_transcripts,
        subagent_max_transcript_bytes=subagent_max_transcript_bytes,
        subagent_max_transcript_file_bytes=subagent_max_transcript_file_bytes,
        limits=limits,
        policy_mcp_strict=policy_mcp_strict,
        policy_rules=policy_rules,
        router=router,
    )


def _dedupe(values: list[str]) -> list[str]:
    """Stable de-duplication (first occurrence wins)."""
    seen: set[str] = set()
    merged: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            merged.append(value)
    return merged


def _merge_user_configs(base: UserConfig, override: UserConfig) -> UserConfig:
    """Layer ``override`` (project config) on top of ``base`` (global config)."""
    provider_overrides = {
        pid: dict(values) for pid, values in base.provider_overrides.items()
    }
    for pid, values in override.provider_overrides.items():
        merged_entry = dict(provider_overrides.get(pid, {}))
        merged_entry.update(values)
        provider_overrides[pid] = merged_entry
    custom_providers = dict(base.custom_providers)
    custom_providers.update(override.custom_providers)
    return UserConfig(
        default_model=(
            override.default_model
            if override.default_model is not None
            else base.default_model
        ),
        provider_overrides=provider_overrides,
        custom_providers=custom_providers,
        extensions=[*base.extensions, *override.extensions],
        tool_allow=_dedupe([*base.tool_allow, *override.tool_allow]),
        tool_deny=_dedupe([*base.tool_deny, *override.tool_deny]),
        # NOT a global-only section: the project layer decides for itself, and
        # a project that says nothing inherits the global value.
        memory_enabled=(
            override.memory_enabled
            if override.memory_enabled is not None
            else base.memory_enabled
        ),
        # global-only sections always come from the global layer
        safety_allow_outside=list(base.safety_allow_outside),
        safety_allow_destructive=base.safety_allow_destructive,
        safety_allow_protected=base.safety_allow_protected,
        backup_enabled=base.backup_enabled,
        backup_max_file_bytes=base.backup_max_file_bytes,
        backup_keep_runs=base.backup_keep_runs,
        subagent_idle_timeout_s=base.subagent_idle_timeout_s,
        subagent_timeout_s=base.subagent_timeout_s,
        subagent_wind_down_grace_s=base.subagent_wind_down_grace_s,
        subagent_retries=base.subagent_retries,
        subagent_keep_transcripts=base.subagent_keep_transcripts,
        subagent_max_transcript_bytes=base.subagent_max_transcript_bytes,
        subagent_max_transcript_file_bytes=base.subagent_max_transcript_file_bytes,
        limits=base.limits,
        policy_mcp_strict=base.policy_mcp_strict or override.policy_mcp_strict,
        policy_rules=[*base.policy_rules, *override.policy_rules],
        # global-only: the project layer never supplies router tiers
        router=base.router,
    )


def load_user_config(
    path: Path | None = None, *, cwd: Path | None = None
) -> UserConfig:
    """Read config, layering the project file over the global one.

    An explicit ``path`` disables layering: only that file is read, preserving
    the old behaviour for callers that choose a file themselves (it counts as
    the global layer, so ``[safety]``/``[backup]`` are allowed there). Otherwise
    the global ``~/.zenagent/config.toml`` is read first and ``<root>/.zenagent/
    config.toml`` second; ``cwd`` selects the project root (default: cwd).
    """
    if path is not None:
        return _load_config_file(Path(path))
    global_config = config_path()
    project_config = project.project_config_path(cwd)
    if project_config.resolve() == global_config.resolve():
        # Run from $HOME (or a dotfiles repo rooted there): the "project" file is
        # the global file itself, so parse it once — as the global layer.
        return _load_config_file(global_config)
    return _merge_user_configs(
        _load_config_file(global_config),
        _load_config_file(project_config, project_layer=True),
    )


def apply_user_config(
    catalog: dict[str, ProviderConfig],
    config: UserConfig,
    warnings: list[str] | None = None,
) -> dict[str, ProviderConfig]:
    """Return the catalog with the user's overrides and custom providers applied."""
    for provider_id, override in config.provider_overrides.items():
        provider = catalog.get(provider_id)
        if provider is None:
            continue  # unknown provider: ignore rather than fail the run
        if "api_key_env" in override:
            provider.api_key_env = override["api_key_env"]
        if "base_url" in override:
            for model in provider.models:
                if model.base_url == provider.base_url:
                    model.base_url = override["base_url"]
            provider.base_url = override["base_url"]
        if "models" in override:
            packaged_by_id = {model.id: model for model in provider.models}
            rebuilt: list[Model] = []
            for raw_entry in override["models"]:
                entry = dict(raw_entry)
                packaged = packaged_by_id.get(entry.get("id", ""))
                if packaged is not None:
                    entry.setdefault("adapter", packaged.api)
                    entry.setdefault("base_url", packaged.base_url)
                    entry.setdefault("context_window", packaged.context_window)
                    entry.setdefault("max_tokens", packaged.max_tokens)
                    entry.setdefault("reasoning", packaged.reasoning)
                    entry.setdefault("supports_vision", packaged.supports_vision)
                    entry.setdefault("default", packaged.default)
                built = model_from_mapping(
                    provider_id, provider.base_url, provider.adapter, entry
                )
                if packaged is not None:
                    if "compat" not in raw_entry:
                        built.compat = packaged.compat
                    if "cost" not in raw_entry:
                        built.cost = packaged.cost
                rebuilt.append(built)
            provider.models = rebuilt
    for provider_id, provider in config.custom_providers.items():
        if provider_id in catalog and warnings is not None:
            warnings.append(f"config overrides packaged provider {provider_id!r}")
        catalog[provider_id] = provider
    return catalog


# ---------------------------------------------------------------------------
# Context-window prudence
# ---------------------------------------------------------------------------


def _estimate_chars(messages: list[Message]) -> int:
    """Rough token estimate from serialized size (4 characters ≈ 1 token)."""
    size = 0
    for message in messages:
        size += len(json.dumps(message.to_json(), ensure_ascii=False))
    return size // 4


def token_estimate(
    messages: list[Message], last_usage: Usage | None = None, *, api: str = ""
) -> int:
    """Best available estimate of how full the context is.

    A real ``usage`` from the provider beats any estimate, so prefer it when the
    caller has one; otherwise fall back to the char/4 heuristic.
    """
    if last_usage is not None:
        return projected_occupancy(messages, last_usage, api)
    return _estimate_chars(messages)


def _split_turns(messages: list[Message]) -> tuple[list[Message], list[list[Message]]]:
    """Split into a leading system block and whole user-initiated turns."""
    leading: list[Message] = []
    index = 0
    while index < len(messages) and type(messages[index]).__name__ == "SystemMessage":
        leading.append(messages[index])
        index += 1
    turns: list[list[Message]] = []
    for message in messages[index:]:
        from_user = type(message).__name__ == "UserMessage"
        if from_user or not turns:
            turns.append([message])
        else:
            turns[-1].append(message)
    return leading, turns


def _split_turn_steps(
    turn: list[Message],
) -> tuple[Message | None, list[list[Message]]]:
    """Separate an optional leading UserMessage anchor from atomic steps.

    Each AssistantMessage is grouped with all contiguous following
    ToolResultMessages so tool calls and their results are never split. Any
    other message forms a 1-item step.
    """
    if turn and type(turn[0]).__name__ == "UserMessage":
        anchor: Message | None = turn[0]
        rest = turn[1:]
    else:
        anchor = None
        rest = turn

    steps: list[list[Message]] = []
    for message in rest:
        name = type(message).__name__
        if name == "AssistantMessage":
            steps.append([message])
        elif (
            name == "ToolResultMessage"
            and steps
            and type(steps[-1][0]).__name__ == "AssistantMessage"
        ):
            steps[-1].append(message)
        else:
            steps.append([message])
    return anchor, steps


async def naive_overflow_prune(
    messages: list[Message],
    context_window: int,
    last_usage: Usage | None = None,
    *,
    api: str = "",
) -> list[Message]:
    """Drop the oldest whole turns when the request would overflow the window.

    Never drops the leading system message or the newest turn; a turn that
    requested tools is dropped together with its tool results, so no
    ``tool_call`` is left without a result. When only a single turn remains and
    it still overflows, drop the oldest atomic steps inside that turn while
    preserving its anchor ``UserMessage`` and newest step.
    """
    if context_window <= 0 or not messages:
        return messages

    used = token_estimate(messages, last_usage, api=api)
    if used <= context_window * PRUNE_TRIGGER:
        return messages

    target = context_window * PRUNE_TARGET
    leading, turns = _split_turns(messages)
    remaining = used
    while len(turns) > 1 and remaining > target:
        dropped = turns.pop(0)
        remaining -= _estimate_chars(dropped)

    if len(turns) == 1 and remaining > target:
        anchor, steps = _split_turn_steps(turns[0])
        while len(steps) > 1 and remaining > target:
            dropped = steps.pop(0)
            remaining -= _estimate_chars(dropped)
        rebuilt: list[Message] = []
        if anchor is not None:
            rebuilt.append(anchor)
        for step in steps:
            rebuilt.extend(step)
        turns = [rebuilt]

    pruned = [*leading, *(message for turn in turns for message in turn)]
    return pruned if len(pruned) < len(messages) else messages


@dataclass
class ContextGuard:
    """``transform_context`` hook plus the usage tracker that feeds it."""

    context_window: int
    last_usage: Usage | None = None
    api: str = ""
    last_usage_api: str = ""

    def on_event(self, event) -> None:
        """Remember the last real usage (subscribe this to Agent events)."""
        if event.type == "message_end" and isinstance(event.message, AssistantMessage):
            self.last_usage = event.message.usage
            self.last_usage_api = self.api
        elif event.type == "context_compacted":
            self.last_usage = None
            self.last_usage_api = ""

    async def transform(self, messages: list[Message]) -> list[Message]:
        return await naive_overflow_prune(
            messages,
            self.context_window,
            self.last_usage,
            api=self.last_usage_api or self.api,
        )
